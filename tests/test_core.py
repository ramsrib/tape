import pytest
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import soundfile as sf

from tape.engine.config import Config
from tape.engine.core import finalize_meeting
from tape.engine.note import Utterance
from tape.engine import stt


class FakeBackend:
    def __init__(self, model, **options):
        self.model_id = "fake"

    def transcribe_file(self, wav):
        # distinct per channel: identical text on me/them at the same time is
        # exactly what the crosstalk filter removes
        who = {"me": "morning shall we start", "them": "yes the first item is the roadmap"}
        channel = Path(wav).parent.name.split(".")[0]  # me.clean -> me
        return [stt.Segment(start=0.5, end=1.0, text=f"{who.get(channel, 'heard')} {Path(wav).stem}")]


def _spool_meeting(tmp_path, started="2026-08-23T03:05:00.123Z"):
    d = tmp_path / "m1"
    for channel, name in (("me", "00000000"), ("them", "00002000")):
        (d / channel).mkdir(parents=True)
        sf.write(d / channel / f"{name}.wav",
                 np.zeros(16_000, dtype=np.float32), 16_000)
    (d / "meeting.json").write_text(json.dumps(
        {"title": "Evening sync", "profile": "local", "source": "zoom"}))
    (d / "capture.json").write_text(json.dumps(
        {"started": started, "ended": "2026-08-23T03:20:00.000Z"}))
    return d


def test_finalize_localizes_utc_timestamps(tmp_path, monkeypatch, restore_tz):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    monkeypatch.setattr(
        stt,
        "BACKENDS",
        {"local": {"factory": "tests.test_core:FakeBackend", "extra": "n/a", "label": "fake", "fields": []}},
    )

    cfg = Config(notes_dir=tmp_path / "notes")
    note_path = finalize_meeting(_spool_meeting(tmp_path), cfg)

    # 03:05 UTC on Aug 23 is 20:05 PDT on Aug 22 — the local date must win.
    assert note_path.name == "2026-08-22-evening-sync.md"
    text = note_path.read_text()
    assert "date: 2026-08-22" in text
    assert "started: 2026-08-22T20:05:00-07:00" in text
    # channel offsets land on the meeting clock (them at +2s)
    assert "- `00:00:00` **me:** morning shall we start 00000000" in text
    assert "- `00:00:02` **them:** yes the first item is the roadmap 00002000" in text
    # spool marked done
    assert (tmp_path / "m1" / "done").exists()


def test_finalize_empty_spool_raises(tmp_path, monkeypatch):
    monkeypatch.setattr("tape.engine.stt.BACKENDS",
                        {"local": {"factory": "tests.test_core:FakeBackend", "extra": "n/a", "label": "fake", "fields": []}})
    d = tmp_path / "m2"
    (d / "me").mkdir(parents=True)
    (d / "meeting.json").write_text("{}")
    cfg = Config(notes_dir=tmp_path / "notes")
    with pytest.raises(ValueError, match="no transcribable audio"):
        finalize_meeting(d, cfg)
    report = json.loads((d / "finalize.json").read_text())
    assert "no transcribable audio" in report["error"]


def _one_channel_spool(tmp_path, name, source, with_them=False):
    d = tmp_path / name
    (d / "me").mkdir(parents=True)
    sf.write(d / "me" / "00000000.wav", np.zeros(16_000, dtype=np.float32), 16_000)
    if with_them:
        (d / "them").mkdir()
        sf.write(d / "them" / "00001000.wav", np.zeros(16_000, dtype=np.float32), 16_000)
    (d / "meeting.json").write_text(json.dumps(
        {"title": name, "profile": "local", "source": source,
         "started": "2026-08-22T21:00:00Z"}))
    return d


def test_manual_recording_with_silent_speakers_is_a_room(tmp_path, monkeypatch):
    monkeypatch.setattr("tape.engine.stt.BACKENDS",
                        {"local": {"factory": "tests.test_core:FakeBackend", "extra": "n/a", "label": "fake", "fields": []}})
    cfg = Config(notes_dir=tmp_path / "notes")
    note = finalize_meeting(_one_channel_spool(tmp_path, "solo", "manual"), cfg)
    assert "**room:**" in note.read_text()


def test_manual_recording_of_a_call_keeps_me_them(tmp_path, monkeypatch):
    monkeypatch.setattr("tape.engine.stt.BACKENDS",
                        {"local": {"factory": "tests.test_core:FakeBackend", "extra": "n/a", "label": "fake", "fields": []}})
    cfg = Config(notes_dir=tmp_path / "notes")
    note = finalize_meeting(
        _one_channel_spool(tmp_path, "call", "manual", with_them=True), cfg)
    text = note.read_text()
    assert "**me:**" in text and "**them:**" in text


def test_detected_call_with_quiet_far_side_stays_me(tmp_path, monkeypatch):
    monkeypatch.setattr("tape.engine.stt.BACKENDS",
                        {"local": {"factory": "tests.test_core:FakeBackend", "extra": "n/a", "label": "fake", "fields": []}})
    cfg = Config(notes_dir=tmp_path / "notes")
    note = finalize_meeting(_one_channel_spool(tmp_path, "zoomcall", "zoom"), cfg)
    assert "**me:**" in note.read_text()


def test_compare_profiles_writes_side_by_side(tmp_path, monkeypatch):
    monkeypatch.setattr("tape.engine.stt.BACKENDS",
                        {"local": {"factory": "tests.test_core:FakeBackend", "extra": "n/a", "label": "fake", "fields": []},
                         "alt": {"factory": "tests.test_core:FakeBackend", "extra": "n/a", "label": "fake", "fields": []}})
    from tape.engine.core import compare_profiles
    from tape.engine.config import Profile
    d = _one_channel_spool(tmp_path, "cmpmeet", "manual")
    cfg = Config(notes_dir=tmp_path / "notes",
                 profiles={"local": Profile("local", "m1"),
                           "cloudish": Profile("alt", "m2")})
    path = compare_profiles(d, cfg, ["local", "cloudish"])
    text = path.read_text()
    assert "compare-cmpmeet" in path.name
    assert 'profiles: ["local", "cloudish"]' in text
    assert "## local — fake (" in text and "## cloudish — fake (" in text
    assert text.count("**me:** morning shall we start 00000000") == 2
    assert not (d / "done").exists()  # compare never finalizes


class CountingBackend:
    calls = 0
    def __init__(self, model, **options): self.model_id = "count/v1"
    def transcribe_file(self, wav):
        CountingBackend.calls += 1
        who = {"me": "morning shall we start", "them": "yes the first item is the roadmap"}
        channel = Path(wav).parent.name.split(".")[0]  # me.clean -> me
        return [stt.Segment(start=0.0, end=1.0, text=f"{who.get(channel, 'heard')} {Path(wav).stem}")]


class FlakyBackend:
    def __init__(self, model, **options): self.model_id = "flaky"
    def transcribe_file(self, wav):
        if "00002000" in Path(wav).stem:
            raise RuntimeError("HTTP 408 SLOW_UPLOAD")
        return [stt.Segment(start=0.0, end=1.0, text="fine")]


def _registry(**entries):
    return {name: {"factory": f"tests.test_core:{cls}", "extra": "", "label": name,
                   "fields": [], **extra}
            for name, (cls, extra) in entries.items()}


def test_segment_results_are_cached_in_the_spool(tmp_path, monkeypatch):
    monkeypatch.setattr("tape.engine.stt.BACKENDS", _registry(local=("CountingBackend", {})))
    import importlib
    engine_view = importlib.import_module("tests.test_core").CountingBackend
    engine_view.calls = 0
    cfg = Config(notes_dir=tmp_path / "notes")
    d = _spool_meeting(tmp_path)
    finalize_meeting(d, cfg)
    assert engine_view.calls == 2
    caches = sorted(p.name for p in d.glob("*/*.json") if p.name != "aec.json")
    assert [c.split(".")[0] for c in caches] == ["00000000", "00002000"]
    assert all(c.split(".", 1)[1].startswith("local-") for c in caches)  # keyed by backend+model+options
    finalize_meeting(d, cfg)          # retranscribe / retry: served from cache
    assert engine_view.calls == 2


def test_one_failed_segment_is_a_gap_not_a_lost_meeting(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("tape.engine.stt.BACKENDS", _registry(local=("FlakyBackend", {})))
    cfg = Config(notes_dir=tmp_path / "notes")
    note = finalize_meeting(_spool_meeting(tmp_path), cfg)
    text = note.read_text()
    assert "fine" in text
    assert "[them audio not transcribed: HTTP 408 SLOW_UPLOAD]" in text
    assert "1 of 2 segments not transcribed" in capsys.readouterr().err
    assert not list(Path(note).parent.glob("*.flaky.json"))  # failures aren't cached


def test_concurrency_from_manifest_keeps_order(tmp_path, monkeypatch):
    monkeypatch.setattr("tape.engine.stt.BACKENDS",
                        _registry(local=("CountingBackend", {"concurrency": 4})))
    cfg = Config(notes_dir=tmp_path / "notes")
    text = finalize_meeting(_spool_meeting(tmp_path), cfg).read_text()
    assert text.index("start 00000000") < text.index("roadmap 00002000")



class StitchBackend:
    """Reports one utterance per second of stitched audio, so timestamps can be
    checked against the boundary map."""
    uploads = 0
    def __init__(self, model, **options): self.model_id = "stitch/v1"
    def transcribe_file(self, wav):
        StitchBackend.uploads += 1
        info = sf.info(wav)
        seconds = int(round(info.frames / info.samplerate))
        return [stt.Segment(start=float(i), end=float(i + 1), text=f"sec{i}",
                            speaker="Speaker 1") for i in range(seconds)]


def test_stitched_channel_maps_times_back_and_uploads_once(tmp_path, monkeypatch):
    import importlib
    monkeypatch.setattr("tape.engine.stt.BACKENDS",
                        _registry(local=("StitchBackend", {"stitch": True})))
    view = importlib.import_module("tests.test_core").StitchBackend
    view.uploads = 0
    d = tmp_path / "m"
    (d / "me").mkdir(parents=True)
    # two 1-second segments at meeting offsets 0s and 10s (a 9s gap between)
    for name in ("00000000", "00010000"):
        sf.write(d / "me" / f"{name}.wav", np.zeros(16_000, dtype=np.float32), 16_000)
    (d / "meeting.json").write_text(json.dumps({"title": "S", "profile": "local",
                                                "source": "zoom"}))
    cfg = Config(notes_dir=tmp_path / "notes")
    text = finalize_meeting(d, cfg).read_text()
    assert view.uploads == 1                       # one request for the channel
    assert "- `00:00:00` **me/Speaker 1:** sec0" in text
    assert "- `00:00:10` **me/Speaker 1:** sec1" in text   # 2nd stitched second → 10s on the meeting clock
    assert not list(d.glob("*.stitched.wav"))      # temp stitched file removed
    assert list(d.glob("me.stitched.local-*.json"))
    finalize_meeting(d, cfg)
    assert view.uploads == 1                       # cached


def test_refinalize_updates_the_same_note(tmp_path, monkeypatch):
    monkeypatch.setattr("tape.engine.stt.BACKENDS", _registry(local=("FakeBackend", {})))
    cfg = Config(notes_dir=tmp_path / "notes")
    d = _spool_meeting(tmp_path)
    first = finalize_meeting(d, cfg)
    first.write_text(first.read_text().replace("## Notes\n\n\n", "## Notes\n\n- my note\n\n"))
    second = finalize_meeting(d, cfg)
    assert second == first
    assert len(list((tmp_path / "notes").glob("*.md"))) == 1   # no -2 file
    assert "- my note" in second.read_text()
    assert (d / "note").read_text() == str(first)



def test_drop_crosstalk_removes_mic_echo_of_far_side():
    from tape.engine.core import drop_crosstalk
    utts = [
        Utterance("them", 74.0, 76.0, "I think Alex is joining by phone."),
        Utterance("me",   74.3, 76.1, "I think Alex is joining by home."),      # bleed
        Utterance("me",   82.0, 82.5, "Yeah."),                                 # mine
        Utterance("them", 90.0, 93.0, "We should ship the roadmap review by Friday."),
        Utterance("me",   90.4, 91.0, "ship the roadmap review"),               # fragment bleed
        Utterance("me",  120.0, 121.0, "Let me share my screen."),              # far from any them
    ]
    kept, dropped = drop_crosstalk(utts)
    assert dropped == 2
    assert [u.text for u in kept if u.channel == "me"] == ["Yeah.", "Let me share my screen."]
    assert len([u for u in kept if u.channel == "them"]) == 2


def test_drop_crosstalk_leaves_rooms_alone():
    from tape.engine.core import drop_crosstalk
    utts = [Utterance("me", 1.0, 2.0, "hello"), Utterance("me", 1.5, 2.5, "hello")]
    assert drop_crosstalk(utts) == (utts, 0)


def test_drop_crosstalk_matches_far_side_that_started_long_before_mic_line():
    from tape.engine.core import drop_crosstalk
    utts = [
        Utterance("them", 10.0, 18.0, "Please review the quarterly roadmap before Friday."),
        Utterance("me", 16.0, 17.0, "review the quarterly roadmap before Friday"),
    ]
    kept, dropped = drop_crosstalk(utts)
    assert dropped == 1
    assert [u.channel for u in kept] == ["them"]


def test_drop_crosstalk_never_drops_short_or_one_word_lines():
    from tape.engine.core import drop_crosstalk
    utts = [
        Utterance("them", 1.0, 4.0, "Acknowledged acknowledged acknowledged."),
        Utterance("me", 2.0, 2.5, "Acknowledged"),
        Utterance("them", 5.0, 8.0, "Yes we can."),
        Utterance("me", 6.0, 6.5, "Yes we can."),
    ]
    assert drop_crosstalk(utts) == (utts, 0)


def test_finalize_runs_crosstalk_filter_when_aec_applied(tmp_path, monkeypatch):
    monkeypatch.setattr("tape.engine.stt.BACKENDS", _registry(local=("FakeBackend", {})))
    monkeypatch.setattr(
        "tape.engine.core._maybe_cancel_echo",
        lambda *_: (True, {"applied": True, "cancelled_db": 10.0}),
    )
    calls = []

    def spy(utterances):
        calls.append(len(utterances))
        return utterances, 0

    monkeypatch.setattr("tape.engine.core.drop_crosstalk", spy)
    finalize_meeting(_spool_meeting(tmp_path), Config(notes_dir=tmp_path / "notes"))
    assert calls == [2]


class DirectCacheBackend:
    model_id = "direct"
    cache_key = "direct"

    def __init__(self):
        self.calls = 0

    def transcribe_file(self, _wav):
        self.calls += 1
        return [stt.Segment(0.0, 1.0, "cached words here")]


def _cache_wav(tmp_path):
    wav = tmp_path / "00000000.wav"
    sf.write(wav, np.zeros(160, dtype=np.float32), 16_000)
    return wav


@pytest.mark.parametrize("mutate", [
    lambda data: data.pop("segments"),
    lambda data: data.update(segments=[{"wrong": "fields"}]),
    lambda data: data.update(v=2),
])
def test_invalid_segment_cache_payload_is_a_miss(tmp_path, mutate):
    from tape.engine.core import _cache_path, transcribe_segment_cached
    backend = DirectCacheBackend()
    wav = _cache_wav(tmp_path)
    transcribe_segment_cached(backend, wav)
    cache = _cache_path(wav, backend)
    data = json.loads(cache.read_text())
    mutate(data)
    cache.write_text(json.dumps(data))
    transcribe_segment_cached(backend, wav)
    assert backend.calls == 2


def test_content_change_with_same_size_invalidates_segment_cache(tmp_path):
    from tape.engine.core import transcribe_segment_cached
    backend = DirectCacheBackend()
    wav = _cache_wav(tmp_path)
    transcribe_segment_cached(backend, wav)
    original_size = wav.stat().st_size
    content = bytearray(wav.read_bytes())
    content[-1] ^= 1
    wav.write_bytes(content)
    assert wav.stat().st_size == original_size
    transcribe_segment_cached(backend, wav)
    assert backend.calls == 2


def test_backend_models_that_sanitize_to_same_slug_have_distinct_cache_paths(tmp_path, monkeypatch):
    from tape.engine.core import _cache_path
    from tape.engine.stt import make_backend
    monkeypatch.setattr("tape.engine.stt.BACKENDS", _registry(local=("CountingBackend", {})))
    wav = _cache_wav(tmp_path)
    slash = make_backend("local", "org/model")
    underscore = make_backend("local", "org_model")
    assert _cache_path(wav, slash) != _cache_path(wav, underscore)


def test_concurrent_cache_writers_use_independent_temp_files(tmp_path, monkeypatch):
    from tape.engine.core import _write_cache
    path = tmp_path / "shared.json"
    barrier = threading.Barrier(2)
    original_replace = Path.replace

    def synchronized_replace(source, target):
        if Path(target) == path:
            barrier.wait(timeout=1)
        return original_replace(source, target)

    monkeypatch.setattr(Path, "replace", synchronized_replace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda value: _write_cache(path, {"segments": [], "writer": value}),
                      (1, 2)))
    assert json.loads(path.read_text())["writer"] in (1, 2)
    assert not list(tmp_path.glob(".shared.json.*.tmp"))


class FailingStitchBackend:
    lock = threading.Lock()
    active = 0
    high_water = 0

    def __init__(self, model, **options):
        self.model_id = model

    def transcribe_file(self, wav):
        path = Path(wav)
        if ".stitched." in path.name:
            raise RuntimeError("stitched upload failed")
        with self.lock:
            type(self).active += 1
            type(self).high_water = max(type(self).high_water, type(self).active)
        try:
            time.sleep(0.02)
            return [stt.Segment(0.0, 0.5, "per segment transcript")]
        finally:
            with self.lock:
                type(self).active -= 1


def test_stitched_fallback_shares_manifest_concurrency_across_channels(tmp_path, monkeypatch):
    import importlib
    monkeypatch.setattr("tape.engine.stt.BACKENDS", _registry(
        local=("FailingStitchBackend", {"stitch": True, "concurrency": 2})))
    view = importlib.import_module("tests.test_core").FailingStitchBackend
    view.active = 0
    view.high_water = 0
    meeting = tmp_path / "parallel"
    for channel in ("me", "them"):
        (meeting / channel).mkdir(parents=True)
        for i in range(3):
            sf.write(meeting / channel / f"{i * 1000:08d}.wav",
                     np.zeros(160, dtype=np.float32), 16_000)
    (meeting / "meeting.json").write_text(json.dumps(
        {"title": "Parallel", "profile": "local", "source": "zoom"}))
    finalize_meeting(meeting, Config(notes_dir=tmp_path / "notes", offline_aec=False))
    assert view.high_water <= 2
    assert view.high_water == 2


def test_finalize_report_has_expected_success_shape(tmp_path, monkeypatch):
    monkeypatch.setattr("tape.engine.stt.BACKENDS", _registry(local=("FakeBackend", {})))
    meeting = _spool_meeting(tmp_path)
    note = finalize_meeting(meeting, Config(notes_dir=tmp_path / "notes", offline_aec=False))
    report = json.loads((meeting / "finalize.json").read_text())
    expected = {"v", "finalized_at", "profile", "backend", "model", "source_audio",
                "aec", "channels", "transcription", "crosstalk_dropped", "utterances", "note"}
    assert expected <= report.keys()
    assert report["note"] == str(note)
    assert report["source_audio"] == "me"
    assert report["transcription"]["mode"] == "per-segment"
    assert report["transcription"]["cache"] == {"me": "miss", "them": "miss"}
    assert {"segments", "duration_s"} <= report["channels"]["me"].keys()


def test_stitched_rejects_non_16khz_segment(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "tape.engine.stt.BACKENDS",
        _registry(local=("StitchBackend", {"stitch": True})),
    )
    d = tmp_path / "bad_rate"
    (d / "me").mkdir(parents=True)
    sf.write(d / "me" / "00000000.wav", np.zeros(8_000, dtype=np.float32), 8_000)
    (d / "meeting.json").write_text(json.dumps({"title": "Rate", "profile": "local", "source": "zoom"}))
    # Even if a stale cache exists, sample-rate validation fires before cache lookup.
    from tape.engine.cache import cache_slug, stitched_fingerprint, write_cache
    from tape.engine.stt import make_backend

    backend = make_backend("local", "mlx-community/parakeet-tdt-0.6b-v3")
    wav = d / "me" / "00000000.wav"
    cache = d / f"me.stitched.{cache_slug(backend)}.json"
    write_cache(cache, {"fingerprint": stitched_fingerprint([(0.0, wav)]), "utterances": []})

    with pytest.raises(ValueError, match="expected 16000 Hz, got 8000"):
        finalize_meeting(d, Config(notes_dir=tmp_path / "notes", offline_aec=False))


class AlwaysFailingBackend:
    def __init__(self, model, **options):
        self.model_id = "fail"

    def transcribe_file(self, wav):
        # One channel returns empty speech, the other fails — zero real speech recovered.
        if Path(wav).parent.name == "me":
            return []
        raise RuntimeError("network down")


def test_total_transcription_failure_preserves_existing_note_and_unfinalized_spool(
    tmp_path, monkeypatch
):
    from tape.engine.config import Profile

    cfg = Config(
        notes_dir=tmp_path / "notes",
        offline_aec=False,
        profiles={
            "local": Profile("local", "m1"),
            "broken": Profile("broken", "m2"),
        },
    )
    d = _spool_meeting(tmp_path)

    # First run succeeds and writes a good note
    monkeypatch.setattr(
        "tape.engine.stt.BACKENDS",
        _registry(local=("FakeBackend", {}), broken=("AlwaysFailingBackend", {})),
    )
    note_path = finalize_meeting(d, cfg)
    original_text = note_path.read_text()
    (d / "done").unlink()

    # Second run recovers zero real speech and has a failure: must fail finalize,
    # preserve the good note, and keep the spool unfinalized for retry.
    with pytest.raises(RuntimeError, match="no recovered speech"):
        finalize_meeting(d, cfg, profile_override="broken")
    assert note_path.read_text() == original_text
    assert not (d / "done").exists()
    report = json.loads((d / "finalize.json").read_text())
    assert "no recovered speech" in report["error"]


def test_aec_exception_is_recorded_in_finalize_report(tmp_path, monkeypatch):
    from tape.engine import aec

    def boom(*_args, **_kwargs):
        raise RuntimeError("speexdsp crashed")

    monkeypatch.setattr(aec, "clean_meeting", boom)
    monkeypatch.setattr("tape.engine.stt.BACKENDS", _registry(local=("FakeBackend", {})))
    meeting = _spool_meeting(tmp_path)
    finalize_meeting(meeting, Config(notes_dir=tmp_path / "notes", offline_aec=True))
    report = json.loads((meeting / "finalize.json").read_text())
    assert report["source_audio"] == "me"
    assert report["aec"] == {"error": "speexdsp crashed"}
