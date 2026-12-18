"""Read-only health and spool diagnostics for ``tape doctor``."""

import importlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from . import aec, spool, stt
from .config import CONFIG_PATH, SPOOL_DIR, TAPE_HOME, find_tapecap, load_config

IN_PROGRESS_GRACE_S = 12 * 3600  # a fresh spool without capture.json is a live recording


def inspect(
    meeting_id: str | None = None,
    *,
    config_path: Path | None = None,
    spool_dir: Path | None = None,
    tapecap_path: Path | None = None,
) -> dict:
    """Return the same structured diagnosis used by text and JSON output."""
    config_path = CONFIG_PATH if config_path is None else Path(config_path)
    spool_dir = SPOOL_DIR if spool_dir is None else Path(spool_dir)
    if tapecap_path is None:
        tapecap_path = find_tapecap() or (TAPE_HOME / "bin" / "tapecap")
    else:
        tapecap_path = Path(tapecap_path)
    if meeting_id is not None:
        try:
            notes_dir = load_config(config_path).notes_dir
        except Exception:  # noqa: BLE001 - a broken config still allows a spool diagnosis
            notes_dir = None
        return _inspect_meeting(meeting_id, spool_dir, notes_dir)
    return _inspect_system(config_path, spool_dir, tapecap_path)


def run(
    meeting_id: str | None = None,
    *,
    json_output: bool = False,
    config_path: Path | None = None,
    spool_dir: Path | None = None,
    tapecap_path: Path | None = None,
) -> int:
    data = inspect(
        meeting_id,
        config_path=config_path,
        spool_dir=spool_dir,
        tapecap_path=tapecap_path,
    )
    print(json.dumps(data, indent=2, sort_keys=True) if json_output else render(data))
    return 0 if data["healthy"] else 1


def _is_recording_in_progress(meeting_dir: Path) -> tuple[bool, float]:
    age_s = max(0.0, datetime.now(UTC).timestamp() - meeting_dir.stat().st_mtime)
    ended = (meeting_dir / "capture.json").exists()
    return (not ended and age_s < IN_PROGRESS_GRACE_S), age_s


def _inspect_system(config_path: Path, spool_dir: Path, tapecap_path: Path) -> dict:
    problems: list[str] = []
    tapecap_present = tapecap_path.is_file() and os.access(tapecap_path, os.X_OK)
    result: dict = {
        "config": {"path": str(config_path)},
        "profiles": [],
        "speexdsp": {"found": False},
        "tapecap": {"path": str(tapecap_path), "present": tapecap_present},
        "notes_dir": {},
        "spools": [],
        "problems": problems,
    }
    try:
        cfg = load_config(config_path)
        result["config"]["status"] = "ok"
    except Exception as e:  # noqa: BLE001 - malformed config is doctor output
        result["config"].update(status="error", error=str(e))
        problems.append(f"config: {e}")
        cfg = None

    for name, profile in sorted(cfg.profiles.items()) if cfg else []:
        entry: dict = {
            "name": name,
            "backend": profile.backend,
            "model": profile.model,
            "importable": False,
            "secrets": {},
        }
        manifest = stt.BACKENDS.get(profile.backend)
        if manifest is None:
            entry["error"] = "unknown backend"
            problems.append(f"profile {name}: unknown backend {profile.backend}")
        else:
            module_name, _, attr = manifest["factory"].partition(":")
            try:
                module = importlib.import_module(module_name)
                getattr(module, attr)
                entry["importable"] = True
            except Exception as e:  # noqa: BLE001 - imports can fail for native dependencies
                entry["error"] = str(e)
                problems.append(f"profile {name}: backend {profile.backend} is not importable")
            for field in manifest.get("fields", []):
                if field.get("type") == "secret":
                    env_key = field.get("env_key")
                    present = bool(profile.options.get(field["key"])) or bool(
                        env_key and os.environ.get(env_key)
                    )
                    entry["secrets"][field["key"]] = "present" if present else "missing"
                    if not present:
                        problems.append(f"profile {name}: secret {field['key']} is missing")
        result["profiles"].append(entry)

    library = aec.find_library()
    result["speexdsp"] = {"found": library is not None}
    if library is None:
        problems.append("speexdsp library not found")
    if not tapecap_present:
        problems.append(f"tapecap binary not found or not executable at {tapecap_path}")

    if cfg:
        notes_exists = cfg.notes_dir.is_dir()
        notes_writable = notes_exists and os.access(cfg.notes_dir, os.W_OK)
        result["notes_dir"] = {
            "path": str(cfg.notes_dir),
            "exists": notes_exists,
            "writable": notes_writable,
        }
        if not notes_exists:
            problems.append(f"notes directory does not exist: {cfg.notes_dir}")
        elif not notes_writable:
            problems.append(f"notes directory is not writable: {cfg.notes_dir}")
    else:
        result["notes_dir"] = {"path": None, "exists": False, "writable": False}

    if spool_dir.exists():
        notes_dir = cfg.notes_dir if cfg else None
        for meeting_dir in sorted(p for p in spool_dir.iterdir() if p.is_dir()):
            entry, entry_problems = _spool_summary(meeting_dir, notes_dir)
            result["spools"].append(entry)
            problems.extend(entry_problems)
    result["healthy"] = not problems
    return result


def _spool_summary(meeting_dir: Path, notes_dir: Path | None = None) -> tuple[dict, list[str]]:
    problems = []
    channels = spool.channel_details(meeting_dir)
    note = _note_status(meeting_dir, notes_dir)
    final = _finalize_status(meeting_dir)
    recording, age_s = _is_recording_in_progress(meeting_dir)
    entry = {
        "id": meeting_dir.name,
        "age_s": round(age_s, 1),
        "channels": sorted(channels),
        "segments": {name: data["segments"] for name, data in channels.items()},
        "done": (meeting_dir / spool.DONE_MARKER).exists(),
        "recording": recording,
        "note": note,
        "finalize": final,
    }
    if not recording:
        if not entry["done"]:
            problems.append(f"{meeting_dir.name}: not finalized")
        if not note["written"]:
            problems.append(f"{meeting_dir.name}: note was not written")
        elif not note["exists"]:
            problems.append(f"{meeting_dir.name}: note is missing")
    if final["status"] == "error":
        problems.append(f"{meeting_dir.name}: finalize reported an error")
    # finalize.json absent on a done spool is a pre-diagnostics recording,
    # reported in the listing but not a problem.
    return entry, problems


def _inspect_meeting(meeting_id: str, spool_dir: Path, notes_dir: Path | None = None) -> dict:
    meeting_dir = spool_dir / meeting_id
    problems: list[str] = []
    result: dict = {"meeting_id": meeting_id, "spool": str(meeting_dir), "problems": problems}
    if not meeting_dir.is_dir():
        problems.append(f"no such recording spool: {meeting_id}")
        result["healthy"] = False
        return result
    recording, _ = _is_recording_in_progress(meeting_dir)
    result["capture"] = _read_json(meeting_dir / "capture.json")
    result["aec"] = _read_json(meeting_dir / "me.clean" / "aec.json")
    result["finalize"] = _read_json(meeting_dir / "finalize.json")
    result["channels"] = spool.channel_details(meeting_dir)
    result["caches"] = sorted(
        str(path.relative_to(meeting_dir))
        for path in meeting_dir.rglob("*.json")
        if path.name not in {"meeting.json", "capture.json", "aec.json", "finalize.json"}
    )
    result["note"] = _note_status(meeting_dir, notes_dir)
    result["done"] = (meeting_dir / spool.DONE_MARKER).exists()
    result["recording"] = recording
    if not recording:
        if not result["done"]:
            problems.append(f"{meeting_id}: not finalized")
        if not result["note"]["written"]:
            problems.append(f"{meeting_id}: note was not written")
        elif not result["note"]["exists"]:
            problems.append(f"{meeting_id}: note is missing")
    if isinstance(result["finalize"], dict) and result["finalize"].get("error"):
        problems.append(f"{meeting_id}: finalize reported an error")
    result["healthy"] = not problems
    return result


def _read_json(path: Path):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as e:
        return {"error": f"unreadable {path.name}: {e}"}


def _note_status(meeting_dir: Path, notes_dir: Path | None = None) -> dict:
    pointer = meeting_dir / "note"
    if not pointer.exists():
        return {"path": None, "written": False, "exists": False, "moved": False}
    try:
        value = pointer.read_text().strip()
    except OSError:
        value = ""
    path = Path(value) if value else None
    # The same moved-notes rule finalize follows: a dangling pointer whose
    # filename sits in the current notes_dir means the notes were relocated.
    moved = bool(
        path
        and not path.exists()
        and notes_dir is not None
        and (notes_dir / path.name).exists()
    )
    if moved and notes_dir is not None and path is not None:
        path = notes_dir / path.name
    return {
        "path": str(path) if path else None,
        "written": bool(path),
        "exists": bool(path and path.exists()),
        "moved": moved,
    }


def _finalize_status(meeting_dir: Path) -> dict:
    data = _read_json(meeting_dir / "finalize.json")
    if data is None:
        return {"status": "absent"}
    if isinstance(data, dict) and data.get("error"):
        return {"status": "error", "error": data["error"]}
    return {"status": "ok"}


def render(data: dict) -> str:
    """Render an inspect result without exposing profile option values."""
    lines = []
    if "meeting_id" in data:
        lines.append(f"recording {data['meeting_id']}: {data['spool']}")
        if data.get("recording"):
            lines.append("status: recording in progress")
        lines.append(f"capture.json: {json.dumps(data.get('capture'), sort_keys=True)}")
        lines.append(f"aec.json: {json.dumps(data.get('aec'), sort_keys=True)}")
        lines.append(f"finalize.json: {json.dumps(data.get('finalize'), sort_keys=True)}")
        for name, values in data.get("channels", {}).items():
            lines.append(
                f"channel {name}: {values['segments']} segments, {values['duration_s']:.1f}s"
            )
        caches = data.get("caches", [])
        lines.append("transcription caches: " + (", ".join(caches) if caches else "none"))
        note = data.get("note", {})
        lines.append(
            f"note: {note.get('path') or 'not written'} "
            f"({'exists' if note.get('exists') else 'missing'})"
        )
    else:
        config = data["config"]
        lines.append(f"config {config['path']}: {config.get('status')}")
        for profile in data.get("profiles", []):
            secrets = ", ".join(
                f"{key} {status}" for key, status in profile["secrets"].items()
            )
            lines.append(
                f"profile {profile['name']}: {profile['backend']}/{profile['model']}, "
                f"backend {'ok' if profile['importable'] else 'unavailable'}"
                + (f", {secrets}" if secrets else "")
            )
        lines.append(f"speexdsp: {'found' if data['speexdsp']['found'] else 'not found'}")
        lines.append(
            f"tapecap: {'present' if data['tapecap']['present'] else 'missing'} "
            f"({data['tapecap']['path']})"
        )
        notes = data["notes_dir"]
        lines.append(
            f"notes directory: {notes.get('path')} "
            f"({'writable' if notes.get('writable') else 'problem'})"
        )
        for entry in data.get("spools", []):
            counts = (
                ",".join(f"{name}:{count}" for name, count in entry["segments"].items())
                or "none"
            )
            state = (
                "recording"
                if entry.get("recording")
                else f"done {'yes' if entry['done'] else 'no'}, "
                f"note written {'yes' if entry['note']['written'] else 'no'}, "
                f"exists {'yes' if entry['note']['exists'] else 'no'}, "
                f"finalize.json {entry['finalize']['status']}"
            )
            lines.append(
                f"{entry['id']}: age {entry['age_s']:.0f}s, channels "
                f"{','.join(entry['channels']) or 'none'}, segments {counts}, {state}"
            )
    if data.get("problems"):
        lines.extend(f"problem: {problem}" for problem in data["problems"])
    return "\n".join(lines)
