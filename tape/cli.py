"""tape CLI: record (spawn tapecap, then finalize), finalize, transcribe
ad-hoc wavs, config, doctor, cleanup. Heavy imports stay inside handlers so
`tape --help` and error paths never load a backend."""

import argparse
import json
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

# A manual recording ends itself once this little speech has landed in the
# trailing window (QUIET_MINUTES): nobody detects the end of a room meeting,
# and a forgotten one ran on for 40 min until a stop meant for it ended the
# interview that followed instead (2026-09-30). Over every recording to date,
# 10 min / 10 s fired only on that one, 10 min after its meeting ended.
# spool.is_quiet also waits out 2 min of total silence after any speech.
QUIET_MINUTES = 10
QUIET_SPEECH_S = 10


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="tape",
        description="local-first meeting recorder: audio in, markdown notes out",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    r = sub.add_parser("record", help="record a meeting now, transcribe when stopped (Ctrl+C)")
    r.add_argument("--title", default=None, help="note title")
    r.add_argument(
        "--source",
        default="manual",
        help="what started the recording (an app: zoom, teams, browser…; default manual)",
    )
    r.add_argument(
        "--profile",
        default=None,
        help="transcription profile from config (default: default_profile)",
    )
    channel_group = r.add_mutually_exclusive_group()
    channel_group.add_argument("--mic-only", action="store_true", help="record microphone only")
    channel_group.add_argument("--sys-only", action="store_true", help="record system audio only")
    r.add_argument(
        "--no-finalize",
        action="store_true",
        help="record only; transcribe later with `tape finalize`",
    )
    r.add_argument(
        "--stop-after-quiet",
        type=float,
        default=None,
        metavar="MINUTES",
        help=(
            f"stop once MINUTES pass with under {QUIET_SPEECH_S} s of speech "
            f"(default {QUIET_MINUTES} for manual recordings, off for "
            "detected ones, which stop when the app hangs up; 0 = never)"
        ),
    )

    f = sub.add_parser("finalize", help="transcribe a spooled meeting into its note")
    f.add_argument(
        "meeting",
        help="meeting id (see ~/.tape/spool/) — rerun with --profile to retranscribe",
    )
    f.add_argument("--profile", default=None, help="override the recorded profile")

    t = sub.add_parser("transcribe", help="transcribe ad-hoc wav file(s) into a meeting note")
    t.add_argument(
        "wav",
        nargs="?",
        type=Path,
        help="single mixed-channel wav (alternative to --me/--them)",
    )
    t.add_argument("--me", type=Path, help="mic-channel wav (you)")
    t.add_argument("--them", type=Path, help="system-audio wav (everyone else)")
    t.add_argument("--title", default="Meeting", help="note title")
    t.add_argument("--source", default="manual")
    t.add_argument("--profile", default=None)

    cp = sub.add_parser(
        "compare",
        help="dev: transcribe one spooled meeting with several profiles, write a side-by-side markdown",
    )
    cp.add_argument("meeting", help="meeting id (see ~/.tape/spool/)")
    cp.add_argument("profiles", nargs="+", help="two or more profile names")

    c = sub.add_parser("config", help="show effective config; `config set KEY VALUE` to change")
    c.add_argument(
        "--json",
        action="store_true",
        help="machine-readable (what the menu-bar shell consumes)",
    )
    c.add_argument(
        "--stdin",
        action="store_true",
        help="with `config set`, read JSON [[key, value], ...] pairs from stdin (keeps secrets off argv)",
    )
    c.add_argument(
        "assignment",
        nargs="*",
        metavar="set KEY VALUE…",
        help=(
            "`set KEY VALUE [KEY VALUE…]` or `set --stdin` (KEY may be profiles.<name>.<key>; "
            "one atomic write), `remove-profile NAME`, or `init`"
        ),
    )

    d = sub.add_parser("doctor", help="check system health or inspect one recording spool")
    d.add_argument("meeting", nargs="?", help="recording id for a detailed spool diagnosis")
    d.add_argument("--json", action="store_true", help="emit the diagnosis as JSON")
    sub.add_parser("cleanup", help="delete finalized audio spools past retention")

    args = parser.parse_args(argv)
    try:
        {
            "record": _record,
            "finalize": _finalize,
            "transcribe": _transcribe,
            "compare": _compare,
            "config": _config,
            "doctor": _doctor,
            "cleanup": _cleanup,
        }[args.command](args)
    except (ValueError, RuntimeError) as e:
        sys.exit(str(e))


def _find_tapecap() -> Path:
    from .engine.config import find_tapecap

    found = find_tapecap()
    if found is not None:
        return found
    raise RuntimeError(
        "tapecap not found — build it: cd shells/mac && swift build -c release"
    )


def _record(args) -> None:
    from .engine import spool
    from .engine.config import SPOOL_DIR, load_config
    from .engine.io import write_json_atomic

    cfg = load_config()
    profile_name, _ = cfg.profile(args.profile)  # validate before recording
    tapecap = _find_tapecap()

    # Ids are second-resolution: a recording started in the same second as
    # the previous one (Start New Recording, right after a start) waits for
    # the next second rather than colliding.
    SPOOL_DIR.mkdir(parents=True, exist_ok=True)
    while True:
        started = datetime.now().astimezone()
        meeting_id = f"{started:%Y%m%d-%H%M%S}"
        meeting_dir = SPOOL_DIR / meeting_id
        try:
            meeting_dir.mkdir()
            break
        except FileExistsError:
            time.sleep(0.2)
    write_json_atomic(
        meeting_dir / "meeting.json",
        {
            "id": meeting_id,
            "title": args.title,
            "source": args.source,
            "profile": profile_name,
            "started": started.isoformat(timespec="seconds"),
        },
        indent=2,
    )

    cmd = [str(tapecap), "--out", str(meeting_dir)]
    if cfg.aec:
        cmd.append("--aec")  # hardware voice processing: opt-in, experimental
    if args.mic_only:
        cmd.append("--mic-only")
    if args.sys_only:
        cmd.append("--sys-only")

    print(f"● recording {meeting_id} — Ctrl+C to stop", file=sys.stderr)

    # Stop signals stop tapecap, never this process: transcription must
    # survive them. Handlers (not KeyboardInterrupt) because duplicates are
    # real — tapebar's NSTask.interrupt() signals the whole process group, so
    # a second SIGINT arrives via uv's forwarding; with default handling it
    # killed finalize mid-import (seen 2026-08-22). SIGTERM likewise must not
    # orphan tapecap. Installed *before* spawning so no window exists where a
    # signal takes the default path.
    child: list[subprocess.Popen] = []

    def _forward_stop(_signum, _frame):
        for proc in child:
            try:
                proc.send_signal(signal.SIGINT)
            except ProcessLookupError:
                pass

    signal.signal(signal.SIGINT, _forward_stop)
    signal.signal(signal.SIGTERM, _forward_stop)
    quiet_min = args.stop_after_quiet
    if quiet_min is None:
        quiet_min = QUIET_MINUTES if args.source == "manual" else 0
    proc = subprocess.Popen(cmd)
    child.append(proc)
    while True:
        try:
            proc.wait(timeout=5)
            break
        except subprocess.TimeoutExpired:
            if not quiet_min:
                continue
            origin = spool.capture_origin(meeting_dir)
            if origin is not None and spool.is_quiet(
                meeting_dir,
                time.time() - origin,
                quiet_min * 60,
                QUIET_SPEECH_S,
            ):
                print(
                    f"stopping: under {QUIET_SPEECH_S} s of speech in the last "
                    f"{quiet_min:g} min",
                    file=sys.stderr,
                )
                # On stdout too, ahead of the note path: tapebar shows the
                # recording as stopped while this process transcribes.
                try:
                    print("stopped: quiet", flush=True)
                except BrokenPipeError:
                    pass  # tapebar gone; the stop still happens
                proc.send_signal(signal.SIGINT)
                quiet_min = 0  # stop once; keep waiting for recording to exit
    if proc.returncode not in (0, -signal.SIGINT):
        raise RuntimeError(
            f"tapecap exited with {proc.returncode}; spool kept at {meeting_dir}"
        )

    if args.no_finalize:
        print(
            f"spooled: {meeting_dir}\nfinalize with: tape finalize {meeting_id}",
            file=sys.stderr,
        )
        return
    _do_finalize(meeting_dir, cfg, args.profile)


def _finalize(args) -> None:
    from .engine.config import SPOOL_DIR, load_config

    meeting_dir = SPOOL_DIR / args.meeting
    if not meeting_dir.is_dir():
        raise ValueError(f"no such meeting spool: {meeting_dir}")
    _do_finalize(meeting_dir, load_config(), args.profile)


def _do_finalize(meeting_dir: Path, cfg, profile_override: str | None) -> None:
    from .engine.core import finalize_meeting

    note_path = finalize_meeting(meeting_dir, cfg, profile_override)
    # stderr too (it lands in the shell log): if our stdout reader is gone
    # (menubar quit mid-write), the path must survive somewhere.
    print(f"note written: {note_path}", file=sys.stderr)
    try:
        print(note_path)
    except BrokenPipeError:
        pass  # note is on disk; that's what matters


def _transcribe(args) -> None:
    channel_wavs: dict[str, Path] = {}
    if args.me:
        channel_wavs["me"] = args.me
    if args.them:
        channel_wavs["them"] = args.them
    if args.wav:
        channel_wavs["mixed"] = args.wav
    if not channel_wavs:
        raise ValueError("nothing to transcribe: pass a wav, or --me/--them")
    for path in channel_wavs.values():
        if not path.exists():
            raise ValueError(f"no such file: {path}")

    from .engine.config import load_config
    from .engine.core import transcribe_meeting
    from .engine.stt import make_backend

    cfg = load_config()
    profile_name, prof = cfg.profile(args.profile)
    backend = make_backend(prof.backend, prof.model, prof.options)
    note = transcribe_meeting(
        backend,
        channel_wavs,
        title=args.title,
        source=args.source,
        profile=profile_name,
    )
    print(note.write(cfg.notes_dir))


def _compare(args) -> None:
    from .engine.config import SPOOL_DIR, load_config
    from .engine.core import compare_profiles

    meeting_dir = SPOOL_DIR / args.meeting
    if not meeting_dir.is_dir():
        raise ValueError(f"no such meeting spool: {meeting_dir}")
    if len(args.profiles) < 2:
        raise ValueError("compare needs at least two profiles")
    print(compare_profiles(meeting_dir, load_config(), args.profiles))


def _parse_stdin_assignments(raw: str) -> list[tuple[str, str]]:
    try:
        payload = json.loads(raw)
    except ValueError as e:
        raise ValueError(f"invalid JSON on stdin: {e}") from e
    if isinstance(payload, dict):
        pairs = list(payload.items())
    elif isinstance(payload, list):
        pairs = []
        for item in payload:
            if not (isinstance(item, list) and len(item) == 2):
                raise ValueError("stdin JSON list items must be [key, value] pairs")
            pairs.append((item[0], item[1]))
    else:
        raise ValueError("stdin JSON must be a list of [key, value] pairs or an object")
    if not pairs:
        raise ValueError("no config assignments provided on stdin")
    result: list[tuple[str, str]] = []
    for key, value in pairs:
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError("config assignment keys and values must be strings")
        result.append((key, value))
    return result


def _config(args) -> None:
    from .engine.config import (
        CONFIG_PATH,
        init_config,
        load_config,
        redacted,
        remove_profile,
        set_values,
    )

    if args.stdin and args.assignment != ["set"]:
        raise ValueError("--stdin is only valid with `tape config set --stdin`")
    if args.assignment:
        if args.json:
            raise ValueError("--json only shows config; drop it to change settings")
        match args.assignment:
            case ["set"] if args.stdin:
                assignments = _parse_stdin_assignments(sys.stdin.read())
                set_values(assignments)
                keys = [key for key, _ in assignments]
                print("set " + ", ".join(keys), file=sys.stderr)
            case ["set", *pairs] if pairs and len(pairs) % 2 == 0:
                keys = pairs[::2]
                set_values(list(zip(keys, pairs[1::2], strict=True)))
                # values are never echoed: they may be secrets, and tapebar
                # routes this stream into ~/Library/Logs/tapebar.log
                print("set " + ", ".join(keys), file=sys.stderr)
            case ["remove-profile", name]:
                remove_profile(name)
                print(f"removed profile {name}", file=sys.stderr)
            case ["init"]:
                print(init_config())
            case _:
                raise ValueError(
                    "usage: tape config set KEY VALUE [KEY VALUE…] | "
                    "tape config set --stdin | "
                    "tape config remove-profile NAME | tape config init"
                )
        return
    cfg = load_config()
    if args.json:
        from .engine.stt import BACKENDS

        print(
            json.dumps(
                {
                    "notes_dir": str(cfg.notes_dir),
                    "retention_days": cfg.retention_days,
                    "aec": cfg.aec,
                    "offline_aec": cfg.offline_aec,
                    "default_profile": cfg.default_profile,
                    "profiles": {
                        name: {"backend": p.backend, "model": p.model, "options": p.options}
                        for name, p in cfg.profiles.items()
                    },
                    "backends": {
                        name: {"label": m["label"], "fields": m["fields"]}
                        for name, m in BACKENDS.items()
                    },
                }
            )
        )
        return
    print(
        f"# {CONFIG_PATH}"
        + ("" if CONFIG_PATH.exists() else " (defaults; file not present)")
    )
    print(f"notes_dir = {cfg.notes_dir}")
    print(f"retention_days = {cfg.retention_days}")
    print(f"aec = {str(cfg.aec).lower()}")
    print(f"offline_aec = {str(cfg.offline_aec).lower()}")
    print(f"default_profile = {cfg.default_profile}")
    for name, prof in cfg.profiles.items():
        opts = "".join(f" {k}={v}" for k, v in redacted(prof).items())
        print(f"[profiles.{name}] backend={prof.backend} model={prof.model}{opts}")


def _cleanup(_args) -> None:
    from .engine.config import SPOOL_DIR, load_config
    from .engine.spool import cleanup

    removed = cleanup(SPOOL_DIR, load_config().retention_days)
    print(
        f"removed {len(removed)} meeting spool(s)"
        + "".join(f"\n  {p.name}" for p in removed)
    )


def _doctor(args) -> None:
    from .engine.doctor import run

    status = run(args.meeting, json_output=args.json)
    if status:
        raise SystemExit(status)


if __name__ == "__main__":
    main()
