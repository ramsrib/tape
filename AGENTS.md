# tape — conventions for agents and contributors

## Repo map

- `tape/cli.py` — CLI entry point (`record`, `finalize`, `transcribe`, `compare`, `config`, `doctor`, `cleanup`).
- `tape/engine/` — core batch engine (never imports `tape.backends`):
  - `config.py` + `_toml.py` — `~/.tape/config.toml` schema, validation, locked atomic edits, `find_tapecap()`.
  - `stt.py` — `Backend` protocol, `Segment`, `BACKENDS` manifest registry.
  - `spool.py` — spool layout, metadata merge, segment iteration, quiet detection, retention cleanup.
  - `aec.py` — offline echo cancellation via `libspeexdsp` (`ctypes`).
  - `cache.py` — content-hashed per-segment and stitched result caches.
  - `transcribe.py` — per-segment and stitched channel transcription execution.
  - `core.py` — `finalize_meeting`, `drop_crosstalk`, `compare_profiles`.
  - `note.py` — frontmatter, markdown rendering, atomic in-place updates preserving human sections.
  - `doctor.py` — read-only health and spool diagnostics.
  - `io.py` — shared atomic file writes (`write_text_atomic`, `write_json_atomic`).
- `tape/backends/` — plugin implementations (`local.py` parakeet-mlx, `deepgram.py` prerecorded API).
- `shells/mac/` — Swift package (`Package.swift`):
  - `Sources/TapeCapCore/` + `Sources/tapecap/` — Core Audio process tap + `AVAudioEngine` mic recorder.
  - `Sources/TapeBarCore/` + `Sources/tapebar/` — menu-bar app, `Codable` `EngineClient`, detection, native Settings.
  - `Tests/TapeMacTests/` — unit tests for both Swift core libraries.
- `docs/contracts.md` — cross-process spool, JSON, and CLI stdout contracts.

## Verification

- **Run `make check` after changes** — runs `ruff`, `pytest`, `swift test`, and `swift build -c release`. Completely safe to run mid-recording (never touches `/Applications/Tape.app` or `~/.tape/bin/tapecap`).
- **Automated invariants** (`tests/test_invariants.py` and `TapeMacTests`) enforce:
  - Engine modules never import `tape.backends`.
  - `pyproject.toml`, `note.TAPE_VERSION`, and `Info.plist` share one version.
  - External JSON outputs use `snake_case` with tested exact key sets.
  - Secrets are redacted in human output, never echoed on write, and redacted in `tapebar` logs.

## Rules

- **Docs move with behavior, in the same commit.** Four owners:
  - `README.md` — what a user sees: install, the daily flow, config.
  - `ARCHITECTURE.md` — why it's built this way. Dated entries in the
    Decisions log for anything a future reader would ask "why?" about;
    keep the roadmap and the note-format example matching actual output.
  - `shells/mac/README.md` — the Swift side's contracts (`tapecap` CLI,
    `capture.json` keys, detection behavior, `tapebar` menu).
  - `docs/contracts.md` — cross-process spool, JSON, and CLI protocols.
  A change that alters behavior, metadata keys, menu items, defaults, or
  vocabulary is not done until these agree with the code. `git grep` the old
  term before declaring victory — renames rot fastest.
- **Vocabulary is a feature.** One verb: *record*. `source` = what started a
  recording (an app id category, or `manual`); `channels` = what the audio
  turned out to be. Don't introduce synonyms ("tape", "capture", "session")
  into user-facing strings or metadata.
- **The engine owns user data and config.** Shells render and invoke
  (`tape config --json`, `tape config set --stdin`, `remove-profile`, `init`);
  they never parse or write `~/.tape/config.toml` themselves, never split
  active-profile state into `UserDefaults`, and never touch `## Notes` in a
  note. Config writes are locked, atomic, and batched — send several keys in
  one `set`, never a burst of processes.
- **Secrets never leave the config file except to the backend.** Fields the
  backend manifest types as `secret` are redacted in human output, rendered
  with `NSSecureTextField`, passed via `config set --stdin` (not argv), and
  never echoed on write or logged to `~/Library/Logs/tapebar.log`. `--json`
  is the one raw channel, consumed over a pipe. Enforced by
  `tests/test_invariants.py` and `TapeBarTests`.
- **Real-meeting failures get a log tripwire, not just a fix** — `tapebar.log`
  must name what went wrong next time.
- **Commits:** plain messages, no AI attribution lines.
- **Never install or kill the app while a recording is running.** `make app`
  and `make kill` refuse if `tapecap` is alive — respect that; don't work
  around it. Killing tapebar orphans the recorder (it keeps recording, with
  no one to stop it), and overwriting the running `tapecap` binary in place
  makes macOS SIGKILL every new launch until the file is replaced via a new
  inode (2026-08-28, during a live meeting). Check `pgrep -x tapecap`
  before any reinstall, and prefer installing between meetings.
- **Nothing touches the live audio path.** The recorder captures the raw mic
  and the raw system tap, full stop. Every audio improvement (echo
  cancellation, crosstalk removal) runs at finalize on the recorded files,
  where it can't be heard by anyone in the meeting — hardware voice
  processing ducked the meeting and degraded the mic for other
  participants (2026-08-25/28). A new audio idea goes in `tape/engine/`, is
  proven on synthetic audio in tests, and is only *used* when it measurably
  helps (see `aec.json` → `applied`).
