"""The provider contract. Core defines Segment + Backend and the registry;
every backend — including the built-in local one — is a plugin behind the
same interface. Plugins import core, never the reverse.

Registered factories are imported lazily, so core never loads a provider's
dependencies until that provider is actually selected. At open-source time
this registry merges with entry-point discovery (`tape.backends`) so
third-party packages can self-register.
"""

import hashlib
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Literal, NotRequired, Protocol, TypedDict

SAMPLE_RATE = 16_000  # spool contract: 16 kHz mono wav


class FieldSpec(TypedDict):
    key: str
    label: str
    type: Literal["text", "secret", "bool"]
    default: NotRequired[str | bool]
    placeholder: NotRequired[str]
    help: NotRequired[str]
    env_key: NotRequired[str]


class BackendManifest(TypedDict):
    factory: str
    extra: str
    label: str
    fields: list[FieldSpec]
    concurrency: NotRequired[int]
    stitch: NotRequired[bool]


@dataclass(frozen=True)
class Segment:
    """One transcribed span within a single wav, seconds from wav start."""

    start: float
    end: float
    text: str
    speaker: str | None = None  # provider diarization label, if any


class Backend(Protocol):
    model_id: str

    def transcribe_file(self, wav: Path) -> list[Segment]: ...


# The registry is a manifest per backend: how to build it, which fields a
# profile using it has, how many segments may be transcribed at once
# (`concurrency`: cloud backends parallelize; MLX is single-stream), and
# whether a channel's segments should be stitched into ONE request (`stitch`:
# diarization is per request, so per-segment uploads reset speaker ids every
# few seconds; stitching also turns ~500 fragile uploads into one). Shells render
# settings from `fields` — a backend owns its own configuration surface; the UI
# hardcodes nothing per provider.
# field: {key, label, type: text|secret|bool, default?, placeholder?, help?, env_key?}
# `model` is stored as the profile's model; every other key becomes a
# profile option passed to the factory as factory(model, **options).
BACKENDS: dict[str, BackendManifest] = {
    "local": {
        "factory": "tape.backends.local:ParakeetBackend",
        "extra": "tape[local]",
        "label": "Local (parakeet-mlx, on-device)",
        "concurrency": 1,
        "fields": [
            {
                "key": "model",
                "label": "Model",
                "type": "text",
                "default": "mlx-community/parakeet-tdt-0.6b-v3",
                "help": "a parakeet-mlx model id on the Hugging Face hub",
            },
        ],
    },
    "deepgram": {
        "factory": "tape.backends.deepgram:DeepgramBackend",
        "extra": "tape",
        "label": "Deepgram (cloud)",
        "concurrency": 4,
        "stitch": True,
        "fields": [
            {"key": "model", "label": "Model", "type": "text", "default": "nova-3"},
            {
                "key": "api_key",
                "label": "API key",
                "type": "secret",
                "placeholder": "paste your Deepgram key",
                "env_key": "DEEPGRAM_API_KEY",
            },
            {
                "key": "diarize",
                "label": "Separate far-side speakers",
                "type": "bool",
                "default": True,
            },
            {
                "key": "language",
                "label": "Language",
                "type": "text",
                "placeholder": "auto-detect (or en, ta, …)",
            },
        ],
    },
}


def make_backend(name: str, model: str, options: dict | None = None) -> Backend:
    try:
        manifest = BACKENDS[name]
    except KeyError as e:
        raise ValueError(
            f"unknown backend {name!r} (have: {', '.join(sorted(BACKENDS))})"
        ) from e
    module_name, _, attr = manifest["factory"].partition(":")
    try:
        module = import_module(module_name)
    except ImportError as e:
        raise RuntimeError(
            f"backend {name!r} is not installed — install {manifest['extra']} "
            f"(missing module: {e.name})"
        ) from e
    options = {k: v for k, v in (options or {}).items() if v not in ("", None)}
    backend = getattr(module, attr)(model, **options)
    # Cache identity: provider + model + every result-affecting option (never
    # secrets). Two nova-3 profiles with different diarize/language settings
    # must not share transcription results.
    secret = {f["key"] for f in manifest["fields"] if f.get("type") == "secret"}
    public = sorted((k, str(v)) for k, v in options.items() if k not in secret)
    identity = repr((name, model, public)).encode()
    backend.cache_key = f"{name}-{model}-" + hashlib.sha1(identity).hexdigest()[:8]
    return backend
