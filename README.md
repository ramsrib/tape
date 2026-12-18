<p align="center">
  <img src="shells/mac/icon/tape-256.png" width="128" alt="tape icon">
</p>

# tape

**Get the meeting on tape.** Local-first, bot-free meeting recorder for macOS:
native system + mic audio recording, on-device transcription on Apple Silicon,
and one plain Markdown file (with YAML frontmatter) per meeting — ready for
Obsidian, `rg`, or an LLM.

Think Granola, except transcription runs on-device by default (audio leaves your
Mac only for profiles you explicitly point at a cloud backend) and every note is
a plain file you own.

- **Bot-free native recording** — taps your microphone (`me`) and system audio
  (`them`) via macOS Core Audio process taps. No bot joins the call, no screen
  recording permission required, and the two-channel split gives speaker
  attribution for free.
- **On-device by default, pluggable backends** — ships with local
  `parakeet-mlx` on Apple Silicon (same engine family as
  [abra](https://github.com/ramsrib/abra)) and a stdlib-only Deepgram
  prerecorded backend (with channel stitching and far-side diarization). Switch
  profiles anytime from the menu bar or CLI.
- **Offline echo cancellation** — on speakers, far-side bleed into your mic is
  cancelled *after* the call from the recorded audio via `libspeexdsp`, backed
  by text-level crosstalk deduplication. With hardware AEC off (the default),
  nothing touches the live call audio.
- **Calm menu-bar app** — meetings record themselves when an allowlisted meeting
  app (Zoom, Teams, Slack, Discord, Webex, FaceTime, Chrome, Safari, Arc,
  Brave, Firefox, Edge, or Vivaldi) holds the mic, and stop automatically when
  you hang up. No notifications: the cassette icon
  is the status (outline = ready, red dot + running clock = recording, dimmed =
  transcribing). Music playback never triggers it.
- **Plain Markdown notes you own** — written once to
  `~/Documents/tape/YYYY-MM-DD-<slug>.md` with YAML frontmatter and a
  timestamped transcript. Re-finalizing with another profile updates the same
  note in place atomically without touching your `## Notes` or trailing
  sections.

<p align="center">
  <img src="assets/settings.png" width="620" alt="tape native Settings window showing General options and manifest-driven transcription profiles">
</p>

## Install

```bash
brew install --cask ramsrib/tap/tape
open /Applications/Tape.app
```

The cask installs the signed & notarized `Tape.app`, bundles and links the
`tapecap` recorder helper, pulls in `uv`, `ffmpeg`, and `speexdsp`, and sets up
the Python engine in `~/.tape/engine` pinned to the release tag.

First run prompts for three one-time macOS permissions:
1. **Microphone** (when recording starts)
2. **System Audio Recording Only** (when recording starts — not Screen Recording)
3. **Documents folder** (when the first note is written)

Updates: `brew upgrade --cask tape` — app and engine stay pinned together per
release.

Requires an **Apple Silicon Mac on macOS 15+ (Sequoia)**.

### Manual ZIP install or from source (development)

If you download `Tape-<version>-darwin-arm64.zip` directly from Releases, drag
`Tape.app` to `/Applications` and install the matching tagged engine:

```bash
brew install uv ffmpeg speexdsp
git clone --depth 1 --branch v0.1.0 https://github.com/ramsrib/tape ~/.tape/engine
cd ~/.tape/engine && uv sync --locked --python 3.12 --extra local
```

To build from source (requires macOS 15+ and Xcode Command Line Tools):

```bash
git clone https://github.com/ramsrib/tape && cd tape
brew install uv ffmpeg speexdsp
make setup   # engine deps (uv sync --extra local)
make check   # ruff + pytest + swift test + release build (safe mid-recording)
make app     # build, sign, install /Applications/Tape.app + ~/.tape/bin/tapecap
```

## Daily workflow (menu bar)

Enable **Launch at Login** from the cassette menu.

- **Auto-record:** when an allowlisted meeting app holds a live mic stream for
  10 s, a red dot and elapsed clock appear on the cassette icon; when the app's
  mic goes cold for ~10 s, recording stops and transcribes in the background.
  **Open Last Note** jumps straight to the file.
- **Manual recording (**Record Now**):** for conference rooms or undetected
  calls. It records both channels and infers the layout afterwards: if system
  audio heard speech you get `me:`/`them:`; if speakers stayed silent it labels
  the room `room:`. Manual recordings stop themselves automatically after 10
  quiet minutes (under 10 s of speech and 2 minutes of silence).
- **Back-to-back meetings:** while recording, the top slot becomes **Start New
  Recording** (saves the current note in the background and starts the next
  immediately, preserving auto-stop tracking for split calls). **Stop
  Recording** is a separate item below it so a reflex click never leaves a
  meeting unrecorded.
- **Settings…:** native window for notes folder, audio retention, offline echo
  cancellation, experimental hardware AEC, **Current profile** (backed by
  `default_profile` in `config.toml`, shared with the CLI), and a **Profiles**
  editor rendered dynamically from each backend's manifest.

## CLI

Every engine command works standalone from the terminal (from a repo checkout,
or with `uv run --project ~/.tape/engine --extra local tape …` after a Homebrew
install):

```bash
uv run tape record --title "Weekly sync" --source zoom   # Ctrl+C to stop
                                      # (manual recordings also stop after 10 quiet min;
                                      #  --stop-after-quiet MIN, 0 = never)

uv run tape finalize <meeting-id>     # transcribe a spool later, retry a failure, or
                                      # retranscribe with --profile X (updates note in place;
                                      # cached per model so reruns are free)
uv run tape compare <meeting-id> local interviews   # side-by-side backend comparison
uv run tape transcribe --title "…" --me me.wav --them them.wav   # ad-hoc wavs
uv run tape config                    # effective config + profiles (secrets redacted)
uv run tape config set retention_days 14 profiles.x.backend deepgram profiles.x.model nova-3
uv run tape config remove-profile x   # delete a profile table
uv run tape config init               # create ~/.tape/config.toml from the template
uv run tape doctor [meeting-id]       # system health, or one recording's full diagnosis
uv run tape cleanup                   # drop finalized audio spools past retention
```

## Configuration & profiles

Settings live in `~/.tape/config.toml` (`0600`, all optional). Transcription is
selected through **profiles** — a named bundle of backend, model, and
provider-specific options:

```toml
notes_dir = "~/Documents/tape"
retention_days = 7        # audio spools kept for debugging and retranscription
offline_aec = true        # cancel far-side echo from recorded mic at finalize
aec = false               # live hardware AEC: experimental, off by default
default_profile = "local"

[profiles.interviews]     # optional cloud profile for meetings that need diarization
backend = "deepgram"
model = "nova-3"
diarize = true            # far-side speakers become them/Speaker 1, 2, …
api_key = "…"             # or DEEPGRAM_API_KEY in the env (CLI only)
```

Or configure everything from **menu bar ▸ Settings… ▸ Profiles ▸ +** and switch
**Current profile** from Settings or the **Profile** submenu (both update
`default_profile` in `config.toml`). Within the retention window, you can always
retranscribe a recording with another profile:

```bash
tape finalize <meeting-id> --profile interviews
```

## How it works

```
┌─ menu-bar shell (Swift) ────────────┐
│ mic (AVAudioEngine, raw) ─┐         │        ~/.tape/spool/<meeting-id>/
│                           ├→ wav segs┼──────▶   me/<offset_ms>.wav   them/<offset_ms>.wav
│ system audio (CATap) ─────┘         │          meeting.json  capture.json
│ meeting detect · start/stop UI      │          me.clean/ + aec.json      (after finalize)
└──────────────┬──────────────────────┘          caches, finalize.json, note, done
               │ meeting ended: `tape finalize <id>`
               ▼
┌─ batch engine (Python) ──────────────────────────────────────────────┐
│ offline AEC (libspeexdsp) → STT backend (local | deepgram), cached  │
│ → timestamp merge + crosstalk dedup → ~/Documents/tape/YYYY-MM-DD-… │
└──────────────────────────────────────────────────────────────────────┘
```

See [ARCHITECTURE.md](ARCHITECTURE.md), [docs/contracts.md](docs/contracts.md),
and [shells/mac/README.md](shells/mac/README.md) for design decisions and
cross-process contracts.

## Your data & privacy

- **Local by default:** audio never leaves your Mac when using the default
  `local` profile. Cloud backends upload audio only for profiles you explicitly
  configure and select.
- **Short-lived finalized spools:** raw WAV segments live in `~/.tape/spool/`.
  `tape cleanup` (triggered opportunistically by the menu-bar app after each
  meeting) deletes **finalized** (`done`) spools older than `retention_days`
  (default 7); failed or unfinalized recordings are kept until you retry or
  delete them.
- **Plain files:** notes are standard Markdown in `~/Documents/tape/`. Delete
  `~/.tape/spool` or `~/.tape/config.toml` anytime (note: `~/.tape/engine` holds
  the Homebrew-managed engine; Hugging Face model weights live in
  `~/.cache/huggingface`).

## Security

Report a security problem privately, not in a public issue: see
[SECURITY.md](SECURITY.md).

## License

MIT — see [LICENSE](LICENSE).
