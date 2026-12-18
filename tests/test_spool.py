import json
import os

from tape.engine import spool


def _meeting(tmp_path, name="m1", done=False):
    d = tmp_path / name
    (d / "me").mkdir(parents=True)
    (d / "me" / "00001500.wav").write_bytes(b"x")
    if done:
        spool.mark_done(d)
    return d


def test_segments_offsets(tmp_path):
    d = _meeting(tmp_path)
    (d / "them").mkdir()
    (d / "them" / "00000000.wav").write_bytes(b"x")
    (d / "them" / "stray-debug.wav").write_bytes(b"x")
    got = list(spool.segments(d))
    assert [(c, o) for c, o, _ in got] == [("me", 1.5), ("them", 0.0)]


def test_read_meta_capture_wins(tmp_path):
    d = _meeting(tmp_path)
    (d / "meeting.json").write_text(json.dumps(
        {"title": "t", "started": "old"}))
    (d / "capture.json").write_text(json.dumps({"started": "new"}))
    meta = spool.read_meta(d)
    assert meta["title"] == "t" and meta["started"] == "new"


def test_cleanup_requires_done_and_age(tmp_path):
    fresh_done = _meeting(tmp_path, "fresh", done=True)
    not_done = _meeting(tmp_path, "recording")
    old_done = _meeting(tmp_path, "old", done=True)
    past = 10 * 86_400
    marker = old_done / spool.DONE_MARKER
    os.utime(marker, (marker.stat().st_atime - past,
                      marker.stat().st_mtime - past))
    removed = spool.cleanup(tmp_path, retention_days=7)
    assert removed == [old_done]
    assert not_done.exists() and fresh_done.exists()


def test_remembered_note_follows_moved_notes_dir(tmp_path):
    d = _meeting(tmp_path)
    old = tmp_path / "old-notes" / "2026-08-31-meeting.md"
    (d / "note").write_text(str(old))
    new_dir = tmp_path / "new-notes"
    new_dir.mkdir()
    # recorded path gone, nothing moved: no note to update
    assert spool.remembered_note(d, notes_dir=new_dir) is None
    # the note moved with the notes_dir: follow it by name
    moved = new_dir / old.name
    moved.write_text("# note\n")
    assert spool.remembered_note(d, notes_dir=new_dir) == moved
    # recorded path still valid: it wins
    old.parent.mkdir()
    old.write_text("# note\n")
    assert spool.remembered_note(d, notes_dir=new_dir) == old


def _speech(d, channel, offset_s, duration_s, rate=16_000):
    import wave
    (d / channel).mkdir(parents=True, exist_ok=True)
    with wave.open(str(d / channel / f"{round(offset_s * 1000):08d}.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * round(duration_s * rate))


def test_speech_seconds_clips_to_window_across_channels(tmp_path):
    d = tmp_path / "m"
    _speech(d, "me", 0, 30)       # outside: ends at 30
    _speech(d, "me", 95, 10)      # 5 s inside [100, 200]
    _speech(d, "them", 150, 4)    # all inside
    _speech(d, "room", 198, 6)    # 2 s inside
    _speech(d, "me", 200, 5)      # starts at the end: outside
    assert spool.speech_seconds(d, 100, 200) == 11


def test_speech_seconds_skips_unreadable_segments(tmp_path):
    d = tmp_path / "m"
    _speech(d, "me", 10, 3)
    (d / "me" / "00012000.wav").write_bytes(b"not a wav")
    assert spool.speech_seconds(d, 0, 60) == 3


def test_is_quiet_needs_a_full_window_then_little_speech(tmp_path):
    d = tmp_path / "m"
    (d / "me").mkdir(parents=True)
    # Silence from the start: not quiet until a whole window has passed.
    assert not spool.is_quiet(d, 599, 600, 10)
    assert spool.is_quiet(d, 600, 600, 10)
    # A meeting that keeps talking never trips it.
    for t in range(0, 1200, 60):
        _speech(d, "room", t, 2)
    assert not spool.is_quiet(d, 1200, 600, 10)
    # Stray blips after it ends (a door, a "yeah") don't hold it open.
    _speech(d, "room", 1500, 1)
    _speech(d, "me", 1650, 1.3)
    assert spool.is_quiet(d, 1800, 600, 10)


def test_is_quiet_waits_out_a_hush_after_any_speech(tmp_path):
    # Long silence, then someone walks in: "hey" (3 s), a pause. The budget
    # alone would allow a stop; the hush holds it for two quiet minutes.
    d = tmp_path / "m"
    (d / "me").mkdir(parents=True)
    _speech(d, "me", 1000, 3)
    assert not spool.is_quiet(d, 1010, 600, 10)
    assert not spool.is_quiet(d, 1003 + 119, 600, 10)
    assert spool.is_quiet(d, 1003 + 120, 600, 10)


def test_is_quiet_sees_speech_resuming_right_away(tmp_path):
    # Silence until 10:05, then 15 s of talk, flushed: the next poll keeps going.
    d = tmp_path / "m"
    (d / "me").mkdir(parents=True)
    _speech(d, "me", 605, 15)
    assert not spool.is_quiet(d, 635, 600, 10)


def test_is_quiet_counts_speech_tapecap_still_holds(tmp_path):
    # Someone started talking and tapecap is still buffering it: nothing in
    # the spool yet, but the speaking marker vetoes the stop.
    d = tmp_path / "m"
    (d / "me").mkdir(parents=True)
    assert spool.is_quiet(d, 600, 600, 10)
    (d / "me" / "speaking").write_text("598000\n")  # even 2 s in
    assert not spool.is_quiet(d, 600, 600, 10)
    (d / "me" / "speaking").unlink()  # segment flushed
    assert spool.is_quiet(d, 600, 600, 10)


def test_capture_origin_waits_for_channel_dirs(tmp_path):
    d = tmp_path / "m"
    d.mkdir()
    assert spool.capture_origin(d) is None  # tapecap still at a permission prompt
    (d / "them").mkdir()
    assert abs(spool.capture_origin(d) - (d / "them").stat().st_birthtime) < 1e-6
