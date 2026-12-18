"""Meeting finalization, crosstalk filtering, and profile comparison."""

import bisect
import difflib
import re
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import spool, stt
from .cache import (
    CACHE_VERSION,
    cache_path as _cache_path,
    transcribe_segment_cached,
    write_cache as _write_cache,
)
from .config import Config
from .io import write_json_atomic
from .note import TAPE_VERSION, MeetingNote, Utterance, format_clock, yaml_str
from .stt import make_backend
from .transcribe import transcribe_channel, transcribe_meeting, transcribe_spool

__all__ = [
    "CACHE_VERSION",
    "_cache_path",
    "_write_cache",
    "compare_profiles",
    "drop_crosstalk",
    "finalize_meeting",
    "transcribe_channel",
    "transcribe_meeting",
    "transcribe_segment_cached",
]


def _log(msg: str) -> None:
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {msg}", file=sys.stderr, flush=True)


def _parse_ts(value: str) -> datetime:
    """capture.json timestamps are UTC ('…Z'); render notes on the local
    clock or an evening meeting files under tomorrow's date."""
    return datetime.fromisoformat(value).astimezone()


def finalize_meeting(
    meeting_dir: Path,
    cfg: Config,
    profile_override: str | None = None,
) -> Path:
    """Transcribe a spooled meeting and write its note. Re-runnable: running
    it again (retry, or another profile) updates the same note in place —
    this is retranscription, which is why the spool outlives finalize."""
    report_path = meeting_dir / "finalize.json"
    report: dict = {
        "v": 1,
        "finalized_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "profile": None,
        "backend": None,
        "model": None,
        "source_audio": "me",
        "aec": {"skipped": "not attempted"},
        "channels": {},
        "transcription": {"mode": None, "cache": {}, "failures": 0, "elapsed_s": 0.0},
        "crosstalk_dropped": 0,
        "utterances": 0,
        "note": None,
    }
    meeting_id = meeting_dir.name
    last_end = 0.0
    try:
        meta = spool.read_meta(meeting_dir)
        meeting_id = meta.get("id", meeting_dir.name)
        profile_name, prof = cfg.profile(profile_override or meta.get("profile"))
        report.update(profile=profile_name, backend=prof.backend, model=prof.model)
        backend = make_backend(prof.backend, prof.model, prof.options)

        aec_applied, aec_report = _maybe_cancel_echo(meeting_dir, cfg)
        report["source_audio"] = "me.clean" if aec_applied else "me"
        report["aec"] = aec_report
        transcription = report["transcription"]
        transcribe_started = time.perf_counter()
        utterances, last_end = transcribe_spool(
            backend,
            stt.BACKENDS[prof.backend],
            meeting_dir,
            use_clean=aec_applied,
            diagnostics=transcription,
            log=_log,
        )
        transcription["elapsed_s"] = round(time.perf_counter() - transcribe_started, 3)
        report["channels"] = spool.channel_report(meeting_dir, use_clean=aec_applied)
        real_utterances = transcription.pop("real_utterances", len(utterances))
        if transcription["failures"] > 0 and real_utterances == 0:
            raise RuntimeError(
                f"transcription failed with no recovered speech "
                f"({transcription['failures']} segment(s) failed); "
                f"keeping spool at {meeting_dir} for retry"
            )
        if not utterances:
            raise ValueError(f"no transcribable audio in {meeting_dir}")

        utterances, bleed = drop_crosstalk(utterances)
        report["crosstalk_dropped"] = bleed
        if bleed:
            _log(f"dropped {bleed} mic lines that duplicated the far side (speaker bleed)")

        # Infer the meeting kind for manual recordings: if the system-audio
        # channel heard no speech at all, nobody was on a call — the mic heard a
        # room, so labeling every line "me" would be wrong. Auto-detected calls
        # (source zoom/teams/…) keep me/them even if the far side stayed quiet.
        channels_heard = {u.channel for u in utterances}
        if meta.get("source", "manual") == "manual" and "them" not in channels_heard:
            utterances = [
                replace(u, channel="room") if u.channel == "me" else u
                for u in utterances
            ]

        started = (
            _parse_ts(meta["started"])
            if meta.get("started")
            else datetime.now().astimezone() - timedelta(seconds=last_end)
        )
        ended = (
            _parse_ts(meta["ended"])
            if meta.get("ended")
            else started + timedelta(seconds=last_end)
        )

        title_was_auto = not meta.get("title")
        note = MeetingNote(
            title=meta.get("title") or f"Meeting {started:%Y-%m-%d %H:%M}",
            started=started,
            ended=ended,
            utterances=utterances,
            source=meta.get("source", "manual"),
            profile=profile_name,
            stt_model=backend.model_id,
            mic=meta.get("mic_device"),
        )
        existing = spool.remembered_note(meeting_dir, notes_dir=cfg.notes_dir)
        path = (
            note.update_in_place(existing, title_was_auto=title_was_auto)
            if existing
            else note.write(cfg.notes_dir)
        )
        spool.remember_note(meeting_dir, path)
        spool.mark_done(meeting_dir)
        report["utterances"] = len(utterances)
        report["note"] = str(path)
    except Exception as e:
        report["error"] = str(e)
        write_json_atomic(report_path, report)
        raise

    write_json_atomic(report_path, report)
    aec_summary = (
        f"aec {report['aec']['cancelled_db']} dB"
        if report["aec"].get("applied")
        else "aec skipped"
    )
    _log(
        f"finalized {meeting_id}: duration {last_end:.1f}s, "
        f"{report['transcription']['mode']} {report['backend']}/{report['model']}, "
        f"{aec_summary}, crosstalk dropped {report['crosstalk_dropped']}, note {path}"
    )
    return path


def _maybe_cancel_echo(meeting_dir: Path, cfg: Config) -> tuple[bool, dict]:
    """Offline AEC on the mic channel for calls. Never fatal: without the
    library or without far-end audio we transcribe the raw mic. Returns
    (cleaned_audio_in_use, report_dict)."""
    if not cfg.offline_aec:
        return False, {"skipped": "offline_aec disabled"}
    from . import aec

    try:
        report = aec.clean_meeting(meeting_dir, log=_log)
    except Exception as e:  # noqa: BLE001
        _log(f"aec: failed ({e}) — transcribing the raw mic")
        return False, {"error": str(e)}
    if report and report.get("applied"):
        _log(
            f"aec: {report['cancelled_db']} dB of far-side echo removed from the mic "
            f"channel (lag {report['lag_ms']} ms, {report['segments']} segments)"
        )
        return True, report
    if report:
        _log(
            f"aec: no usable echo to cancel ({report['echo_frames']} overlapping frames, "
            f"{report['cancelled_db']} dB) — keeping the raw mic"
        )
        return False, report
    return False, {"skipped": "unavailable or no overlapping channels"}


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", text.lower()).strip()


def drop_crosstalk(
    utterances: list[Utterance],
    lead: float = 0.3,
    lag: float = 0.5,
    similarity: float = 0.6,
    min_chars: int = 12,
) -> tuple[list[Utterance], int]:
    """On speakers, the mic hears the far side too, so `me` gets a garbled
    duplicate of every `them` line ("I think Alex is joining by home" vs
    "…by phone"). Bleed has a shape: the far-side utterance spans the start
    of the mic line and the text reads alike. Only that shape is dropped, and
    short lines are never evidence. A genuine immediate verbatim echo-back
    inside the span is an accepted false positive. Text-level second net
    behind the offline audio canceller."""
    them = sorted((u for u in utterances if u.channel == "them"), key=lambda u: u.start)
    if not them:
        return utterances, 0
    starts = [v.start for v in them]
    max_duration = max((max(0.0, v.end - v.start) for v in them), default=0.0)
    kept, dropped = [], 0
    for u in utterances:
        if u.channel != "me":
            kept.append(u)
            continue
        mine = _normalize(u.text)
        if len(mine) < min_chars or len(mine.split()) < 3:
            kept.append(u)
            continue
        echo = False
        lo = bisect.bisect_left(starts, u.start - lag - max_duration)
        hi = bisect.bisect_right(starts, u.start + lead)
        for v in them[lo:hi]:
            if v.end < u.start - lag:
                continue
            theirs = _normalize(v.text)
            ratio = difflib.SequenceMatcher(None, mine, theirs).ratio()
            if ratio >= similarity or (len(mine) >= 15 and mine in theirs):
                echo = True
                break
        if echo:
            dropped += 1
        else:
            kept.append(u)
    return kept, dropped


def compare_profiles(
    meeting_dir: Path,
    cfg: Config,
    profile_names: list[str],
) -> Path:
    """Development tool: run one spooled meeting through several profiles and
    write a side-by-side markdown (with per-profile wall time) into notes_dir.
    Raw channel labels, no room inference or crosstalk dedup — this is about
    backend quality."""
    meta = spool.read_meta(meeting_dir)
    meeting_id = meta.get("id", meeting_dir.name)
    aec_applied, _ = _maybe_cancel_echo(meeting_dir, cfg)
    sections = []
    for name in profile_names:
        profile_name, prof = cfg.profile(name)
        backend = make_backend(prof.backend, prof.model, prof.options)
        t0 = time.perf_counter()
        utterances, _ = transcribe_spool(
            backend,
            stt.BACKENDS[prof.backend],
            meeting_dir,
            use_clean=aec_applied,
            log=_log,
        )
        elapsed = time.perf_counter() - t0
        sections.append((profile_name, backend.model_id, elapsed, utterances))

    today = datetime.now().astimezone()
    lines = [
        "---",
        f"tape: {TAPE_VERSION}",
        f"title: {yaml_str('Compare ' + meeting_id)}",
        f"date: {today:%Y-%m-%d}",
        f"meeting: {yaml_str(meeting_id)}",
        f"profiles: [{', '.join(yaml_str(s[0]) for s in sections)}]",
        "tags: [compare]",
        "---",
        "",
        f"# Compare {meeting_id}",
    ]
    for profile_name, model_id, elapsed, utterances in sections:
        lines += ["", f"## {profile_name} — {model_id} ({elapsed:.1f}s)", ""]
        for u in sorted(utterances, key=lambda u: u.start):
            who = f"{u.channel}/{u.speaker}" if u.speaker else u.channel
            lines.append(f"- `{format_clock(u.start)}` **{who}:** {u.text}")
    lines.append("")

    cfg.notes_dir.mkdir(parents=True, exist_ok=True)
    text = "\n".join(lines)
    stem = f"{today:%Y-%m-%d}-compare-{meeting_id}"
    n = 1
    while True:
        path = cfg.notes_dir / (f"{stem}.md" if n == 1 else f"{stem}-{n}.md")
        try:
            with path.open("x") as f:
                f.write(text)
            return path
        except FileExistsError:
            n += 1
