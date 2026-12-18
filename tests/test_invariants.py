"""Automated invariants ("rules as checks") enforcing AGENTS.md and external JSON contracts."""

import ast
import json
import plistlib
import re
import tomllib
from pathlib import Path

from tape import cli
from tape.engine import config as cfg_mod
from tape.engine import doctor, note, stt
from tape.engine.core import finalize_meeting
from tests.conftest import make_registry

REPO_ROOT = Path(__file__).resolve().parents[1]
SNAKE_CASE = re.compile(r"^[a-z][a-z0-9_]*$")


def _assert_all_keys_snake_case(obj, *, skip_data_maps: set[str] | None = None, path: str = "$"):
    """Recursively assert every JSON object key is snake_case (skipping user/data maps)."""
    skip = skip_data_maps or set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            assert SNAKE_CASE.match(key), f"non-snake_case key {key!r} at {path}"
            if key not in skip:
                _assert_all_keys_snake_case(value, skip_data_maps=skip, path=f"{path}.{key}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_all_keys_snake_case(item, skip_data_maps=skip, path=f"{path}[{idx}]")


def test_engine_never_imports_backends():
    """Dependency direction invariant: plugins import core, never the reverse."""
    engine_dir = REPO_ROOT / "tape" / "engine"
    for py_file in sorted(engine_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("tape.backends"), (
                        f"{py_file.name} imports {alias.name}; engine must not import backends"
                    )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("tape.backends"), (
                    f"{py_file.name} imports from {mod}; engine must not import backends"
                )
                if node.level > 0:
                    # Relative imports from tape/engine/*.py (level >= 2 reaches tape/)
                    assert not (node.level >= 2 and mod.startswith("backends")), (
                        f"{py_file.name} relatively imports from {mod}"
                    )
                    for alias in node.names:
                        assert not (node.level >= 2 and alias.name == "backends"), (
                            f"{py_file.name} relatively imports backends"
                        )


def test_version_matches_across_pyproject_engine_and_plist():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    expected = pyproject["project"]["version"]
    assert note.TAPE_VERSION == expected

    plist_path = REPO_ROOT / "shells" / "mac" / "Sources" / "tapebar" / "Info.plist"
    with plist_path.open("rb") as f:
        plist = plistlib.load(f)
    assert plist["CFBundleShortVersionString"] == expected


def test_config_json_exact_keys_and_snake_case(tmp_path, monkeypatch, capsys):
    cfg_path = tmp_path / "config.toml"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", cfg_path)
    cli.main(["config", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert set(payload.keys()) == {
        "notes_dir",
        "retention_days",
        "aec",
        "offline_aec",
        "default_profile",
        "profiles",
        "backends",
    }
    _assert_all_keys_snake_case(payload, skip_data_maps={"profiles", "backends", "options"})
    for profile in payload["profiles"].values():
        assert set(profile.keys()) == {"backend", "model", "options"}
    for manifest in payload["backends"].values():
        assert set(manifest.keys()) == {"label", "fields"}


def test_doctor_and_finalize_json_exact_keys_and_no_secret_leaks(
    tmp_path, monkeypatch, make_spool
):
    notes = tmp_path / "notes"
    notes.mkdir()
    secret = "dg_invariant_secret_42"
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f'notes_dir = "{notes}"\n'
        '[profiles.cloud]\nbackend = "cloud"\nmodel = "m"\napi_key = "' + secret + '"\n'
    )
    tapecap = tmp_path / "tapecap"
    tapecap.write_text("#!/bin/sh\n")
    tapecap.chmod(0o755)
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    meeting = make_spool("spool/m1", title="Contract Test", profile="cloud")

    monkeypatch.setattr(
        stt,
        "BACKENDS",
        make_registry(
            local=("StubBackend", {}),
            cloud=(
                "StubBackend",
                {"fields": [{"key": "api_key", "label": "API key", "type": "secret"}]},
            ),
        ),
    )
    monkeypatch.setattr(doctor.aec, "find_library", lambda: "/tmp/libspeexdsp.dylib")

    cfg = cfg_mod.load_config(cfg_path)
    finalize_meeting(meeting, cfg)

    finalize_data = json.loads((meeting / "finalize.json").read_text())
    assert set(finalize_data.keys()) == {
        "v",
        "finalized_at",
        "profile",
        "backend",
        "model",
        "source_audio",
        "aec",
        "channels",
        "transcription",
        "crosstalk_dropped",
        "utterances",
        "note",
    }
    _assert_all_keys_snake_case(finalize_data, skip_data_maps={"channels", "cache"})
    assert secret not in (meeting / "finalize.json").read_text()

    sys_data = doctor.inspect(config_path=cfg_path, spool_dir=spool_dir, tapecap_path=tapecap)
    assert set(sys_data.keys()) == {
        "config",
        "profiles",
        "speexdsp",
        "tapecap",
        "notes_dir",
        "spools",
        "problems",
        "healthy",
    }
    _assert_all_keys_snake_case(sys_data, skip_data_maps={"segments", "secrets"})
    assert set(sys_data["spools"][0]["note"].keys()) == {"path", "written", "exists", "moved"}
    assert secret not in json.dumps(sys_data)
    assert secret not in doctor.render(sys_data)

    meeting_data = doctor.inspect(
        "m1", config_path=cfg_path, spool_dir=spool_dir, tapecap_path=tapecap
    )
    assert set(meeting_data.keys()) == {
        "meeting_id",
        "spool",
        "problems",
        "capture",
        "aec",
        "finalize",
        "channels",
        "caches",
        "note",
        "done",
        "recording",
        "healthy",
    }
    _assert_all_keys_snake_case(meeting_data, skip_data_maps={"channels", "cache"})
    assert set(meeting_data["note"].keys()) == {"path", "written", "exists", "moved"}
