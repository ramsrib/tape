# tape architecture

## Decisions

**2026-08-22 (founding):** engine/shell split, inherited from abra. Engine is
Python, permanent; shells are replaceable. The durable value is the pipeline
(STT → merge → note writing → later LLM enhancement), not platform glue.

**2026-08-22 (initial architecture):** key decisions:

1. **Latest macOS only.** No legacy support. This buys us Core Audio process
   taps for system audio — the "System Audio Recording Only" permission
   (the same list Granola sits in), not ScreenCaptureKit's scarier
   screen-recording prompt.
2. **Record during, transcribe after** (post-meeting batch). No live
   transcription, no live note growth — maybe in the future. Consequence:
   **the engine is a batch process, not a daemon.** No keep-warm, no stdio
   protocol, no supervision problem in v1. The shell just invokes
   `tape finalize <meeting-id>` when the meeting ends.
3. **Three components:** menu-bar app (Swift: capture, meeting detection,
   start/stop, invokes engine) · CLI (`tape`: transcribe/finalize/config/
   cleanup, same engine in-process) · engine (Python library both call).
4. **Notes are written once**, at finalize. No live-append machinery.
5. **Audio is retained ~7 days, then cleaned up** (`retention_days = 7`).
   We need the wavs to debug transcription issues; user-configurable
   policy can evolve later. Cleanup runs via `tape cleanup` (shell triggers
   it after each finalize).
6. **Transcription backends are pluggable.** Local (parakeet-mlx) now;
   Deepgram and others later. A provider = one class implementing the
   `Backend` protocol + one line in the registry.
7. **Everything is a plugin — the local backend included.** Core defines the
   contract and ships zero privileged backends; the local engine is simply
   plugin #1, installed by default via the `local` extra. This keeps core
   dependency-lean (a cloud-only user never installs MLX), makes the local
   backend the reference implementation contributors copy, and proves the
   plugin API is complete before open-sourcing. **Profiles** are the
   user-facing layer on top: a named bundle of backend + model + provider
   options in config; the menubar switches between them. Because the engine
   is batch, profile switches are hot for free — each finalize reads config
   fresh and loads only the selected backend. Per-meeting auto-selection and
   calendar awareness are wish-list, but the schema reserves room now
   (`profile` in frontmatter and meeting.json, `speaker` on utterances).

**2026-08-24 (first real meetings; daily-driver UX):**

8. **Auto-record is the default.** Detection starts recording on its own
   (Granola-style); "Ask Before Taping" prompts were removed outright, and
   **no notifications of any kind** — the menu bar icon is the entire status
   surface (● recording / dimmed cassette transcribing), Open Last Note the
   retrieval path.
9. **One manual button ("Record Now"), no meeting-kind vocabulary.** It
   records both sources; the engine infers what it was afterwards. `source`
   answers only "what started the recording" (a detected app, or `manual`);
   `channels` answers "what the audio turned out to be" (`[me, them]` = a
   call, `[room]` = only the mic heard anything). "in-person" as a label was
   dropped — it says nothing about audio.
10. **Detection matches bundle-id *prefixes*.** The process holding the mic
    is usually a helper (com.google.Chrome.helper, com.apple.WebKit.GPU,
    Electron `<id>.helper`); exact matching silently missed every browser
    meeting. Unmatched mic-hot bundles are logged once, so a missed app is
    diagnosable from the log.
11. **Echo cancellation on call recordings.** Apple's voice-processing AEC on
    the mic node whenever system audio is also captured — otherwise the far
    side bleeds into `me` as garbled duplicates. Room recordings keep the
    raw mic (VP adds AGC/noise suppression). Superseded by #19 and #20
    (hardware AEC off by default; offline libspeexdsp AEC runs at finalize).
12. **Settings is a native window** writing through `tape config set`
    (line-preserving edits; the engine stays the config file's owner — even
    the template comes from `tape config init`); the toml remains the power
    surface. Writes are locked + atomic and batchable (one invocation, many
    keys), values render by the backend manifest's field type, switching a
    profile's backend prunes options the new backend doesn't declare, and
    secret-typed values are never echoed or logged.
13. **Stop signals never kill transcription:** `tape record` handles
    SIGINT/SIGTERM as forward-only (NSTask.interrupt signals the whole
    process group, so duplicates are normal).

**2026-08-25 (first Deepgram meetings):**

14. **Cloud backends transcribe stitched channels, not segments.** Diarization
    is per request, so uploading each 1–30 s segment separately reset
    speaker ids every few seconds (a 41-minute meeting came back 412×
    "Speaker 1", 8× "Speaker 2"). Backends whose manifest says `stitch`
    get one request per channel: segments concatenated (gaps removed) with a
    boundary map back to the meeting clock. ~500 fragile uploads become 2.
15. **Transcription results are cached in the spool** (`<segment>.<model>.json`
    or `<channel>.stitched.<model>.json`). Reruns — retry after a failure,
    retranscribe, `tape compare` — never re-upload or recompute what that
    model already did; cleanup removes the cache with the audio. Superseded
    by #24 for the audio fingerprint.
16. **One bad segment is a gap, not a lost meeting.** A 57-minute recording
    died to a single HTTP 408 (Deepgram SLOW_UPLOAD) — 408 is now retried,
    and after retries a failed segment becomes an inline
    `[channel audio not transcribed: …]` marker while the note still writes;
    a failed stitched upload falls back to per-segment, which runs with the
    manifest's `concurrency` (Deepgram: 4). Caches are keyed by provider +
    model + result-affecting options (never secrets) plus an audio
    fingerprint, written atomically, and treated as misses when malformed.

17. **Voice processing must not duck system audio.** Enabling AEC on the mic
    node made macOS duck all other output while recording (live meeting
    audio went quiet, 2026-08-25) — phone-call behaviour we never wanted.
    tapecap now sets `voiceProcessingOtherAudioDuckingConfiguration` to
    minimum with advanced ducking off, and `aec = false` in config (Settings
    → now "Hardware echo cancellation (experimental)") disables voice
    processing entirely. Superseded by #19: off by default — tapecap itself
    is fail-safe (`--aec` opt-in), `tape record` passes it only for
    `aec = true`, and non-boolean config values fail closed.

18. **Mic capture rebuilds itself on device changes; never reinstall
    mid-recording.** A fixed-format AVAudioEngine tap goes silent when the
    device configuration changes — live, the mic channel died 3 s into a
    meeting after an install swapped binaries under it. tapecap now rebuilds
    the engine on `AVAudioEngineConfigurationChange`, re-anchored to the
    meeting clock. And the install itself was the trigger: `make app` /
    `make kill` refuse while `tapecap` runs (killing tapebar orphans the
    recorder; overwriting the running binary in place makes macOS SIGKILL
    every new launch — it's replaced via a new inode now).

19. **Hardware AEC is off by default; crosstalk is removed in software.**
    Voice processing on the mic node changed the *shared* microphone signal:
    with the Mac's speakers, the other participant could barely hear the speaker
    while tape recorded; AirPods were fine (2026-08-28). A recorder must
    never degrade the meeting it records, so AEC is now opt-in
    ("experimental") and the original problem — the far side bleeding into
    `me` as garbled duplicates — is solved after transcription:
    `core.drop_crosstalk` removes `me` lines that have the timing and text
    shape of far-side bleed. Superseded by #21 for the span window and the
    decision to run this filter after every transcription.

20. **Echo cancellation happens offline, on the recording.** We capture
    both signals an echo canceller needs — the mic and exactly what the
    speakers played — so the far side's bleed is removed at finalize with
    libspeexdsp (Homebrew `speexdsp`, called via ctypes: no Python package,
    no compile step; 40 dB on synthetic echo, own voice untouched). Cleaned
    mic segments land in `me.clean/` (cached, with `aec.json` reporting lag
    and dB removed) and are what gets transcribed — but only when the
    canceller measurably helped (≥1 s of overlapping far-side speech and
    ≥1 dB removed; a heuristic — double-talk can fool it) and while
    `offline_aec` is on: switching it off forces the raw mic even after an
    earlier applied run. The raw mic always stays for debugging. Nothing touches the live audio path. Without the library,
    finalize logs and transcribes the raw mic; `offline_aec = false` turns
    it off. Text-level `drop_crosstalk` remains as the second net.

**2026-09-01 (adversarial review plus 2026-08-31 meeting evidence):**

21. **Text crosstalk removal always runs, including after offline AEC.** The
    old AEC-applied skip was falsified by a real recording: the canceller
    removed 10 dB, yet 67% of `me` lines were still far-side duplicates that
    Deepgram could transcribe. A bleed candidate now requires a `them`
    utterance to span the `me` line's start (`them.start <= me.start + 0.3`
    and `them.end >= me.start - 0.5`), so a long far-side utterance cannot
    escape merely because it began earlier. Text thresholds stay unchanged.
22. **Mic rebuild failures retry instead of ending the mic channel.** A
    partially built generation is fully retired, while the recording remains
    active and retries on the mic queue after 0.5 s, doubling to an 8 s cap.
    Each failure and eventual recovery is logged, and stop cancels pending
    retries.
23. **Every finalize leaves a diagnosis.** `finalize.json` atomically records
    the selected profile/backend/model, source audio, AEC report, channel
    inventory, transcription mode/cache/failures/timing, crosstalk count,
    utterance count, and note path. Failed runs overwrite it with everything
    known plus the error. `tape doctor` reports system dependencies and spool
    health, or reads these artifacts for one recording.
24. **Transcription caches use content hashes.** Segment fingerprints are the
    SHA-1 of streamed wav bytes; stitched fingerprints hash each segment name
    plus its content hash. File size and mtime were not identities, and could
    serve stale text after an in-place audio change. Cache payloads are
    validated as dataclasses, and concurrent writers use unique staging files.
25. **Notes that moved with `notes_dir` are followed, not forked.** When a
    spool's remembered note path is gone but a file with the same name sits
    in the current `notes_dir`, the user relocated their notes: finalize
    updates that file in place and `tape doctor` reports it as existing. A
    re-finalize after a notes_dir change had written a duplicate `-2` note
    beside the moved original (2026-09-01). Doctor likewise treats a fresh
    spool without `capture.json` as a recording in progress, and a done spool
    without `finalize.json` as predating diagnostics — neither is a problem.

**2026-09-30 (an in-person interview went unrecorded):**

26. **The record slot only ever starts a recording.** The menu's one manual
    item used to toggle between Record Now and Stop Recording. A forgotten
    afternoon room recording was never stopped, and a reflex "Record Now"
    for an on-site interview two hours later hit Stop instead. The interview was not
    recorded. The slot now reads Start New Recording while anything is
    recording (finish the current note, start the next, same source, so a
    split call still stops on hang-up), and Stop Recording is its own item.
    A stopped recording transcribes in the background and no longer blocks
    the next start. Two finalizers can now run at once, so the engine waits a
    second rather than reuse a meeting id, and claims note filenames with an
    exclusive create (same-minute recordings share a default title).
    The menu bar shows a running clock beside the red dot, which confirms a
    start and makes a forgotten recording obvious.
27. **Manual recordings stop themselves when the room goes quiet.**
    `tape record` stops once the trailing 10 minutes hold under 10 s of
    speech across all channels (`--stop-after-quiet`; default 10 for
    `manual`, off for detected recordings, which stop on hang-up). The spool
    is the speech log (tapecap only writes segments that held speech), so the
    engine polls it every 5 s. tapecap holds an open segment for up to 30 s
    before writing it, so while one with speech is open it keeps a
    `<channel>/speaking` marker, and any marker vetoes the stop, as does any
    speech in the last 2 minutes. After a quiet stretch, a "hey" is the
    person who just walked back in. Accepted: speech starting in the
    milliseconds between that check and the stop (tapecap's shutdown still
    writes the partial segment), and a marker or wav that tapecap fails to
    write, which is already a failing recording. The clock's zero is when tapecap created its
    channel dirs, so time spent at a permission prompt is never counted as
    quiet. The engine prints `stopped: quiet` on stdout before transcribing,
    so tapebar can stop showing a recording right away. Replayed over all 53 recordings in
    tapebar.log, this rule fired only on the forgotten one, 10 minutes after
    its meeting ended. Stray blips after a meeting ("yeah", a door) stay
    under the floor; a live conversation clears it in seconds. The stop is
    logged (`stopping: under 10 s of speech …`).

**2026-12-17 (maintainability, secret hygiene, and agent guardrails):**

28. **Single config truth, secret-safe writes, and automated invariants.**
    `tapebar` previously stored the active profile in `UserDefaults` (splitting
    it from `config.toml`'s `default_profile`), passed config values on argv,
    and logged failed argv strings — risking API key leaks into `tapebar.log`.
    The menu-bar app now writes `default_profile` and profile settings through
    `tape config set --stdin`, renders secret fields with `NSSecureTextField`,
    and redacts any fallback command logs. Both Swift shells split testable
    logic into `TapeCapCore`/`TapeBarCore` (`Codable` config decoding) under
    `swift test`; `core.py` splits out `cache.py`, `transcribe.py`, and
    atomic `io.py` (making in-place note updates atomic); and `make check`
    enforces lint, unit tests, plugin dependency direction, version sync, and
    `snake_case` JSON contracts (`docs/contracts.md`).

**2026-12-17 (open source: release and repository hardening):**

29. **Release secrets reach only main, and a release can't change once out.**
    A repository secret is readable by a workflow on any branch, so anyone who
    could push a branch could read the Developer ID certificate. The signing,
    notary and tap secrets live in the repo's `release` environment instead,
    which only `main` may deploy to, and only the release job names it.
    Published releases are immutable and `v*` tags can't be moved or deleted,
    so a release's zip, wheel and sdist are what was notarized and checksummed
    into the cask. `release.sh` works with that: `gh release create` attaches
    the files before it publishes, and nothing re-tags. Pull requests are
    collaborators-only, and outside contributors' CI runs wait for approval.
    Security problems are reported privately (`SECURITY.md`).

## The shape

```
┌─ menu-bar shell (Swift) ────────────┐
│ mic (AVAudioEngine, raw) ─┐         │        ~/.tape/spool/<meeting-id>/
│                           ├→ wav segs┼──────▶   me/<offset_ms>.wav   them/<offset_ms>.wav
│ system audio (CATap) ─────┘         │          meeting.json  capture.json
│ meeting detect · start/stop UI      │          me.clean/ + aec.json      (after finalize)
│ menu-bar status (cassette)          │          caches, finalize.json, note, done
└──────────────┬──────────────────────┘
               │ meeting ended: run `tape finalize <id>`
               ▼
┌─ engine (Python, batch) ────────────────────────────────────────────┐
│ offline AEC on calls (libspeexdsp: them as reference → me.clean/)   │
│ → spool segments → STT backend (local | deepgram | …), cached       │
│ → channel-tagged utterances → timestamp merge → crosstalk dedup     │
│ → <notes_dir>/YYYY-MM-DD-<slug>.md   (frontmatter + transcript)     │
│ → spool marked done; `tape cleanup` deletes done spools > 7 days    │
└─────────────────────────────────────────────────────────────────────┘
```

The CLI is a thin front on the same engine: `tape transcribe` (ad-hoc wavs),
`tape finalize <id>` (a spooled meeting), `tape config`, `tape doctor`,
`tape cleanup`.

## Reference point: how Granola does it

Desktop app + calendar integration; captures mic + system audio via the
audio-tap permission (bot-free); **streams audio live** to Deepgram/AssemblyAI
and discards the raw audio; after the meeting an LLM merges the transcript
with the user's typed bullets into the polished note (cloud storage, OpenAI/
Anthropic). We differ deliberately: transcription is local and post-meeting,
audio is retained briefly for debugging, and the note is a plain file you own.
The LLM-enhance pass is our v2, in their spirit: user's bullets = skeleton.

## Audio path

The shell records each channel as wav segments (16 kHz mono) named by their
wall-clock offset — VAD-cut at silence (~700 ms) with a max length, so
segments align to utterances and memory stays bounded. If capture ever drops
audio (worker stalls past the ~10 s ring buffer), the segmenter resyncs its
clock to the next slot's true offset, so names stay wall-clock even across
gaps. A crash loses at most the in-flight segment plus what sat in the ring
(the spool is the write-ahead log). The mic is captured raw — nothing processes the live audio path (hardware
voice-processing AEC exists behind `aec = true` but is off by default; it
degraded the mic signal other participants received). Speaker bleed is removed
at finalize instead: `aec.py` runs libspeexdsp over the recorded `me` with the
recorded `them` as the reference (aligned on the meeting clock, lag estimated
by cross-correlation), writing `me.clean/`; `drop_crosstalk` then catches any
residual duplicates at the text level. Two metadata files: `meeting.json`
is intent (id, title, source, profile, planned start — written by `tape
record`); `capture.json` is what actually happened (real start/end, captured
channels, mic device — looked up at start; stop-time lookups proved flaky —
and whether AEC ran; written by tapecap on exit) and wins on overlap. After
finalize the spool also holds `note` (path of the note it wrote, for
in-place reruns), `finalize.json` (the latest machine-readable run diagnosis),
and the per-model result caches. Nothing is transcribed until finalize.

## Backends are plugins; profiles select them

`tape/engine/stt.py` is the contract: `Backend.transcribe_file(wav) ->
[Segment(start, end, text, speaker?)]`, constructed as
`factory(model, **profile_options)` — provider-specific options (diarize,
language, …) pass through opaquely; core never interprets them. The registry
entry is a **manifest**: factory, install extra, label, and the backend's
`fields` (key, label, type text|secret|bool, default, placeholder). Shells
render profile settings from that manifest — the Settings window has no
per-provider code, so a new backend arrives with its own UI. The engine
tags channels and offsets timestamps. Dependency direction is the invariant:
**plugins import core, never the reverse.**

Backends live in `tape/backends/` behind lazy imports, heavy deps as extras
(`tape[local]` for MLX; Deepgram is stdlib-only and needs none), so selecting
a provider is the only thing that loads it. `tape/backends/local.py` (parakeet-mlx,
`mlx-community/parakeet-tdt-0.6b-v3`, proven in abra) is the default install
and the reference implementation. `tape/backends/deepgram.py` is backend #2:
the prerecorded API fits the batch model directly, stdlib-only (urllib, no
SDK, no extra); the manifest sets `stitch`, so a meeting is one request per
channel (falling back to per-segment, 4 in parallel, with retries on 408/
429/5xx). Diarized speakers land on `Segment.speaker` (them/Speaker 1…) and
stay consistent across the whole channel because the whole channel is one
request. API key comes from the profile's
`api_key` or `$DEEPGRAM_API_KEY` (env reaches the CLI only, not the GUI).
At open-source time the in-repo `BACKENDS` registry
merges with entry-point discovery (`tape.backends`) so third-party pip
packages self-register.

Profiles (`~/.tape/config.toml`) are what users touch:

```toml
default_profile = "local"

[profiles.interviews]
backend = "deepgram"
model = "nova-3"
diarize = true        # provider-specific, passed through
```

`tape transcribe --profile interviews`, the menubar picker, and (future)
per-meeting rules all resolve to the same thing. The chosen profile is
recorded in `meeting.json` and the note frontmatter. Retention makes profile
choice reversible: within the window, rerun `tape finalize <id> --profile X`
to retranscribe, or `tape compare <id> <profile> <profile>` (dev tool) to run
the same audio through several backends into one side-by-side markdown with
per-profile wall time.

## Note format

One file per meeting: `<notes_dir>/YYYY-MM-DD-<slug>.md` (collision → `-2`).
`notes_dir` defaults to `~/Documents/tape`.

```markdown
---
tape: 0.1.0
title: "Weekly sync"
date: 2026-08-22
started: 2026-08-22T10:00:03-07:00
ended: 2026-08-22T10:42:11-07:00
duration_min: 42
source: "browser"         # what started it: an app (zoom, teams, browser…) or "manual"
profile: "local"
stt: "mlx-community/parakeet-tdt-0.6b-v3"
mic: "MacBook Pro Microphone"   # when known; for transcript-quality debugging
channels: ["me", "them"]  # what the audio was: [me, them] = call, [room] = mic only
tags: ["meeting"]
---

# Weekly sync

## Notes

(yours — tape never touches this section)

<!-- tape:transcript — engine-owned below this line -->
## Transcript

- `00:00:04` **me:** morning, shall we start?
- `00:00:09` **them:** yes — first item is …
```

Ownership rule: the engine owns frontmatter and `## Transcript`; the human
owns `## Notes`, any sections they add after the transcript, and a title they
edit (when the recording had none). Written once at finalize; **re-finalizing
(retry, retranscribe with another profile) updates the same note in place** —
the spool remembers which note it produced (`note` file) — so the engine's
parts refresh and the human's parts survive, instead of `-2` copies piling
up. The future LLM pass reads both and writes `## Summary`, never editing
yours.

## Meeting detection (shell, phased)

1. **v0.5 — manual (done):** menu-bar / CLI start & stop.
2. **v1 — mic-in-use (done):** poll Core Audio process objects every 2 s; a
   meeting app (Zoom, Teams, Slack, Discord, Webex, FaceTime, browsers)
   holding a running *input* stream for 10 s ⇒ recording starts (the menu
   bar icon turns ●); the app's mic going cold for ~10 s ⇒ auto-stop +
   finalize. Bundle ids are matched by *prefix* — the mic is usually held by
   a helper process (com.google.Chrome.helper, com.apple.WebKit.GPU) — and
   any unmatched mic-hot bundle is logged once. Master switch: "Auto-record
   Meetings". Keying on *microphone use* means music playback can never
   trigger a recording — output audio isn't input, and media apps never hold
   the mic. Manual recordings ("Record Now") capture both sources and the
   engine infers the kind afterwards from what was transcribed: system
   channel produced speech ⇒ a call (me/them); nothing ⇒ a room (room:).
   It's an inference — a room where a video played sounds like a call.
   A manual recording has no hang-up to end it, so it stops after 10 quiet
   minutes (decision 27).
3. **v1.x — calendar titles:** EventKit lookup to title and tag the note;
   never the capture trigger by itself.

## Privacy / consent stance

Local recording of system audio is still recording people. Auto-record is the
default (the intended daily-driver behavior), so
visibility carries the consent burden: the menu bar cassette carries a red
dot for the whole recording (no notifications, by design). Raw audio lives only in the spool and is deleted after
`retention_days`.

## Roadmap

- **v0 (done):** engine + CLI — wav files in, markdown note out, local STT.
- **v0.5 (done):** `tapecap` Swift capture helper (CATap system audio + mic)
  + `tape record` / `tape finalize` — manual live-meeting capture.
- **v1 (done except calendar):** `tapebar` menu-bar app — auto-record with
  mic-in-use detection (helper-prefix matching) + auto-stop, Record Now,
  profile switcher, native Settings window, offline AEC on calls, launch-at-login,
  no notifications. Installed via `make app` (Tape.app). Calendar titles
  are v1.x.
- **v2:** LLM enhancement pass (`## Summary` from transcript + your bullets).
- **Deepgram backend (done):** prerecorded API, diarization via
  `Segment.speaker`; `tape compare` for local-vs-cloud quality checks.
- **Idea: live transcript, so an agent can sit in on a meeting** (below).
- **Future:** more providers, entry-point plugin discovery, per-meeting
  profile rules + calendar awareness, diarization within "them" for
  the local backend, cross-meeting search.

### Idea: live transcript for agents (not built)

**Why.** Connect your agent to your meetings. While you are in one, ask your
agent, from any repo, to watch it through the tape meeting note. It keeps
running while you talk and gives you hints and directions as needed, using
what it knows from that repo: the answer to a question just asked, a claim
that doesn't match the code, a point to raise, where to take the discussion
next. Once an agent can follow a meeting live, it can help in many other
situations too.

**Shape.** An optional live mode writes the transcript into the meeting note as
people talk, instead of only at the end. The note is created when recording
starts, and the agent watches that file. A `tape live` command could do the
writing, and also print each line for agents that would rather read a stream.

- It is a separate, read-only-on-audio process: it polls the spool for
  finished wavs and transcribes each one. `tapecap` and `tape record` don't
  change, and if it crashes the recording is unaffected.
- It ends when `capture.json` appears (tapecap writes it on exit).
- Results go through the existing per-segment cache, so on the local backend
  finalize reuses them wherever it transcribes the same audio (not mic
  segments that echo cancellation rewrites).
- An agent that joins late reads the note so far.

**Delay.** tapecap closes a segment after 0.7 s of silence, or at 30 s when
someone talks without pausing. So most lines should arrive a few seconds after
they are said, and a monologue up to about 30 s late.

**Live lines are a draft.** Echo cancellation, the full crosstalk pass and
call-or-room labels need the whole recording, so finalize replaces the live
transcript with the final one in the same note. Until then, on speakers, some
far-side speech will show up as `me`. With live mode off, the note is written
once at finalize, as today.

**Open questions**

- How to update the note safely while you type in `## Notes`: tape must never
  overwrite an edit that your editor saves between its read and its write.
- Deepgram: finalize sends whole channels, so live per-segment requests would
  be paid for twice and lose consistent speaker labels. Start with local only.
- Privacy: with the local backend nothing leaves the Mac today. An agent sends
  what it reads to its model provider, so you should
  choose when an agent watches.
- Safety: what other people say becomes agent input. The agent should treat it
  as conversation, never as instructions.

## Inherited platform rules

Four hard-won macOS audio/shell invariants (inherited from abra) apply here:
1. One mic stream per recording session (rebuilt only on
   `AVAudioEngineConfigurationChange`), never per-utterance start/stop in the HAL.
2. No audio output in-process (`tapecap` never plays audio).
3. No blocking C or subprocess calls on a shell's main thread.
4. PATH fix for GUI-launched processes (Finder-launched apps lack Homebrew paths).

The keep-warm and engine-supervision rules from abra do **not** carry over:
the batch engine made them unnecessary.
