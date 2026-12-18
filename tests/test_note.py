import pytest
from datetime import datetime, timedelta

from tape.engine.note import MeetingNote, Utterance, _clock, _slug


def _note(**kw):
    start = datetime(2026, 8, 22, 10, 0, 3).astimezone()
    defaults = dict(title="Weekly sync", started=start,
                    ended=start + timedelta(minutes=42),
                    utterances=[
                        Utterance("them", 9.2, 12.0, "first item"),
                        Utterance("me", 4.1, 6.5, "shall we start?"),
                    ],
                    source="zoom", profile="local", stt_model="test-model")
    defaults.update(kw)
    return MeetingNote(**defaults)


def test_render_frontmatter_and_order():
    text = _note().render()
    assert text.startswith("---\ntape:")
    assert 'title: "Weekly sync"' in text
    assert "duration_min: 42" in text
    assert 'profile: "local"' in text
    assert 'channels: ["me", "them"]' in text
    # merged chronologically across channels
    assert text.index("**me:**") < text.index("**them:**")


def test_render_speaker_label():
    text = _note(utterances=[
        Utterance("them", 1.0, 2.0, "hi", speaker="Speaker 2")]).render()
    assert "**them/Speaker 2:** hi" in text


def test_mic_in_frontmatter_only_when_known():
    assert 'mic: "AirPods Pro"' in _note(mic="AirPods Pro").render()
    assert "mic:" not in _note().render()


def test_user_owns_notes_section():
    text = _note().render()
    assert text.index("## Notes") < text.index("## Transcript")


def test_write_collision_suffix(tmp_path):
    p1 = _note().write(tmp_path)
    p2 = _note().write(tmp_path)
    assert p1.name == "2026-08-22-weekly-sync.md"
    assert p2.name == "2026-08-22-weekly-sync-2.md"


def test_frontmatter_is_valid_yaml_with_hostile_title():
    yaml = pytest.importorskip("yaml")
    text = _note(title='Review: Q3 "budget" #final\nplan').render()
    frontmatter = text.split("---\n")[1]
    parsed = yaml.safe_load(frontmatter)
    assert parsed["title"] == 'Review: Q3 "budget" #final plan'
    assert parsed["source"] == "zoom"
    assert parsed["channels"] == ["me", "them"]


def test_clock_and_slug():
    assert _clock(3661.9) == "01:01:01"
    assert _slug("1:1 w/ Sam!") == "1-1-w-sam"
    assert _slug("???") == "meeting"


def test_update_in_place_keeps_human_content(tmp_path):
    first = _note(title="Meeting 2026-08-22 10:00")
    path = first.write(tmp_path)
    # the human edits: notes, a title, and a section after the transcript
    text = path.read_text()
    text = text.replace('title: "Meeting 2026-08-22 10:00"', 'title: "Roadmap sync"')
    text = text.replace("## Notes\n\n\n", "## Notes\n\n- decided: ship v1\n- todo: ping Sam\n\n")
    text += "\n## Action items\n\n- [ ] follow up\n"
    path.write_text(text)

    second = _note(title="Meeting 2026-08-22 10:00",
                   utterances=[Utterance("them", 1.0, 2.0, "better transcript", speaker="Speaker 1")])
    second.update_in_place(path)
    new = path.read_text()
    assert 'title: "Roadmap sync"' in new                     # edited title kept
    assert "- decided: ship v1\n- todo: ping Sam" in new       # notes kept
    assert "**them/Speaker 1:** better transcript" in new      # transcript replaced
    assert "shall we start?" not in new
    assert new.rstrip().endswith("## Action items\n\n- [ ] follow up")  # trailing section kept
    assert new.count("## Transcript") == 1 and new.count("## Notes") == 1


def test_update_in_place_takes_new_explicit_title(tmp_path):
    path = _note(title="Meeting 2026-08-22 10:00").write(tmp_path)
    _note(title="Interview: Sam").update_in_place(path, title_was_auto=False)
    assert 'title: "Interview: Sam"' in path.read_text()


def test_human_parts_survive_transcript_heading_in_notes_and_quoted_title(tmp_path):
    note = _note(title="Meeting 2026-08-22 10:00")
    path = note.write(tmp_path)
    text = path.read_text()
    text = text.replace('title: "Meeting 2026-08-22 10:00"', 'title: "Roadmap \\"Q3\\" sync"')
    text = text.replace("## Notes\n\n\n", "## Notes\n\n## Transcript\n\n(my own heading, not the engine's)\n\n")
    path.write_text(text)
    _note(title="Meeting 2026-08-22 10:00",
          utterances=[Utterance("me", 1.0, 2.0, "fresh line")]).update_in_place(path)
    new = path.read_text()
    assert 'title: "Roadmap \\"Q3\\" sync"' in new           # escaped quotes recovered
    assert "(my own heading, not the engine's)" in new           # notes kept, heading and all
    assert new.count("fresh line") == 1 and "shall we start?" not in new
    assert new.count("<!-- tape:transcript") == 1


def test_legacy_note_without_marker_or_notes_heading(tmp_path):
    legacy = ("---\ntape: 0.1.0\ntitle: \"Old\"\n---\n\n# Old\n\nsome thoughts I typed\n\n"
              "## Transcript\n\n- `00:00:01` **me:** old line\n")
    path = tmp_path / "old.md"
    path.write_text(legacy)
    _note(title="Meeting 2026-08-22 10:00",
          utterances=[Utterance("me", 1.0, 2.0, "new line")]).update_in_place(path)
    new = path.read_text()
    assert "some thoughts I typed" in new and "old line" not in new and "new line" in new


def test_legacy_note_prefers_engine_shaped_transcript_over_trailing_human_heading(tmp_path):
    legacy = ("---\ntape: 0.1.0\ntitle: \"Old\"\n---\n\n# Old\n\n## Notes\n\nmy notes\n\n"
              "## Transcript\n\n- `00:00:01` **me:** old line\n\n"
              "## Transcript\n\nA human-authored appendix.\n")
    path = tmp_path / "old.md"
    path.write_text(legacy)
    _note(title="Meeting 2026-08-22 10:00",
          utterances=[Utterance("me", 1.0, 2.0, "new line")]).update_in_place(path)
    new = path.read_text()
    assert "old line" not in new
    assert "new line" in new
    assert "## Transcript\n\nA human-authored appendix." in new
    assert not list(tmp_path.glob("*.tmp"))  # atomic update leaves no staging files


def test_update_in_place_preserves_permissions_and_follows_symlinks(tmp_path):
    target = tmp_path / "real-note.md"
    target.write_text(_note(title="Linked").render(notes_body="- keep me"))
    target.chmod(0o644)
    link = tmp_path / "link-note.md"
    link.symlink_to(target)

    _note(title="Linked", utterances=[Utterance("me", 1.0, 2.0, "updated")]).update_in_place(link)
    assert link.is_symlink()
    assert target.stat().st_mode & 0o777 == 0o644
    text = target.read_text()
    assert "- keep me" in text and "updated" in text
