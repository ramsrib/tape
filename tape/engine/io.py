"""Atomic file helpers shared across the engine."""

import json
import os
import tempfile
from pathlib import Path


def write_text_atomic(path: Path, content: str, *, mode: int | None = None) -> None:
    """Write text via a unique sibling temp file and atomic rename.

    Safe under concurrent writers and crashes: readers never see a half-written
    or truncated file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.{os.getpid()}-",
        suffix=".tmp",
    )
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        if mode is not None:
            os.chmod(tmp, mode)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_json_atomic(
    path: Path,
    payload: object,
    *,
    indent: int | None = None,
    mode: int | None = None,
) -> None:
    """Atomically serialize JSON to path."""
    text = json.dumps(payload, indent=indent)
    if indent is not None:
        text += "\n"
    write_text_atomic(path, text, mode=mode)
