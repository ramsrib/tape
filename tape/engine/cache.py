"""Content-addressed transcription caches stored alongside spool audio."""

import hashlib
import json
import re
from dataclasses import asdict
from pathlib import Path
from typing import TypeVar

from .io import write_json_atomic
from .stt import Backend, Segment

CACHE_VERSION = 3

T = TypeVar("T")


def cache_slug(backend: Backend) -> str:
    key = getattr(backend, "cache_key", backend.model_id)
    return re.sub(r"[^A-Za-z0-9._-]+", "_", key)


def cache_path(wav: Path, backend: Backend) -> Path:
    """Per-segment result sidecar beside the wav, keyed by backend + model +
    options. A rerun (retry, retranscribe, compare) never re-uploads what
    this exact configuration already did; cleanup removes it with the spool."""
    return wav.with_name(f"{wav.stem}.{cache_slug(backend)}.json")


def write_cache(path: Path, payload: dict) -> None:
    """An interrupted or concurrent finalize cannot leave a partial cache."""
    write_json_atomic(path, {"v": CACHE_VERSION, **payload})


def read_cache(
    path: Path,
    required_key: str,
    item_type: type[T],
    fingerprint: str | None = None,
) -> list[T] | None:
    """Validate and construct cached dataclasses; every bad payload is a miss."""
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict) or data.get("v") != CACHE_VERSION:
            return None
        if fingerprint is not None and data.get("fingerprint") != fingerprint:
            return None
        items = data.get(required_key)
        if not isinstance(items, list):
            return None
        return [item_type(**item) for item in items]
    except (OSError, ValueError, TypeError):
        return None


def content_sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stitched_fingerprint(segments: list[tuple[float, Path]]) -> str:
    digest = hashlib.sha1()
    for _, wav in segments:
        digest.update(f"{wav.name}:{content_sha1(wav)}".encode())
    return digest.hexdigest()


def transcribe_segment_cached(
    backend: Backend,
    wav: Path,
    cache_state: list[str] | None = None,
) -> list[Segment]:
    cache = cache_path(wav, backend)
    stamp = content_sha1(wav)
    segments = read_cache(cache, "segments", Segment, stamp)
    if segments is not None:
        if cache_state is not None:
            cache_state.append("hit")
        return segments
    if cache_state is not None:
        cache_state.append("miss")
    segments = backend.transcribe_file(wav)
    write_cache(cache, {"fingerprint": stamp, "segments": [asdict(s) for s in segments]})
    return segments
