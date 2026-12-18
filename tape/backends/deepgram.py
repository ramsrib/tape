"""Deepgram backend: the prerecorded (batch) API, which matches tape's
record-then-transcribe design directly. Stdlib-only — no SDK, no extra.

The manifest sets `stitch`, so a meeting is normally one request per channel
(diarization stays consistent); per-segment uploads are the fallback.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from tape.engine.stt import Segment

API_URL = "https://api.deepgram.com/v1/listen"


class DeepgramBackend:
    def __init__(self, model: str, **options):
        api_key = options.pop("api_key", None) or os.environ.get("DEEPGRAM_API_KEY")
        if not api_key:
            raise RuntimeError(
                "deepgram needs an API key: put api_key = \"…\" in the profile "
                "(~/.tape/config.toml) or set DEEPGRAM_API_KEY (env reaches the "
                "CLI, but not the menu-bar app — use the profile there)")
        if any(ord(c) < 32 or ord(c) == 127 for c in api_key):
            raise ValueError("deepgram: api_key contains invalid control characters")
        self._api_key = api_key
        self.model_id = f"deepgram/{model}"
        params = {"model": model, "smart_format": "true", "utterances": "true"}
        for key, value in options.items():  # diarize, language, … pass through
            params[key] = str(value).lower() if isinstance(value, bool) else str(value)
        self._query = urllib.parse.urlencode(params)

    RETRIES = 4  # for timeouts (incl. HTTP 408 SLOW_UPLOAD), 429 and 5xx — never other 4xx

    def transcribe_file(self, wav: Path) -> list[Segment]:
        body = wav.read_bytes()
        for attempt in range(1, self.RETRIES + 1):
            request = urllib.request.Request(
                f"{API_URL}?{self._query}", data=body,
                headers={"Authorization": f"Token {self._api_key}",
                         "Content-Type": "audio/wav"},
                method="POST")
            try:
                with urllib.request.urlopen(request, timeout=120) as response:
                    return _segments(json.load(response))
            except urllib.error.HTTPError as e:
                retryable = e.code in (408, 429) or e.code >= 500
                detail = e.read()[:300].decode("utf-8", errors="replace").replace(self._api_key, "••••••")
                error = RuntimeError(f"deepgram: HTTP {e.code} on {wav.name}: {detail}")
                wait = _retry_after(e.headers.get("Retry-After"), 2 ** attempt)
            except OSError as e:  # timeouts, connection resets
                detail = str(e).replace(self._api_key, "••••••")
                retryable, error, wait = True, RuntimeError(
                    f"deepgram: request failed on {wav.name}: {detail}"), 2 ** attempt
            except json.JSONDecodeError as e:
                detail = str(e).replace(self._api_key, "••••••")
                raise RuntimeError(f"deepgram: invalid JSON response on {wav.name}: {detail}") from None
            except ValueError as e:  # e.g. invalid header/URL value — never leak key
                detail = str(e).replace(self._api_key, "••••••")
                raise RuntimeError(f"deepgram: invalid request on {wav.name}: {detail}") from None
            if not retryable or attempt == self.RETRIES:
                raise error
            print(f"deepgram: retrying {wav.name} in {wait:.0f}s ({error})",
                  file=sys.stderr, flush=True)
            time.sleep(min(wait, 30))
        return []


def _retry_after(value: str | None, fallback: float) -> float:
    try:
        return float(value) if value is not None else fallback
    except ValueError:  # an HTTP-date or garbage: back off normally
        return fallback


def _segments(payload: dict) -> list[Segment]:
    results = payload.get("results", {})
    utterances = results.get("utterances")
    if utterances:
        return [
            Segment(start=u["start"], end=u["end"], text=u["transcript"].strip(),
                    speaker=(f"Speaker {u['speaker'] + 1}"
                             if u.get("speaker") is not None else None))
            for u in utterances if u.get("transcript", "").strip()
        ]
    channels = results.get("channels") or []
    alternatives = (channels[0].get("alternatives") or []) if channels else []
    if alternatives:
        text = (alternatives[0].get("transcript") or "").strip()
        if text:
            return [Segment(start=0.0, end=0.0, text=text)]
    return []
