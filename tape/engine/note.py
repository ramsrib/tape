"""The meeting note: frontmatter schema, markdown rendering, file placement.

Ownership rule (see ARCHITECTURE.md): the engine owns the frontmatter and the
`## Transcript` section; the human owns `## Notes`, any trailing sections, and
an edited title when the recording had none. Re-finalizing updates the note in
place atomically so human content always survives.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from importlib import metadata
from pathlib import Path

from .io import write_text_atomic

try:
    TAPE_VERSION = metadata.version("tape")
except metadata.PackageNotFoundError:
    TAPE_VERSION = "0.1.0"

# Marks where the engine-owned transcript begins, so a "## Transcript" heading
# typed inside the human's notes can't be mistaken for it.
TRANSCRIPT_MARKER = "<!-- tape:transcript — engine-owned below this line -->"


@dataclass(frozen=True)
class Utterance:
    """A transcribed span on the meeting clock (seconds from meeting start)."""

    channel: str  # "me" | "them" | "room" | "mixed"
    start: float
    end: float
    text: str
    speaker: str | None = None  # diarization label within the channel, if any


@dataclass
class MeetingNote:
    title: str
    started: datetime
    ended: datetime
    utterances: list[Utterance]
    source: str = "manual"
    profile: str = "local"
    stt_model: str = ""
    mic: str | None = None  # input device, for transcript-quality debugging
    tags: list[str] = field(default_factory=lambda: ["meeting"])

    def render(self, notes_body: str = "", trailing: str = "") -> str:
        """notes_body: the human's `## Notes` content to carry over;
        trailing: any sections they added after the transcript."""
        duration_min = max(0, round((self.ended - self.started).total_seconds() / 60))
        channels = sorted({u.channel for u in self.utterances})
        lines = [
            "---",
            f"tape: {TAPE_VERSION}",
            f"title: {yaml_str(self.title)}",
            f"date: {self.started:%Y-%m-%d}",
            f"started: {self.started.isoformat(timespec='seconds')}",
            f"ended: {self.ended.isoformat(timespec='seconds')}",
            f"duration_min: {duration_min}",
            f"source: {yaml_str(self.source)}",
            f"profile: {yaml_str(self.profile)}",
            f"stt: {yaml_str(self.stt_model)}",
            *([f"mic: {yaml_str(self.mic)}"] if self.mic else []),
            f"channels: [{', '.join(yaml_str(c) for c in channels)}]",
            f"tags: [{', '.join(yaml_str(t) for t in self.tags)}]",
            "---",
            "",
            f"# {self.title}",
            "",
            "## Notes",
            "",
            *(notes_body.strip("\n").splitlines() + [""] if notes_body.strip() else []),
            "",
            TRANSCRIPT_MARKER,
            "## Transcript",
            "",
        ]
        for u in sorted(self.utterances, key=lambda u: u.start):
            who = f"{u.channel}/{u.speaker}" if u.speaker else u.channel
            lines.append(f"- `{format_clock(u.start)}` **{who}:** {u.text}")
        lines.append("")
        text = "\n".join(lines)
        if trailing.strip():
            text += "\n" + trailing.strip("\n") + "\n"
        return text

    def update_in_place(self, path: Path, title_was_auto: bool = True) -> Path:
        """Re-finalize: the engine rewrites frontmatter and `## Transcript`;
        everything the human owns survives — the `## Notes` body, sections
        they added after the transcript, and a title they edited (when the
        recording itself had none: title_was_auto)."""
        target = path.resolve() if path.is_symlink() else path
        old = target.read_text()
        notes_body, trailing, old_title = _human_parts(old)
        if title_was_auto and old_title and old_title != self.title:
            self.title = old_title
        mode = target.stat().st_mode & 0o777
        write_text_atomic(target, self.render(notes_body=notes_body, trailing=trailing), mode=mode)
        return path

    def write(self, notes_dir: Path) -> Path:
        notes_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{self.started:%Y-%m-%d}-{_slug(self.title)}"
        # Exclusive create reserves the name: two finalizers can run at once
        # (a recording transcribes while the next records), and same-minute
        # recordings share a default title, so exists-then-write could let
        # both land on one file.
        text = self.render()
        n = 1
        while True:
            path = notes_dir / (f"{stem}.md" if n == 1 else f"{stem}-{n}.md")
            try:
                with path.open("x") as f:
                    f.write(text)
                return path
            except FileExistsError:
                n += 1


def _human_parts(text: str) -> tuple[str, str, str | None]:
    """(notes body, sections after the transcript, frontmatter title).

    The transcript starts at the engine marker. In legacy notes without one,
    the last heading followed by a timestamped transcript bullet wins; only
    when none match do we fall back to the last heading. With no `## Notes`
    heading, everything between the H1 and the transcript counts as notes."""
    marker = text.find(TRANSCRIPT_MARKER)
    if marker >= 0:
        transcript_at = marker
        heading = re.compile(r"^## Transcript\n", re.M).search(text, marker)
        body_from = heading.end() if heading else marker
    else:
        headings = list(re.finditer(r"^## Transcript\n", text, re.M))
        shaped = []
        for candidate in headings:
            following = text[candidate.end() :]
            first = next((line for line in following.splitlines() if line.strip()), "")
            if re.match(r"^- `\d{2}:\d{2}:\d{2}`", first):
                shaped.append(candidate)
        chosen = shaped[-1] if shaped else (headings[-1] if headings else None)
        transcript_at = chosen.start() if chosen else len(text)
        body_from = chosen.end() if chosen else len(text)

    notes = re.search(r"^## Notes\n", text[:transcript_at], re.M)
    if notes:
        notes_body = text[notes.end() : transcript_at]
    else:
        h1 = re.search(r"^# .*\n", text, re.M)
        notes_body = text[h1.end() : transcript_at] if h1 else ""

    after = text[body_from:]
    nxt = re.search(r"^## ", after, re.M)
    trailing = after[nxt.start() :] if nxt else ""

    old_title = None
    m = re.search(r'^title: (".*")$', text, re.M)
    if m:
        try:
            old_title = json.loads(m.group(1))  # yaml_str emits JSON-compatible quoting
        except ValueError:
            old_title = None
    return notes_body, trailing, old_title


def yaml_str(value: str) -> str:
    """Frontmatter takes user-controlled text (titles); always double-quote
    so 'Review: Q3' or a stray # can't break or retype the YAML."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{escaped}"'


def format_clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _slug(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug or "meeting"


# Backwards-compatible aliases
_yaml_str = yaml_str
_clock = format_clock
