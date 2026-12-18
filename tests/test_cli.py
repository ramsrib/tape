"""CLI end-to-end tests (in-process via tape.cli.main)."""

import io
import json
import signal
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tape import cli
from tape.engine import config as cfg_mod
from tape.engine import stt
from tests.conftest import make_registry


def test_config_cli_set_stdin_json_and_secret_redaction(tmp_path, monkeypatch, capsys):
    cfg_path = tmp_path / "config.toml"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", cfg_path)

    cli.main(["config", "init"])
    assert str(cfg_path) in capsys.readouterr().out

    secret = "dg_super_secret_token_987"
    payload = json.dumps(
        [
            ["profiles.interviews.backend", "deepgram"],
            ["profiles.interviews.model", "nova-3"],
            ["profiles.interviews.api_key", secret],
            ["default_profile", "interviews"],
            ["offline_aec", "false"],
        ]
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))
    cli.main(["config", "set", "--stdin"])
    out, err = capsys.readouterr()
    assert out == ""
    assert "profiles.interviews.api_key" in err
    assert secret not in err

    # Human output masks secrets
    cli.main(["config"])
    human = capsys.readouterr().out
    assert secret not in human
    assert "api_key=••••••" in human
    assert "offline_aec = false" in human
    assert "default_profile = interviews" in human

    # JSON output is the raw machine channel consumed over a pipe
    cli.main(["config", "--json"])
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["default_profile"] == "interviews"
    assert parsed["offline_aec"] is False
    assert parsed["profiles"]["interviews"]["options"]["api_key"] == secret

    # Switch default back and remove profile
    cli.main(["config", "set", "default_profile", "local"])
    capsys.readouterr()
    cli.main(["config", "remove-profile", "interviews"])
    assert "removed profile interviews" in capsys.readouterr().err


def test_config_cli_rejects_bad_stdin(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "config.toml")
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    with pytest.raises(SystemExit, match="invalid JSON"):
        cli.main(["config", "set", "--stdin"])

    with pytest.raises(SystemExit, match="--stdin is only valid"):
        cli.main(["config", "--stdin"])


def test_transcribe_finalize_compare_and_cleanup_cli(tmp_path, monkeypatch, capsys, make_spool):
    cfg_path = tmp_path / "config.toml"
    notes_dir = tmp_path / "notes"
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    cfg_path.write_text(
        f'notes_dir = "{notes_dir}"\n'
        "retention_days = 0\n"
        '[profiles.alt]\nbackend = "alt"\nmodel = "m2"\n'
    )
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(cfg_mod, "SPOOL_DIR", spool_dir)
    monkeypatch.setattr(
        stt,
        "BACKENDS",
        make_registry(local=("StubBackend", {}), alt=("StubBackend", {})),
    )

    # Ad-hoc transcribe
    wav = tmp_path / "adhoc.wav"
    sf.write(wav, np.zeros(16_000, dtype=np.float32), 16_000)
    cli.main(["transcribe", str(wav), "--title", "Adhoc"])
    note_path = Path(capsys.readouterr().out.strip())
    assert note_path.is_file() and "Adhoc" in note_path.read_text()

    # Finalize spooled meeting
    meeting = make_spool("spool/m1", title="CLI Sync")
    assert meeting.parent == spool_dir
    cli.main(["finalize", "m1"])
    finalized_note = Path(capsys.readouterr().out.strip())
    assert finalized_note.is_file() and "CLI Sync" in finalized_note.read_text()

    # Compare profiles
    cli.main(["compare", "m1", "local", "alt"])
    cmp_path = Path(capsys.readouterr().out.strip())
    assert cmp_path.is_file() and "Compare m1" in cmp_path.read_text()

    # Cleanup expires done spools past retention_days=0
    done = meeting / "done"
    past = time.time() - 60
    import os

    os.utime(done, (past, past))
    cli.main(["cleanup"])
    assert "removed 1 meeting spool(s)" in capsys.readouterr().out
    assert not meeting.exists()


def test_record_cli_quiet_stop_and_no_finalize(tmp_path, monkeypatch, capsys):
    cfg_path = tmp_path / "config.toml"
    spool_dir = tmp_path / "spool"
    fake_tapecap = tmp_path / "tapecap"
    fake_tapecap.write_text("#!/bin/sh\n")
    cfg_path.write_text('aec = true\n')
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(cfg_mod, "SPOOL_DIR", spool_dir)
    monkeypatch.setattr(cfg_mod, "find_tapecap", lambda: fake_tapecap)

    seen: dict = {}

    class FakeProc:
        def __init__(self, cmd):
            seen["cmd"] = cmd
            self.returncode = 0
            self.signals: list[int] = []
            self._waits = 0
            # Simulate tapecap creating its channel dir
            out_dir = Path(cmd[cmd.index("--out") + 1])
            (out_dir / "me").mkdir(parents=True, exist_ok=True)

        def wait(self, timeout=None):
            self._waits += 1
            if self._waits == 1:
                raise subprocess.TimeoutExpired(seen["cmd"], timeout or 5)
            return self.returncode

        def send_signal(self, sig):
            self.signals.append(sig)
            seen["signals"] = list(self.signals)

    monkeypatch.setattr(subprocess, "Popen", FakeProc)
    monkeypatch.setattr("tape.engine.spool.is_quiet", lambda *a, **k: True)

    prev_int = signal.getsignal(signal.SIGINT)
    prev_term = signal.getsignal(signal.SIGTERM)
    try:
        cli.main(["record", "--source", "manual", "--no-finalize", "--stop-after-quiet", "1"])
    finally:
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)
    out, err = capsys.readouterr()
    assert "--aec" in seen["cmd"]
    assert seen["signals"] == [signal.SIGINT]
    assert "stopped: quiet" in out
    assert "spooled:" in err
    meeting_dir = Path(seen["cmd"][seen["cmd"].index("--out") + 1])
    meta = json.loads((meeting_dir / "meeting.json").read_text())
    assert meta["source"] == "manual"
    assert meta["profile"] == "local"
    assert meta["id"] == meeting_dir.name


def test_doctor_cli_exit_code(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("tape.engine.doctor.run", lambda *a, **k: 1)
    with pytest.raises(SystemExit) as exc:
        cli.main(["doctor"])
    assert exc.value.code == 1
