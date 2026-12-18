# tape mac shell

Swift, owns everything platform-coupled. Targets macOS 15+ (Sequoia, Apple Silicon).
Package layout (`Package.swift`):

- `TapeCapCore` + `tapecap` — Core Audio process tap + `AVAudioEngine` mic recorder.
- `TapeBarCore` + `tapebar` — menu-bar app, `Codable` `EngineClient`, detection, native Settings.
- `TapeMacTests` — unit tests for both core libraries (`swift test`, no hardware/UI required).

Two deliverables, in order:

## 1. `tapecap` — headless capture helper (v0.5)

A small CLI the menu-bar app (and `tape record`) spawns. Build it with
`swift build -c release`, then run:

```
tapecap --out <meeting-dir> [--mic-only | --sys-only] [--aec]
```

Responsibilities:

- **System audio**: a global Core Audio process tap (`CATapDescription` /
  `AudioHardwareCreateProcessTap`) excluding tapecap itself. It lands in the
  "System Audio Recording Only" permission list, not screen recording.
- **Mic**: `AVAudioEngine` input node. One stream per recording, arm/disarm —
  abra rule #1: per-capture start/stop deadlocks in the HAL. On
  `AVAudioEngineConfigurationChange` (AirPods connect, another process
  releasing voice processing…) the engine is rebuilt on the new format and
  re-anchored to the meeting clock — a fixed-format tap otherwise goes
  silent (it did, 3 s into a live meeting, 2026-08-28). Each engine +
  pipeline + frame counter is one immutable *generation* captured by its
  render callback, retired by stopping the engine (which waits for the render
  thread) before its pipeline is flushed — no shared mutable state between
  the render thread and the rebuild. If a rebuild fails, its partial
  generation is retired and the mic queue retries after 0.5 s with exponential
  backoff capped at 8 s until recovery or stop; stderr logs every failure and
  the eventual sample-rate recovery. Voice-processing AEC is
  opt-in (`--aec`, passed by `tape record` only for `aec = true`) — tapecap
  itself is fail-safe — because
  it alters the shared mic signal other apps receive (other participants heard
  degraded audio on speakers, 2026-08-28). Speaker bleed is removed in software
  by the engine instead.
- **Output**: 16 kHz mono VAD-cut wav segments (~700 ms silence cut, max
  length cap 30 s) into `~/.tape/spool/<meeting-id>/<me|them>/<offset_ms>.wav`,
  each written atomically; a `speaking` file in the channel dir while a
  segment with speech is still open (the engine's quiet stop waits on it);
  plus `capture.json` (start/end times, captured channels, mic device —
  looked up at start — whether AEC ran, and sample rate).

No transcription here, ever — when capture stops, the caller runs
`tape finalize <meeting-id>` and the batch engine does the rest.

## 2. `tapebar` — menu-bar app (v1, built)

Built on abra's AbraShell bones (accessory app, embedded Info.plist,
~/Library/Logs/tapebar.log, SMAppService login item), minus engine
supervision — the engine is batch, so tapebar just supervises one
`tape record` per meeting (SIGINT to stop; a stopped one finishes
transcribing in the background while the next records. tapebar reads stdout
as it arrives: `stopped: quiet` means the engine ended a quiet manual recording
itself and is transcribing, so the menu stops showing a recording. Record
transcribes and prints
the note path, tapebar runs `tape cleanup` after; no notifications — the
menu bar icon is the status surface, Open Last Note the retrieval path).

- Menu bar icon (`MenuBarIcon.swift`): the cassette drawn in code as an
  18-pt template glyph — ready = outline, recording = red dot composited
  (non-template so it stays red) plus an elapsed clock (`0:42`, `1:42:09`,
  monospaced digits) as the status item's title, transcribing = dimmed
  (only when nothing is recording); engine-missing falls back to an SF
  Symbol warning.
- Granola-simple menu: status line (`● Recording 12:04 (manual) — <profile>`,
  ticking while open), then the record slot, which only ever starts a
  recording: Record Now when idle, Start New Recording while recording
  (stop + start with the same source, so a split call keeps its hang-up
  auto-stop). Stop Recording is a separate item, shown only while
  recording. This is the manual control for meetings detection can't see.
  The engine infers call-vs-room from whether the system channel heard
  speech, and stops a manual recording after 10 quiet minutes. Open Last
  Note / Notes Folder, Profile submenu (reads and writes `default_profile`
  in `config.toml`, staying in sync with the CLI, and passed as `--profile`),
  Settings… — a native window with General (notes folder picker, audio
  retention, offline echo cancellation, experimental hardware AEC switch)
  and Profiles: a **Current profile** popup (same `default_profile` setting
  as the menu's Profile submenu) plus a list with +/− and a details pane
  whose fields are **rendered from the backend's manifest** (`tape config
  --json` decoded into `Codable` structs in `EngineClient.swift`:
  text/secret/bool with defaults; `secret` fields use `NSSecureTextField`) —
  nothing provider-specific is hardcoded, so a new backend plugin brings its
  own settings. Writes go through one serialized queue to `tape config set
  --stdin` (batched: a new profile is a single atomic write, and secret
  values never appear in argv or `tapebar.log`) and `tape config
  remove-profile`; "Edit config file…" runs `tape config init` first — the
  engine stays the config owner, the shell never writes toml; file edits are
  picked up on next menu open via mtime. Then Auto-record Meetings, Launch
  at Login.
- Detection (`Detection.swift`): every 2 s, list Core Audio process objects
  and check `kAudioProcessPropertyIsRunningInput` against a meeting-app
  allowlist matched by bundle-id *prefix* — the mic is usually held by a
  helper (com.google.Chrome.helper, com.apple.WebKit.GPU, Electron
  `<id>.helper`). Hot for 10 s ⇒ recording starts (red dot on the cassette);
  the *app* (any of its helpers) cold for ~10 s ⇒ auto-stop — tracked even
  if auto-record is switched off mid-meeting. Unmatched mic-hot bundles are
  logged once (the tripwire for missing apps). Mic-input-based, so music
  playback never triggers.
- Engine resolution: `$TAPE_ENGINE_DIR` → `~/.tape/engine` → this checkout;
  invoked as `uv run --extra local tape …`.
- v1.x: EventKit calendar lookup for note titles/tags.

Install: `make app` at the repo root (bundles Tape.app with
`Contents/Helpers/tapecap`, installs `~/.tape/bin/tapecap`, signs). Release:
`make release` (triggers `.github/workflows/release.yml` to sign, notarize,
publish GitHub release, and bump `ramsrib/homebrew-tap`; its secrets live in
the repo's `release` environment, which only main may use, and a published
release can't be changed). Tests: `swift test`
(or `make check` from repo root).
Dev loop: `make bar` (debug build) or `swift build -c release &&
.build/release/tapebar` from a terminal
(TCC prompts attribute to the terminal). Permissions, all one-time prompts:
microphone, System Audio Recording Only, and Documents-folder access (the
first note write into `~/Documents/tape`); calendar later, optional.
