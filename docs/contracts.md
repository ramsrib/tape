# Cross-process contracts

`tape` has three cooperating processes: `tapebar` (Swift menu-bar shell), `tape`
(Python CLI/engine), and `tapecap` (Swift audio recorder). Every file, JSON
payload, and stdout line that crosses a process boundary is listed here and
enforced by `tests/test_invariants.py` and `shells/mac/Tests/TapeMacTests/`.

All JSON keys are `snake_case`.

## 1. Spool layout (`~/.tape/spool/<meeting-id>/`)

`<meeting-id>` is `YYYYMMDD-HHMMSS` (local clock).

| Artifact | Producer | Consumer | Format / Keys |
|---|---|---|---|
| `meeting.json` | `tape record` | `finalize`, `compare`, `doctor` | `id`, `title`, `source`, `profile`, `started` (ISO-8601 local offset) |
| `capture.json` | `tapecap` (on exit) | `finalize`, `doctor` | `started`, `ended` (ISO-8601 UTC), `mic_device` (string or `null`), `aec` (bool), `channels` (subset of `["me", "them"]`), `sample_rate` (`16000`) |
| `<channel>/<offset_ms>.wav` | `tapecap` | `finalize`, `aec`, `spool.is_quiet`, `doctor` | 16 kHz mono PCM16 WAV; 8-digit zero-padded ms filename (`00000800.wav`), written atomically |
| `<channel>/speaking` | `tapecap` | `tape record` (`spool.speaking`) | Present while a segment with speech is buffered; removed after the WAV lands |
| `me.clean/<offset_ms>.wav` + `aec.json` | `tape.engine.aec` | `spool.segments`, `finalize`, `doctor` | `aec.json`: `library`, `applied`, `lag_ms`, `segments`, `echo_frames`, `cancelled_db` |
| `*.<slug>.json` | `tape.engine.cache` | `transcribe`, `doctor` | Content-addressed result cache (`v: 3`, `fingerprint` SHA-1, `segments` or `utterances`) |
| `note` | `finalize` | `finalize` (in-place reruns), `doctor` | Plain text path to the markdown note |
| `done` | `finalize` | `cleanup`, `doctor` | Empty marker file; `cleanup` expires only spools with `done` older than `retention_days` |
| `finalize.json` | `finalize` | `doctor` | `v`, `finalized_at`, `profile`, `backend`, `model`, `source_audio`, `aec`, `channels`, `transcription`, `crosstalk_dropped`, `utterances`, `note` (+ `error` on failure) |

## 2. `tapebar` ↔ `tape` CLI protocol

### Reading config: `tape config --json`
Raw machine channel consumed over a pipe by `EngineClient.swift` (`EngineConfig` `Codable` struct):

```json
{
  "notes_dir": "/Users/…/Documents/tape",
  "retention_days": 7,
  "aec": false,
  "offline_aec": true,
  "default_profile": "local",
  "profiles": {
    "local": {"backend": "local", "model": "…", "options": {}}
  },
  "backends": {
    "deepgram": {"label": "Deepgram (cloud)", "fields": [
      {"key": "model", "label": "Model", "type": "text", "default": "nova-3"},
      {"key": "api_key", "label": "API key", "type": "secret", "env_key": "DEEPGRAM_API_KEY"}
    ]}
  }
}
```

### Writing config: `tape config set --stdin`
`tapebar` writes a JSON array of `[key, value]` string pairs to stdin (`[["default_profile", "interviews"]]`), keeping secret values off argv (`ps`) and out of `~/Library/Logs/tapebar.log`. On success `tape config set` prints only the updated keys to stderr, never values.

### Recording stdout stream: `tape record`
- `stopped: quiet` — emitted on stdout before transcription begins when a manual recording stops due to silence, so `tapebar` stops showing an active recording immediately.
- `<note-path>` — final stdout line on success (also echoed to stderr for `tapebar.log`).
- Stopping: `tapebar` sends `SIGINT` (`Process.interrupt()`). `tape record` forwards `SIGINT` to `tapecap`, waits for exit, and still runs `finalize`.

### Diagnostics: `tape doctor [meeting-id] --json`
- Exit code `0` when `healthy: true`, `1` otherwise.
- Never includes secret option values; reports secret fields only as `"present"` or `"missing"` (checking profile options and manifest `env_key`).
- For existing spools, the `note` sub-object always has keys `path`, `written`, `exists`, `moved` (a nonexistent `meeting-id` returns only `meeting_id`, `spool`, `problems`, `healthy`).
