import json

import numpy as np
import soundfile as sf

from tape.engine import doctor, stt


class DoctorBackend:
    pass


def _healthy_fixture(tmp_path, monkeypatch):
    notes = tmp_path / "notes"
    notes.mkdir()
    config = tmp_path / "config.toml"
    config.write_text(f'notes_dir = "{notes}"\n')
    tapecap = tmp_path / "tapecap"
    tapecap.write_text("#!/bin/sh\n")
    tapecap.chmod(0o755)
    spool_dir = tmp_path / "spool"
    meeting = spool_dir / "good"
    (meeting / "me").mkdir(parents=True)
    sf.write(meeting / "me" / "00000000.wav", np.zeros(160, np.float32), 16_000)
    note = notes / "good.md"
    note.write_text("# Good\n")
    (meeting / "note").write_text(str(note))
    (meeting / "done").touch()
    (meeting / "capture.json").write_text(json.dumps({"channels": ["me"], "aec": False}))
    (meeting / "finalize.json").write_text(json.dumps({"v": 1, "note": str(note)}))
    monkeypatch.setattr(stt, "BACKENDS", {"local": {
        "factory": "tests.test_doctor:DoctorBackend", "extra": "", "label": "local",
        "fields": []}})
    monkeypatch.setattr(doctor.aec, "find_library", lambda: "/tmp/libspeexdsp.dylib")
    return config, spool_dir, tapecap, meeting


def test_doctor_system_health_and_bad_spool_exit_status(tmp_path, monkeypatch, capsys):
    config, spool_dir, tapecap, _ = _healthy_fixture(tmp_path, monkeypatch)
    assert doctor.run(config_path=config, spool_dir=spool_dir, tapecap_path=tapecap) == 0
    assert "good:" in capsys.readouterr().out

    # A fresh spool without capture.json is a recording in progress, not a problem.
    live = spool_dir / "live"
    (live / "me").mkdir(parents=True)
    sf.write(live / "me" / "00000000.wav", np.zeros(160, np.float32), 16_000)
    assert doctor.run(config_path=config, spool_dir=spool_dir, tapecap_path=tapecap) == 0
    assert "live: " in capsys.readouterr().out

    # capture.json present = the recording ended; unfinalized is now a problem.
    bad = spool_dir / "unfinished"
    (bad / "me").mkdir(parents=True)
    sf.write(bad / "me" / "00000000.wav", np.zeros(160, np.float32), 16_000)
    (bad / "capture.json").write_text(json.dumps({"channels": ["me"], "ended": "x"}))
    assert doctor.run(config_path=config, spool_dir=spool_dir, tapecap_path=tapecap) == 1
    output = capsys.readouterr().out
    assert "unfinished" in output
    assert "not finalized" in output
    assert "note was not written" in output


def test_doctor_meeting_deep_dive_and_json(tmp_path, monkeypatch, capsys):
    config, spool_dir, tapecap, meeting = _healthy_fixture(tmp_path, monkeypatch)
    (meeting / "000.cache.json").write_text("{}")
    assert doctor.run("good", json_output=True, config_path=config,
                      spool_dir=spool_dir, tapecap_path=tapecap) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["capture"]["channels"] == ["me"]
    assert data["channels"]["me"]["segments"] == 1
    assert data["caches"] == ["000.cache.json"]
    assert data["note"]["exists"] is True
    assert data["note"]["moved"] is False


def test_doctor_meeting_inspect_treats_live_recording_as_healthy(tmp_path, monkeypatch):
    config, spool_dir, tapecap, _ = _healthy_fixture(tmp_path, monkeypatch)
    live = spool_dir / "live"
    (live / "me").mkdir(parents=True)
    sf.write(live / "me" / "00000000.wav", np.zeros(160, np.float32), 16_000)

    data = doctor.inspect("live", config_path=config, spool_dir=spool_dir, tapecap_path=tapecap)
    assert data["healthy"] is True
    assert data["recording"] is True
    assert data["note"] == {"path": None, "written": False, "exists": False, "moved": False}


def test_doctor_accepts_env_var_for_secret_field(tmp_path, monkeypatch):
    config, spool_dir, tapecap, _ = _healthy_fixture(tmp_path, monkeypatch)
    config.write_text(
        config.read_text() + '\n[profiles.cloud]\nbackend = "cloud"\nmodel = "nova-3"\n'
    )
    monkeypatch.setattr(
        stt,
        "BACKENDS",
        {
            "local": {"factory": "tests.test_doctor:DoctorBackend", "extra": "", "label": "local", "fields": []},
            "cloud": {
                "factory": "tests.test_doctor:DoctorBackend",
                "extra": "",
                "label": "cloud",
                "fields": [{"key": "api_key", "label": "API key", "type": "secret", "env_key": "TEST_CLOUD_KEY"}],
            },
        },
    )
    monkeypatch.delenv("TEST_CLOUD_KEY", raising=False)
    missing = doctor.inspect(config_path=config, spool_dir=spool_dir, tapecap_path=tapecap)
    assert missing["healthy"] is False

    monkeypatch.setenv("TEST_CLOUD_KEY", "env_secret")
    present = doctor.inspect(config_path=config, spool_dir=spool_dir, tapecap_path=tapecap)
    assert present["healthy"] is True
