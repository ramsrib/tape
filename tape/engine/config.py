"""User config. Lives outside any checkout (~/.tape) — abra's lesson: user
data next to one engine copy is invisible to every other copy.

Profiles are the user-facing unit of provider choice: a named bundle of
backend + model + provider-specific options. The menubar switcher and a
future per-meeting selection both just pick a profile name; the engine
resolves it at finalize time (batch = hot-swappable for free).
"""

import fcntl
import os
import re
import shutil
import sys
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import _toml
from .io import write_text_atomic

TAPE_HOME = Path.home() / ".tape"
CONFIG_PATH = TAPE_HOME / "config.toml"
SPOOL_DIR = TAPE_HOME / "spool"

DEFAULT_MODEL = "mlx-community/parakeet-tdt-0.6b-v3"
DEFAULT_RETENTION_DAYS = 7


def find_tapecap() -> Path | None:
    """Locate the tapecap binary across explicit app-bundle env, PATH,
    ~/.tape/bin, Tape.app, and a local release build."""
    candidates = [
        os.environ.get("TAPE_TAPECAP_PATH"),
        shutil.which("tapecap"),
        TAPE_HOME / "bin" / "tapecap",
        Path("/Applications/Tape.app/Contents/Helpers/tapecap"),
        Path(__file__).resolve().parents[2]
        / "shells"
        / "mac"
        / ".build"
        / "release"
        / "tapecap",
    ]
    for candidate in candidates:
        if candidate:
            path = Path(candidate)
            if path.is_file() and os.access(path, os.X_OK):
                return path
    return None


@dataclass(frozen=True)
class Profile:
    backend: str  # a key in stt.BACKENDS
    model: str
    # Provider-specific keys pass through opaquely (e.g. diarize, language);
    # core never interprets them.
    options: dict = field(default_factory=dict)


def _default_profiles() -> dict[str, Profile]:
    return {"local": Profile(backend="local", model=DEFAULT_MODEL)}


@dataclass(frozen=True)
class Config:
    notes_dir: Path = Path.home() / "Documents" / "tape"
    # Spooled audio is kept this long after finalize — needed to debug bad
    # transcripts and to retranscribe with another profile — then deleted
    # by `tape cleanup`.
    retention_days: int = DEFAULT_RETENTION_DAYS
    # Hardware echo cancellation (voice processing on the mic) — OFF by
    # default: it changed the shared mic signal so the other participants
    # heard degraded audio on the Mac's speakers (2026-08-28). Speaker bleed is
    # removed at finalize via offline AEC (libspeexdsp) + core.drop_crosstalk.
    aec: bool = False
    # Offline echo cancellation (libspeexdsp on the recorded audio, at
    # finalize): removes the far side's bleed from the mic channel with no
    # effect on the live meeting.
    offline_aec: bool = True
    default_profile: str = "local"
    profiles: dict[str, Profile] = field(default_factory=_default_profiles)

    def profile(self, name: str | None = None) -> tuple[str, Profile]:
        name = name or self.default_profile
        try:
            return name, self.profiles[name]
        except KeyError as e:
            raise ValueError(
                f"unknown profile {name!r} (have: {', '.join(sorted(self.profiles))})"
            ) from e


def _parse_config_text(text: str) -> Config:
    data = tomllib.loads(text)
    kwargs: dict = {}
    if "notes_dir" in data:
        if not isinstance(data["notes_dir"], str):
            raise ValueError(f"notes_dir must be a string, got {data['notes_dir']!r}")
        kwargs["notes_dir"] = Path(data["notes_dir"]).expanduser()
    if "default_profile" in data:
        if not isinstance(data["default_profile"], str):
            raise ValueError(f"default_profile must be a string, got {data['default_profile']!r}")
        kwargs["default_profile"] = data["default_profile"]
    if "retention_days" in data:
        val = data["retention_days"]
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            kwargs["retention_days"] = val
        else:
            print(
                f"warning: ignored invalid retention_days value {val!r}; "
                f"using {DEFAULT_RETENTION_DAYS}",
                file=sys.stderr,
            )
            kwargs["retention_days"] = DEFAULT_RETENTION_DAYS
    # Booleans must be real TOML booleans: a stray `aec = "false"` string is
    # truthy and would switch hardware voice processing ON. Fail closed.
    for key, default in (("aec", False), ("offline_aec", True)):
        if key in data:
            if isinstance(data[key], bool):
                kwargs[key] = data[key]
            else:
                print(
                    f"warning: ignored non-boolean {key} value {data[key]!r}; "
                    f"using {str(default).lower()}",
                    file=sys.stderr,
                )
                kwargs[key] = default
    profiles = _default_profiles()
    for name, table in data.get("profiles", {}).items():
        table = dict(table)
        backend = table.pop("backend", None)
        if not isinstance(backend, str) or not backend:
            raise ValueError(f"profile {name!r} is missing required 'backend' key")
        profiles[name] = Profile(
            backend=backend,
            model=table.pop("model", DEFAULT_MODEL),
            options=table,
        )
    kwargs["profiles"] = profiles
    return Config(**kwargs)


def load_config(path: Path | None = None) -> Config:
    path = CONFIG_PATH if path is None else path
    if not path.exists():
        return Config()
    return _parse_config_text(path.read_text())


# ── mutations ────────────────────────────────────────────────────────────
# The engine owns the file. Edits are line-wise (comments and unrelated
# tables survive), serialized under a lock, and written atomically — shells
# fire several writes in a row and must never lose one to a read/modify/write
# race.

SETTABLE = ("notes_dir", "retention_days", "default_profile", "aec", "offline_aec")
PROFILE_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
CONFIG_TEMPLATE = """\
# tape settings. Uncomment to change; defaults shown.
# notes_dir = "~/Documents/tape"
# retention_days = 7        # recorded audio kept this long, then cleaned up
# offline_aec = true        # cancel the far side's echo from the recorded mic at finalize
# aec = false               # hardware (live) echo cancellation: experimental, off
# default_profile = "local"
#
# Profiles bundle a transcription backend + model + its options. Settings in
# the menu bar edits these; each backend declares its own fields. Example:
# [profiles.interviews]
# backend = "deepgram"
# model = "nova-3"
# diarize = true
# api_key = "…"
"""


@contextmanager
def _locked_config():
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    lock_path = CONFIG_PATH.with_suffix(".lock")
    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            lines = CONFIG_PATH.read_text().splitlines() if CONFIG_PATH.exists() else []
            yield lines
            content = "\n".join(lines) + ("\n" if lines else "")
            # Validate full TOML + schema before replacing the live config file.
            if content.strip():
                _parse_config_text(content)
            write_text_atomic(CONFIG_PATH, content, mode=0o600)  # profiles may hold API keys
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def init_config() -> Path:
    """Create the config file from the commented template if absent."""
    with _locked_config() as lines:
        if not lines:
            lines.extend(CONFIG_TEMPLATE.splitlines())
    return CONFIG_PATH


def set_values(assignments: list[tuple[str, str]]) -> None:
    """Apply several KEY=VALUE changes in one locked, atomic write. KEY is a
    top-level setting or profiles.<name>.<key>."""
    for key, _ in assignments:
        if not (key in SETTABLE or key.startswith("profiles.")):
            raise ValueError(
                f"cannot set {key!r} (settable: {', '.join(SETTABLE)}, "
                "or profiles.<name>.<key>)"
            )
    with _locked_config() as lines:
        for key, raw in assignments:
            if key.startswith("profiles."):
                _set_profile_value(lines, key, raw)
            else:
                _set_top_level(lines, key, raw)


def set_value(key: str, raw: str) -> None:
    set_values([(key, raw)])


def _current_profiles(lines: list[str]) -> dict[str, Profile]:
    """Profiles as the file *currently in memory* would load them."""
    try:
        data = tomllib.loads("\n".join(lines))
    except tomllib.TOMLDecodeError:
        return _default_profiles()
    profiles = _default_profiles()
    for name, table in data.get("profiles", {}).items():
        table = dict(table)
        profiles[name] = Profile(
            backend=table.pop("backend", "local"),
            model=table.pop("model", DEFAULT_MODEL),
            options=table,
        )
    return profiles


def _set_top_level(lines: list[str], key: str, raw: str) -> None:
    if key in ("aec", "offline_aec"):
        if raw.lower() not in ("true", "false"):
            raise ValueError(f"{key} must be true or false, got {raw!r}")
        rendered = raw.lower()
    elif key == "retention_days":
        try:
            days = int(raw)
        except ValueError as e:
            raise ValueError(f"retention_days must be a whole number, got {raw!r}") from e
        if days < 0:
            raise ValueError(f"retention_days must be non-negative, got {raw!r}")
        rendered = str(days)
    elif key == "default_profile":
        profiles = _current_profiles(lines)
        if raw not in profiles:
            raise ValueError(
                f"unknown profile {raw!r} (have: {', '.join(sorted(profiles))})"
            )
        rendered = _toml.toml_string(raw)
    else:
        rendered = _toml.toml_string(raw)
    _toml.assign(lines, 0, _toml.top_level_end(lines), key, rendered)


def _manifest_fields(backend: str) -> dict[str, dict]:
    from . import stt

    return {f["key"]: f for f in stt.BACKENDS.get(backend, {}).get("fields", [])}


def _all_secret_keys() -> set[str]:
    from . import stt

    return {
        f["key"]
        for manifest in stt.BACKENDS.values()
        for f in manifest.get("fields", [])
        if f.get("type") == "secret"
    }


def _set_profile_value(lines: list[str], dotted: str, raw: str) -> None:
    """profiles.<name>.<key>: creates the table on first write; renders values
    by the backend manifest's field type (never guesses); switching backend
    prunes options the new backend doesn't declare."""
    parts = dotted.split(".")
    if len(parts) != 3 or not all(parts):
        raise ValueError("profile keys look like profiles.<name>.<key>")
    _, name, key = parts
    if not PROFILE_NAME.match(name):
        raise ValueError(f"profile name {name!r} must match [A-Za-z0-9_-]+")

    from . import stt

    header = f"[profiles.{name}]"
    created = _toml.table_range(lines, header) is None
    if created:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(header)
    rng = _toml.table_range(lines, header)
    assert rng is not None
    start, end = rng
    existing = _current_profiles(lines).get(name)
    backend = raw if key == "backend" else (existing.backend if existing else "local")
    if key == "backend" and raw not in stt.BACKENDS:
        raise ValueError(
            f"unknown backend {raw!r} (have: {', '.join(sorted(stt.BACKENDS))})"
        )
    if created and key != "backend":
        _toml.assign(lines, start + 1, end, "backend", _toml.toml_string(backend))
        rng = _toml.table_range(lines, header)
        assert rng is not None
        start, end = rng
    fields = _manifest_fields(backend)
    if key in _all_secret_keys() and key not in fields:
        raise ValueError(
            f"{key!r} is not supported by backend {backend!r}; set profiles.{name}.backend first"
        )

    if key == "model" and not raw.strip():
        raw = str(fields.get("model", {}).get("default", DEFAULT_MODEL))  # blank = default
    if key in ("backend", "model"):
        rendered = _toml.toml_string(raw)
    elif fields.get(key, {}).get("type") == "bool":
        if raw.lower() not in ("true", "false"):
            raise ValueError(f"{key} must be true or false, got {raw!r}")
        rendered = raw.lower()
    elif not raw.strip():
        _toml.remove_key(lines, start, end, key)  # blank option = unset
        return
    else:
        rendered = _toml.toml_string(raw)
    _toml.assign(lines, start + 1, end, key, rendered)

    if key == "backend":
        # Options declared by the old backend would make the new one refuse
        # to load ("local takes no options"); drop them, keep model.
        rng = _toml.table_range(lines, header)
        assert rng is not None
        start, end = rng
        keep = set(fields) | {"backend", "model"}
        for i in range(end - 1, start, -1):
            k = _toml.line_key(lines[i])
            if k is not None and k not in keep:
                del lines[i]
        # and give the new backend its declared model default
        rng = _toml.table_range(lines, header)
        assert rng is not None
        start, end = rng
        model = str(fields.get("model", {}).get("default", DEFAULT_MODEL))
        _toml.assign(lines, start + 1, end, "model", _toml.toml_string(model))


def remove_profile(name: str) -> None:
    """Delete a [profiles.<name>] table (its lines through the next table)."""
    if name == "local":
        raise ValueError("the built-in local profile can't be removed")
    with _locked_config() as lines:
        if not PROFILE_NAME.match(name):
            raise ValueError(f"profile name {name!r} must match [A-Za-z0-9_-]+")
        if _current_default_profile(lines) == name:
            raise ValueError(f"{name!r} is default_profile; change that first")
        rng = _toml.table_range(lines, f"[profiles.{name}]")
        if rng is None:
            raise ValueError(f"no profile {name!r}")
        start, end = rng
        del lines[start:end]
        while lines and not lines[-1].strip():
            lines.pop()


def _current_default_profile(lines: list[str]) -> str:
    try:
        return tomllib.loads("\n".join(lines)).get("default_profile", "local")
    except tomllib.TOMLDecodeError:
        return "local"


def redacted(profile: Profile) -> dict:
    """Profile options with secret-typed fields masked, for human output."""
    fields = _manifest_fields(profile.backend)
    secrets = _all_secret_keys()
    return {
        k: (
            "••••••"
            if fields.get(k, {}).get("type") == "secret" or k in secrets
            else v
        )
        for k, v in profile.options.items()
    }
