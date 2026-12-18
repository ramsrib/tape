"""Offline acoustic echo cancellation for call recordings.

On speakers the mic hears the far side too, so `me` carries a delayed copy of
`them`. We recorded both signals, so we can cancel the echo *after* the
meeting — no live audio processing, nothing the other participants can hear
(hardware voice processing degraded the shared mic; see ARCHITECTURE #19).

The DSP is libspeexdsp's echo canceller (Homebrew `speexdsp`), called via
ctypes: four C functions, no Python package, no compile step. Our part is
glue — align the two channels on the meeting clock, feed 20 ms frames, write
cleaned `me` segments to `me.clean/`. If the library is missing we log and
transcribe the raw mic.
"""

import bisect
import ctypes
import ctypes.util
import glob
import json
from pathlib import Path

import numpy as np
import soundfile as sf

from .io import write_json_atomic

RATE = 16_000
FRAME = 320        # 20 ms
TAIL = 4_096       # 256 ms of echo path — covers acoustic + capture delay
SPEEX_ECHO_SET_SAMPLING_RATE = 24
CLEAN_DIR = "me.clean"
REPORT = "aec.json"


def find_library() -> str | None:
    for pattern in ("/opt/homebrew/lib/libspeexdsp*.dylib", "/usr/local/lib/libspeexdsp*.dylib"):
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[0]
    return ctypes.util.find_library("speexdsp")


class EchoCanceller:
    def __init__(self, libpath: str):
        lib = ctypes.CDLL(libpath)
        lib.speex_echo_state_init.restype = ctypes.c_void_p
        lib.speex_echo_state_init.argtypes = [ctypes.c_int, ctypes.c_int]
        lib.speex_echo_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        lib.speex_echo_cancellation.argtypes = [ctypes.c_void_p] * 4
        lib.speex_echo_state_destroy.argtypes = [ctypes.c_void_p]
        self._lib = lib
        self._state = lib.speex_echo_state_init(FRAME, TAIL)
        rate = ctypes.c_int(RATE)
        lib.speex_echo_ctl(self._state, SPEEX_ECHO_SET_SAMPLING_RATE, ctypes.byref(rate))

    def process(self, near: np.ndarray, far: np.ndarray) -> np.ndarray:
        """near/far: int16 arrays of equal length. Returns cleaned near.
        State persists across calls, so segments of one recording share the
        learned echo path. The sub-frame tail passes through untouched."""
        out = near.copy()
        rec = np.zeros(FRAME, np.int16)
        play = np.zeros(FRAME, np.int16)
        res = np.zeros(FRAME, np.int16)
        for i in range(0, len(near) - FRAME + 1, FRAME):
            rec[:] = near[i:i + FRAME]
            play[:] = far[i:i + FRAME]
            self._lib.speex_echo_cancellation(self._state, rec.ctypes.data,
                                              play.ctypes.data, res.ctypes.data)
            out[i:i + FRAME] = res
        return out

    def close(self) -> None:
        if self._state:
            self._lib.speex_echo_state_destroy(self._state)
            self._state = None


def _read(wav: Path) -> np.ndarray:
    data, rate = sf.read(wav, dtype="int16")
    if data.ndim > 1:
        data = data.mean(axis=1).astype(np.int16)
    if rate != RATE:
        raise ValueError(f"{wav.name}: expected {RATE} Hz, got {rate}")
    return data


class _Reference:
    """The far-end timeline: `them` segments placed on the meeting clock,
    zeros where the far side was silent (nothing to cancel there). Segments
    are indexed by start sample so a window only touches its neighbours."""

    def __init__(self, them: list[tuple[float, Path]]):
        self.items = sorted(((int(round(offset * RATE)), _read(wav)) for offset, wav in them),
                            key=lambda item: item[0])
        self.starts = [s for s, _ in self.items]
        self.max_len = max((len(d) for _, d in self.items), default=0)

    def window(self, start_s: float, n: int) -> np.ndarray:
        out = np.zeros(n, np.int16)
        start = int(round(start_s * RATE))
        lo = bisect.bisect_left(self.starts, start - self.max_len)
        hi = bisect.bisect_right(self.starts, start + n)
        for seg_start, data in self.items[lo:hi]:
            a, b = max(start, seg_start), min(start + n, seg_start + len(data))
            if b > a:
                out[a - start:b - start] = data[a - seg_start:b - seg_start]
        return out

    def covers(self, start_s: float, n: int) -> bool:
        return bool(np.any(self.window(start_s, n)))


def estimate_lag(near: np.ndarray, far: np.ndarray, max_lag_s: float = 0.4) -> float:
    """Seconds the mic lags the reference (positive = echo arrives later),
    by cross-correlation. The canceller's tail absorbs positive lag; a
    negative lag (reference timestamped late) must be shifted out or a
    causal filter can't see the echo coming."""
    n = min(len(near), len(far), 30 * RATE)
    a = near[:n].astype(np.float64)
    b = far[:n].astype(np.float64)
    a -= a.mean()
    b -= b.mean()
    size = 1 << (2 * n - 1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(a, size) * np.conj(np.fft.rfft(b, size)), size)
    max_lag = int(max_lag_s * RATE)
    lags = np.concatenate([np.arange(0, max_lag + 1), np.arange(-max_lag, 0)])
    values = np.concatenate([corr[:max_lag + 1], corr[-max_lag:]])
    return float(lags[np.argmax(np.abs(values))]) / RATE


def _db(x: np.ndarray) -> float:
    x = x.astype(np.float64)
    return float(10 * np.log10(np.mean(x * x) + 1e-9))


def clean_meeting(meeting_dir: Path, log=print) -> dict | None:
    """Write echo-cancelled `me` segments to me.clean/ (same filenames) and a
    report. Returns the report, or None when there is nothing to do (no
    far-end audio) or the library is unavailable. Idempotent via the report."""
    from . import spool  # local import: spool prefers me.clean once it exists

    me = [(o, w) for c, o, w in spool.segments(meeting_dir, raw=True) if c == "me"]
    them = [(o, w) for c, o, w in spool.segments(meeting_dir, raw=True) if c == "them"]
    if not me or not them:
        return None
    out_dir = meeting_dir / CLEAN_DIR
    report_path = out_dir / REPORT
    if report_path.exists():
        return json.loads(report_path.read_text())
    libpath = find_library()
    if not libpath:
        log("aec: libspeexdsp not found (brew install speexdsp) — transcribing the raw mic")
        return None

    reference = _Reference(them)
    # Lag from the first stretch where both sides have energy.
    lag = 0.0
    for offset, wav in me:
        near = _read(wav)
        if len(near) >= 2 * RATE and reference.covers(offset, len(near)):
            lag = estimate_lag(near, reference.window(offset, len(near)))
            break
    lag = max(-0.05, min(lag, 0.25))

    out_dir.mkdir(exist_ok=True)
    ec = EchoCanceller(libpath)
    before, after, frames = 0.0, 0.0, 0
    try:
        for offset, wav in me:
            near = _read(wav)
            far = reference.window(offset - lag, len(near))
            cleaned = ec.process(near, far) if np.any(far) else near
            sf.write(out_dir / wav.name, cleaned, RATE, subtype="PCM_16")
            # measure where the far side was actually speaking
            for i in range(0, len(near) - FRAME + 1, FRAME):
                if np.abs(far[i:i + FRAME]).mean() > 200:
                    before += _db(near[i:i + FRAME])
                    after += _db(cleaned[i:i + FRAME])
                    frames += 1
    finally:
        ec.close()
    cancelled = round((before - after) / frames, 1) if frames else 0.0
    # Use the cleaned audio only when it measurably helped: at least a second
    # of far-side speech overlapping the mic, and a real reduction. Otherwise
    # (e.g. a recording that never contained echo) keep the raw mic — never
    # trade known-good audio for a filter's side effects.
    applied = frames >= RATE // FRAME and cancelled >= 1.0
    if not applied:
        for f in out_dir.glob("*.wav"):
            f.unlink()
    report = {
        "library": libpath,
        "applied": applied,
        "lag_ms": round(lag * 1000, 1),
        "segments": len(me),
        "echo_frames": frames,
        "cancelled_db": cancelled,
    }
    write_json_atomic(report_path, report, indent=2)
    return report
