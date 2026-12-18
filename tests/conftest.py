"""Shared fixtures for tape engine and CLI tests."""

import json
import os
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tape.engine import stt


class StubBackend:
    """Predictable channel-aware backend for tests that don't need real STT."""

    def __init__(self, model: str = "stub", **options):
        self.model_id = f"stub/{model}"
        self.options = options

    def transcribe_file(self, wav: Path) -> list[stt.Segment]:
        who = {
            "me": "morning shall we start",
            "them": "yes the first item is the roadmap",
        }
        channel = Path(wav).parent.name.split(".")[0]
        return [stt.Segment(start=0.5, end=1.0, text=f"{who.get(channel, 'heard')} {Path(wav).stem}")]


def make_registry(**entries: tuple[str, dict]) -> dict[str, dict]:
    """Build a minimal stt.BACKENDS dict pointing at classes in tests.conftest or any module."""
    registry = {}
    for name, (target, extra) in entries.items():
        factory = target if ":" in target else f"tests.conftest:{target}"
        registry[name] = {
            "factory": factory,
            "extra": "",
            "label": name,
            "fields": [],
            **extra,
        }
    return registry


@pytest.fixture
def restore_tz():
    """Restore TZ + process timezone state after tests that call time.tzset()."""
    prev = os.environ.get("TZ")
    yield
    if prev is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = prev
    time.tzset()


@pytest.fixture
def make_spool(tmp_path: Path):
    """Create a minimal spooled meeting with 1-second 16 kHz segments."""

    def _build(
        name: str = "m1",
        *,
        channels: tuple[tuple[str, str], ...] = (("me", "00000000"), ("them", "00002000")),
        title: str | None = "Evening sync",
        source: str = "zoom",
        profile: str = "local",
        started: str = "2026-08-23T03:05:00.123Z",
        ended: str = "2026-08-23T03:20:00.000Z",
        write_capture: bool = True,
    ) -> Path:
        d = tmp_path / name
        for channel, stem in channels:
            (d / channel).mkdir(parents=True, exist_ok=True)
            sf.write(d / channel / f"{stem}.wav", np.zeros(16_000, dtype=np.float32), 16_000)
        (d / "meeting.json").write_text(
            json.dumps({"id": d.name, "title": title, "profile": profile, "source": source})
        )
        if write_capture:
            (d / "capture.json").write_text(
                json.dumps(
                    {
                        "started": started,
                        "ended": ended,
                        "mic_device": "Test Mic",
                        "aec": False,
                        "channels": sorted({c for c, _ in channels}),
                        "sample_rate": 16_000,
                    }
                )
            )
        return d

    return _build
