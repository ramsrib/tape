"""The built-in local backend: parakeet-mlx on Apple Silicon. Installed via
the `local` extra — core works without it. This is also the reference
implementation for writing a backend: implement Backend, accept
(model, **profile_options), return Segments."""

import os
import sys
import time
from pathlib import Path

from parakeet_mlx import from_pretrained

from tape.engine.stt import Segment


def _ensure_tool_path():
    """parakeet-mlx shells out to ffmpeg; GUI-launched processes get a bare
    PATH without homebrew (abra's lesson)."""
    extras = ["/opt/homebrew/bin", "/usr/local/bin",
              os.path.expanduser("~/.local/bin")]
    parts = os.environ.get("PATH", "").split(":")
    missing = [d for d in extras if d not in parts and os.path.isdir(d)]
    if missing:
        os.environ["PATH"] = ":".join(missing + parts)


def _log(msg: str):
    print(msg, file=sys.stderr, flush=True)


class ParakeetBackend:
    def __init__(self, model: str, **options):
        if options:
            raise ValueError(f"local backend takes no options, got: {sorted(options)}")
        _ensure_tool_path()
        self.model_id = model
        _log(f"loading {model} …")
        t0 = time.perf_counter()
        self._model = from_pretrained(model)
        _log(f"model ready in {time.perf_counter() - t0:.1f}s")

    def transcribe_file(self, wav: Path) -> list[Segment]:
        result = self._model.transcribe(wav)
        sentences = getattr(result, "sentences", None)
        if sentences:
            return [
                Segment(start=s.start, end=s.end, text=s.text.strip())
                for s in sentences if s.text.strip()
            ]
        text = result.text.strip()
        return [Segment(start=0.0, end=0.0, text=text)] if text else []
