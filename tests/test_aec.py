import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tape.engine import aec
from tape.engine.config import Config
from tape.engine.core import finalize_meeting

RATE = 16_000
needs_lib = pytest.mark.skipif(aec.find_library() is None, reason="libspeexdsp not installed")


def _db(x):
    x = x.astype(np.float64)
    return 10 * np.log10(np.mean(x * x) + 1e-9)


def _synthetic_call(tmp_path, lag_ms=12.0):
    """them: 20 s of noise (the far side). me: its echo (delayed, quieter,
    one reflection) + 4 s of my own voice at 8–12 s."""
    rng = np.random.default_rng(0)
    far = (rng.standard_normal(20 * RATE) * 0.3).astype(np.float32)
    d = int(lag_ms / 1000 * RATE)
    echo = np.zeros_like(far)
    echo[d:] = 0.5 * far[:-d]
    echo[d + 800 :] += 0.15 * far[: -(d + 800)]
    own = np.zeros_like(far)
    own[8 * RATE : 12 * RATE] = (rng.standard_normal(4 * RATE) * 0.2).astype(np.float32)
    meeting = tmp_path / "call"
    (meeting / "me").mkdir(parents=True)
    (meeting / "them").mkdir()
    sf.write(meeting / "them" / "00000000.wav", far, RATE, subtype="PCM_16")
    sf.write(meeting / "me" / "00000000.wav", echo + own, RATE, subtype="PCM_16")
    (meeting / "meeting.json").write_text(json.dumps({"title": "c", "profile": "local", "source": "zoom"}))
    return meeting, own


@needs_lib
def test_offline_aec_cancels_echo_and_keeps_my_voice(tmp_path):
    meeting, own = _synthetic_call(tmp_path)
    report = aec.clean_meeting(meeting, log=lambda *_: None)
    assert report and report["applied"] and report["cancelled_db"] > 15, report
    assert abs(report["lag_ms"] - 12.0) <= 2.0            # lag found, not just absorbed
    cleaned, _ = sf.read(meeting / "me.clean" / "00000000.wav", dtype="float32")
    raw, _ = sf.read(meeting / "me" / "00000000.wav", dtype="float32")
    echo_only = slice(14 * RATE, 20 * RATE)
    assert _db(raw[echo_only]) - _db(cleaned[echo_only]) > 20
    voice = slice(9 * RATE, 11 * RATE)
    assert abs(_db(cleaned[voice]) - _db(own[voice])) < 2.0  # my words survive
    # idempotent: second call returns the report without recomputing
    assert aec.clean_meeting(meeting, log=lambda *_: None) == report


@needs_lib
def test_finalize_transcribes_the_cleaned_mic(tmp_path, monkeypatch):
    seen = []
    class SpyBackend:
        def __init__(self, model, **o): self.model_id = "spy"
        def transcribe_file(self, wav):
            seen.append(Path(wav))
            from tape.engine.stt import Segment
            return [Segment(0.0, 1.0, f"x {Path(wav).parent.name}")]
    import tests.test_aec as me
    me.SpyBackend = SpyBackend
    monkeypatch.setattr("tape.engine.stt.BACKENDS", {"local": {
        "factory": "tests.test_aec:SpyBackend", "extra": "", "label": "", "fields": []}})
    meeting, _ = _synthetic_call(tmp_path)
    finalize_meeting(meeting, Config(notes_dir=tmp_path / "notes"))
    assert any(p.parent.name == "me.clean" for p in seen)      # mic came from me.clean
    assert not any(p.parent.name == "me" for p in seen)


def test_without_library_the_raw_mic_is_used(tmp_path, monkeypatch):
    monkeypatch.setattr(aec, "find_library", lambda: None)
    meeting, _ = _synthetic_call(tmp_path)
    assert aec.clean_meeting(meeting, log=lambda *_: None) is None
    assert not (meeting / "me.clean").exists()


def test_room_recordings_are_left_alone(tmp_path):
    meeting = tmp_path / "room"
    (meeting / "me").mkdir(parents=True)
    sf.write(meeting / "me" / "00000000.wav", np.zeros(RATE, np.float32), RATE)
    assert aec.clean_meeting(meeting, log=lambda *_: None) is None


def test_offline_aec_can_be_switched_off(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(aec, "clean_meeting", lambda *a, **k: called.append(1))
    from tape.engine.core import _maybe_cancel_echo
    _maybe_cancel_echo(tmp_path, Config(offline_aec=False))
    assert not called
    _maybe_cancel_echo(tmp_path, Config(offline_aec=True))
    assert called



@needs_lib
def test_cleaned_audio_not_used_when_it_did_not_help(tmp_path):
    """A recording with no echo (e.g. captured on headphones): the far side
    speaks, but the mic never heard it — the raw mic must be kept."""
    rng = np.random.default_rng(1)
    meeting = tmp_path / "hp"
    (meeting / "me").mkdir(parents=True)
    (meeting / "them").mkdir()
    far = (rng.standard_normal(10 * RATE) * 0.3).astype(np.float32)
    own = (rng.standard_normal(10 * RATE) * 0.2).astype(np.float32)   # independent: no echo
    sf.write(meeting / "them" / "00000000.wav", far, RATE, subtype="PCM_16")
    sf.write(meeting / "me" / "00000000.wav", own, RATE, subtype="PCM_16")
    report = aec.clean_meeting(meeting, log=lambda *_: None)
    assert report and report["applied"] is False
    assert not list((meeting / "me.clean").glob("*.wav"))
    from tape.engine import spool
    assert all(w.parent.name == "me" for c, _, w in spool.segments(meeting) if c == "me")
