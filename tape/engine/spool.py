"""The spool: capture writes here, finalize reads from here.

Layout per meeting (~/.tape/spool/<meeting-id>/):
  meeting.json            written by `tape record` (id, title, source, profile, started)
  capture.json            written by tapecap on exit (started, ended, mic_device, aec, channels, sample_rate)
  me/<offset_ms>.wav      mic segments, filename = ms since recording start
  them/<offset_ms>.wav    system-audio segments
  <channel>/speaking      present while tapecap buffers a segment with speech
  done                    marker stamped by finalize; cleanup only expires done spools
  note                    path of the note finalize wrote — reruns update it in place
  me.clean/               echo-cancelled copies of me/ (same names) + aec.json, for calls
  finalize.json           machine-readable diagnosis of the latest finalize run
"""

import json
import shutil
import time
import wave
from pathlib import Path

import soundfile as sf

DONE_MARKER = "done"
CHANNELS = ("me", "them", "room", "mixed")
# tapecap's Segmenter flushes at 30 s (maxFrames), so no segment starting
# earlier than this before a window can reach into it.
MAX_SEGMENT_S = 30.0


def read_meta(meeting_dir: Path) -> dict:
    """Merged metadata: meeting.json (intent) overlaid by capture.json
    (what actually happened — its started/ended win)."""
    meta = {}
    for name in ("meeting.json", "capture.json"):
        f = meeting_dir / name
        if f.exists():
            meta.update(json.loads(f.read_text()))
    return meta


def segments(meeting_dir: Path, raw: bool = False):
    """Yield (channel, offset_seconds, wav_path), chronological per channel.
    The mic channel comes from me.clean/ (echo-cancelled) once that exists,
    unless raw=True."""
    for channel in CHANNELS:
        chan_dir = meeting_dir / channel
        if channel == "me" and not raw and _aec_applied(meeting_dir):
            chan_dir = meeting_dir / "me.clean"
        if not chan_dir.is_dir():
            continue
        for wav in sorted(chan_dir.glob("*.wav")):
            if not wav.stem.isdigit():
                continue
            yield channel, int(wav.stem) / 1000.0, wav


def _wav_duration(wav: Path) -> float:
    try:
        info = sf.info(wav)
        return info.frames / info.samplerate
    except RuntimeError:
        return 0.0


def channel_report(meeting_dir: Path, *, use_clean: bool) -> dict[str, dict[str, int | float]]:
    """Per-channel segment counts and total duration for the audio finalize transcribed."""
    channels: dict[str, dict[str, int | float]] = {}
    for channel, _, wav in segments(meeting_dir, raw=not use_clean):
        entry = channels.setdefault(channel, {"segments": 0, "duration_s": 0.0})
        entry["segments"] = int(entry["segments"]) + 1
        entry["duration_s"] = float(entry["duration_s"]) + _wav_duration(wav)
    for entry in channels.values():
        entry["duration_s"] = round(float(entry["duration_s"]), 3)
    return channels


def channel_details(meeting_dir: Path) -> dict[str, dict[str, int | float]]:
    """Per-directory segment counts and durations across raw channels plus me.clean."""
    channels: dict[str, dict[str, int | float]] = {}
    for name in (*CHANNELS, "me.clean"):
        directory = meeting_dir / name
        if not directory.is_dir():
            continue
        wavs = sorted(w for w in directory.glob("*.wav") if w.stem.isdigit())
        duration = sum(_wav_duration(wav) for wav in wavs)
        channels[name] = {"segments": len(wavs), "duration_s": round(duration, 3)}
    return channels


def speech_seconds(meeting_dir: Path, start_s: float, end_s: float) -> float:
    """Seconds of speech segments overlapping [start_s, end_s] on the
    recording clock, summed over the raw channels (each segment carries
    tapecap's short pre-roll and trailing pad). tapecap only writes segments
    that held speech, and writes them atomically, so the spool *is* a speech
    log — readable while the recording is still running."""
    total = 0.0
    for _, offset, wav in segments(meeting_dir, raw=True):
        if offset >= end_s or offset + MAX_SEGMENT_S <= start_s:
            continue
        try:
            with wave.open(str(wav)) as w:
                duration = w.getnframes() / w.getframerate()
        except (wave.Error, OSError, EOFError):
            continue
        total += max(0.0, min(offset + duration, end_s) - max(offset, start_s))
    return total


def speaking(meeting_dir: Path) -> bool:
    """Someone is mid-utterance: tapecap keeps a `speaking` marker in a
    channel dir while it buffers a segment with speech (up to 30 s that the
    spool can't show yet)."""
    return any((meeting_dir / channel / "speaking").exists() for channel in CHANNELS)


def capture_origin(meeting_dir: Path) -> float | None:
    """Wall-clock time (epoch s) of the recording clock's zero: tapecap
    creates its channel dirs, after any permission prompt, just before it
    takes its origin. None until capture has begun."""
    births = []
    for d in (meeting_dir / "me", meeting_dir / "them"):
        if d.is_dir():
            st = d.stat()
            births.append(getattr(st, "st_birthtime", st.st_ctime))
    return min(births) if births else None


def is_quiet(
    meeting_dir: Path,
    now_s: float,
    window_s: float,
    min_speech_s: float,
    hush_s: float = 120,
) -> bool:
    """True once a full window holds less than min_speech_s of speech — the
    room has emptied, or the recording was forgotten — and nobody has said
    anything at all for hush_s. Never mid-utterance or just after one: after
    a quiet stretch, a "hey" is the person who just walked back in."""
    return (
        now_s >= window_s
        and not speaking(meeting_dir)
        and speech_seconds(meeting_dir, now_s - hush_s, now_s) == 0
        and speech_seconds(meeting_dir, now_s - window_s, now_s) < min_speech_s
    )


def mark_done(meeting_dir: Path) -> None:
    (meeting_dir / DONE_MARKER).touch()


def cleanup(spool_dir: Path, retention_days: int) -> list[Path]:
    """Delete finalized meeting spools older than retention. Returns what
    was removed. Never touches spools without a done marker — an
    unfinalized recording is not ours to expire."""
    removed = []
    if not spool_dir.exists():
        return removed
    cutoff = time.time() - retention_days * 86_400
    for meeting_dir in spool_dir.iterdir():
        marker = meeting_dir / DONE_MARKER
        if meeting_dir.is_dir() and marker.exists() and marker.stat().st_mtime < cutoff:
            shutil.rmtree(meeting_dir)
            removed.append(meeting_dir)
    return removed


def _aec_applied(meeting_dir: Path) -> bool:
    report = meeting_dir / "me.clean" / "aec.json"
    if not report.exists():
        return False
    try:
        return bool(json.loads(report.read_text()).get("applied"))
    except (ValueError, OSError):
        return False


def remember_note(meeting_dir: Path, note_path: Path) -> None:
    (meeting_dir / "note").write_text(str(note_path))


def remembered_note(meeting_dir: Path, notes_dir: Path | None = None) -> Path | None:
    """The note this meeting already wrote. When the recorded path is gone
    but a file with its name sits in the current notes_dir, the notes moved
    (user changed notes_dir and relocated the files) — follow them rather
    than forking a duplicate note."""
    f = meeting_dir / "note"
    if not f.exists():
        return None
    path = Path(f.read_text().strip())
    if path.exists():
        return path
    if notes_dir is not None and (notes_dir / path.name).exists():
        return notes_dir / path.name
    return None
