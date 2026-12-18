import pytest

from tape.engine import config as cfg_mod
from tape.engine.config import Config, load_config


def test_defaults():
    cfg = Config()
    name, prof = cfg.profile()
    assert name == "local" and prof.backend == "local"


def test_unknown_profile():
    with pytest.raises(ValueError, match="unknown profile"):
        Config().profile("nope")


def test_load_profiles_and_options(tmp_path, monkeypatch):
    f = tmp_path / "config.toml"
    f.write_text(
        'retention_days = 3\n'
        'default_profile = "interviews"\n'
        '[profiles.interviews]\n'
        'backend = "deepgram"\n'
        'model = "nova-3"\n'
        'diarize = true\n')
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", f)
    cfg = load_config()
    assert cfg.retention_days == 3
    name, prof = cfg.profile()
    assert (name, prof.backend, prof.model) == ("interviews", "deepgram", "nova-3")
    assert prof.options == {"diarize": True}
    assert "local" in cfg.profiles  # built-in profile survives


def test_set_value_preserves_profiles_and_comments(tmp_path, monkeypatch):
    f = tmp_path / "config.toml"
    f.write_text(
        "# my settings\n"
        'retention_days = 7\n'
        "[profiles.x]\n"
        'backend = "deepgram"\n')
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", f)
    cfg_mod.set_value("retention_days", "14")
    cfg_mod.set_value("notes_dir", "~/somewhere")
    text = f.read_text()
    assert "# my settings" in text
    assert "retention_days = 14" in text
    assert 'notes_dir = "~/somewhere"' in text
    assert text.index('notes_dir') < text.index("[profiles.x]")
    assert 'backend = "deepgram"' in text


def test_set_value_rejects_bad_input(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "config.toml")
    with pytest.raises(ValueError, match="cannot set"):
        cfg_mod.set_value("model", "x")
    with pytest.raises(ValueError, match="whole number"):
        cfg_mod.set_value("retention_days", "soon")
    with pytest.raises(ValueError, match="unknown profile"):
        cfg_mod.set_value("default_profile", "nope")


def test_set_profile_value_creates_and_updates(tmp_path, monkeypatch):
    f = tmp_path / "config.toml"
    f.write_text('retention_days = 7\n')
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", f)
    cfg_mod.set_value("profiles.interviews.backend", "deepgram")
    cfg_mod.set_value("profiles.interviews.model", "nova-3")
    cfg_mod.set_value("profiles.interviews.diarize", "true")
    cfg_mod.set_value("profiles.interviews.api_key", "dg_secret")
    cfg_mod.set_value("profiles.interviews.model", "nova-2")  # update in place
    cfg = cfg_mod.load_config()
    prof = cfg.profiles["interviews"]
    assert prof.backend == "deepgram" and prof.model == "nova-2"
    assert prof.options == {"diarize": True, "api_key": "dg_secret"}
    assert "retention_days = 7" in f.read_text()


def test_set_profile_value_validates(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "config.toml")
    with pytest.raises(ValueError, match="unknown backend"):
        cfg_mod.set_value("profiles.x.backend", "whisperx")
    with pytest.raises(ValueError, match="profiles.<name>.<key>"):
        cfg_mod.set_value("profiles.only-two", "x")


def test_set_profile_value_respects_other_tables(tmp_path, monkeypatch):
    f = tmp_path / "config.toml"
    f.write_text("[profiles.a]\nbackend = \"local\"\n\n[profiles.b]\nbackend = \"local\"\n")
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", f)
    cfg_mod.set_value("profiles.a.model", "m")
    cfg = cfg_mod.load_config()
    assert cfg.profiles["a"].model == "m"
    assert cfg.profiles["b"].backend == "local"
    assert cfg.profiles["b"].model == cfg_mod.DEFAULT_MODEL


def test_remove_profile(tmp_path, monkeypatch):
    f = tmp_path / "config.toml"
    f.write_text("retention_days = 7\n\n[profiles.a]\nbackend = \"local\"\n\n"
                 "[profiles.b]\nbackend = \"deepgram\"\napi_key = \"k\"\n")
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", f)
    cfg_mod.remove_profile("b")
    text = f.read_text()
    assert "[profiles.b]" not in text and "api_key" not in text
    assert "[profiles.a]" in text and "retention_days = 7" in text
    with pytest.raises(ValueError, match="built-in"):
        cfg_mod.remove_profile("local")
    with pytest.raises(ValueError, match="no profile"):
        cfg_mod.remove_profile("zzz")


def test_set_values_is_one_atomic_write(tmp_path, monkeypatch):
    f = tmp_path / "config.toml"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", f)
    cfg_mod.set_values([("profiles.interviews.backend", "deepgram"),
                        ("profiles.interviews.model", "nova-3"),
                        ("profiles.interviews.diarize", "true"),
                        ("profiles.interviews.api_key", "k")])
    prof = cfg_mod.load_config().profiles["interviews"]
    assert prof.backend == "deepgram" and prof.model == "nova-3"
    assert prof.options == {"diarize": True, "api_key": "k"}
    assert f.stat().st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob(".config-*"))  # temp file replaced, not left behind


def test_values_render_by_manifest_type_not_by_guessing(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "config.toml")
    cfg_mod.set_values([("profiles.p.backend", "deepgram"),
                        ("profiles.p.model", "123"),          # a text model that looks numeric
                        ("profiles.p.language", "true")])     # text field, not a bool
    prof = cfg_mod.load_config().profiles["p"]
    assert prof.model == "123" and prof.options["language"] == "true"
    with pytest.raises(ValueError, match="true or false"):
        cfg_mod.set_value("profiles.p.diarize", "yes")


def test_backend_switch_prunes_foreign_options_and_resets_model(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "config.toml")
    cfg_mod.set_values([("profiles.p.backend", "deepgram"), ("profiles.p.api_key", "k"),
                        ("profiles.p.diarize", "true"), ("profiles.p.model", "nova-3")])
    cfg_mod.set_value("profiles.p.backend", "local")
    prof = cfg_mod.load_config().profiles["p"]
    assert prof.backend == "local"
    assert prof.options == {}                      # api_key/diarize would break the local backend
    assert prof.model == cfg_mod.DEFAULT_MODEL     # new backend's declared default


def test_blank_model_means_default_and_blank_option_unsets(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "config.toml")
    cfg_mod.set_values([("profiles.p.backend", "deepgram"), ("profiles.p.language", "ta")])
    cfg_mod.set_values([("profiles.p.model", ""), ("profiles.p.language", "")])
    prof = cfg_mod.load_config().profiles["p"]
    assert prof.model == "nova-3" and "language" not in prof.options


def test_profile_name_grammar(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "config.toml")
    for bad in ("foo.bar", "foo]", "my profile", ""):
        with pytest.raises(ValueError):
            cfg_mod.set_value(f"profiles.{bad}.backend", "local")


def test_inline_comments_survive_updates(tmp_path, monkeypatch):
    f = tmp_path / "config.toml"
    f.write_text('retention_days = 7  # a week\n[profiles.p]\nbackend = "deepgram"  # cloud\n')
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", f)
    cfg_mod.set_values([("retention_days", "14"), ("profiles.p.model", "nova-3")])
    text = f.read_text()
    assert "retention_days = 14  # a week" in text
    assert 'backend = "deepgram"  # cloud' in text


def test_init_and_redaction(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "config.toml")
    cfg_mod.init_config()
    assert "# tape settings" in (tmp_path / "config.toml").read_text()
    cfg_mod.init_config()  # idempotent
    cfg_mod.set_values([("profiles.p.backend", "deepgram"), ("profiles.p.api_key", "dg_secret")])
    prof = cfg_mod.load_config().profiles["p"]
    assert cfg_mod.redacted(prof)["api_key"] == "••••••"
    assert cfg_mod.load_config().profiles["p"].options["api_key"] == "dg_secret"


def test_aec_setting_roundtrips(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "config.toml")
    assert cfg_mod.load_config().aec is False       # off by default (degrades the shared mic)
    cfg_mod.set_value("aec", "true")
    assert cfg_mod.load_config().aec is True
    with pytest.raises(ValueError, match="true or false"):
        cfg_mod.set_value("aec", "off")


def test_non_boolean_aec_values_warn_and_use_defaults(tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.toml"
    path.write_text('aec = "true"\noffline_aec = "false"\n')
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", path)
    cfg = cfg_mod.load_config()
    assert cfg.aec is False
    assert cfg.offline_aec is True
    err = capsys.readouterr().err
    assert "ignored non-boolean aec value 'true'" in err
    assert "ignored non-boolean offline_aec value 'false'" in err


def test_invalid_retention_days_and_missing_profile_backend(tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.toml"
    path.write_text("retention_days = true\n")
    cfg = load_config(path)
    assert cfg.retention_days == cfg_mod.DEFAULT_RETENTION_DAYS
    assert "ignored invalid retention_days" in capsys.readouterr().err

    path.write_text('[profiles.broken]\nmodel = "nova-3"\n')
    with pytest.raises(ValueError, match="missing required 'backend'"):
        load_config(path)

    path.write_text("notes_dir = 123\n")
    with pytest.raises(ValueError, match="notes_dir must be a string"):
        load_config(path)

    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "c2.toml")
    with pytest.raises(ValueError, match="non-negative"):
        cfg_mod.set_value("retention_days", "-1")


def test_editing_local_model_and_commented_table_headers_stay_loadable(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text(
        '"default_profile" = "local"\n'
        "[profiles.interviews]  # cloud profile\n"
        'backend = "deepgram"\n'
        'model = "nova-2"\n'
    )
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", path)

    # Updating local's model creates [profiles.local] with backend = "local"
    cfg_mod.set_value("profiles.local.model", "mlx-community/parakeet-tdt-0.6b-v2")
    # Updating a commented table header edits in place instead of duplicating the table
    cfg_mod.set_value("profiles.interviews.model", "nova-3")
    # Updating a quoted top-level key replaces it instead of duplicating it
    cfg_mod.set_value("default_profile", "interviews")

    cfg = cfg_mod.load_config(path)
    assert cfg.default_profile == "interviews"
    assert cfg.profiles["local"].backend == "local"
    assert cfg.profiles["local"].model == "mlx-community/parakeet-tdt-0.6b-v2"
    assert cfg.profiles["interviews"].model == "nova-3"
    assert path.read_text().count("[profiles.interviews]") == 1


def test_secret_field_cannot_be_written_to_unsupported_backend_and_is_always_redacted(
    tmp_path, monkeypatch
):
    path = tmp_path / "config.toml"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", path)
    with pytest.raises(ValueError, match="not supported by backend"):
        cfg_mod.set_value("profiles.work.api_key", "dg_secret")

    # Even if hand-edited onto a local profile, human output still masks it
    prof = cfg_mod.Profile(backend="local", model="m", options={"api_key": "dg_secret"})
    assert cfg_mod.redacted(prof)["api_key"] == "••••••"


def test_find_tapecap_prefers_explicit_env_override(tmp_path, monkeypatch):
    helper = tmp_path / "tapecap"
    helper.write_text("#!/bin/sh\n")
    helper.chmod(0o755)
    monkeypatch.setenv("TAPE_TAPECAP_PATH", str(helper))
    assert cfg_mod.find_tapecap() == helper
