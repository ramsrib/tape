"""Unit tests for the local parakeet-mlx backend with parakeet_mlx stubbed."""

import importlib
import os
import sys
import types

import pytest


def _install_fake_parakeet(monkeypatch, *, sentences=None, text="fallback text"):
    loaded = []

    class FakeModel:
        def transcribe(self, wav):
            return types.SimpleNamespace(sentences=sentences, text=text)

    fake_mod = types.ModuleType("parakeet_mlx")

    def from_pretrained(model):
        loaded.append(model)
        return FakeModel()

    fake_mod.from_pretrained = from_pretrained
    monkeypatch.setitem(sys.modules, "parakeet_mlx", fake_mod)
    monkeypatch.delitem(sys.modules, "tape.backends.local", raising=False)
    mod = importlib.import_module("tape.backends.local")
    monkeypatch.setitem(sys.modules, "tape.backends.local", mod)
    return mod, loaded


def test_local_backend_rejects_options(monkeypatch):
    local, _ = _install_fake_parakeet(monkeypatch)
    with pytest.raises(ValueError, match="takes no options"):
        local.ParakeetBackend("m", diarize=True)


def test_local_backend_parses_sentences_and_fallback(monkeypatch, tmp_path):
    sentences = [
        types.SimpleNamespace(start=0.2, end=1.1, text=" hello world "),
        types.SimpleNamespace(start=1.2, end=1.5, text="   "),
    ]
    local, loaded = _install_fake_parakeet(monkeypatch, sentences=sentences)
    backend = local.ParakeetBackend("mlx-community/parakeet-tdt-0.6b-v3")
    assert loaded == ["mlx-community/parakeet-tdt-0.6b-v3"]
    assert backend.model_id == "mlx-community/parakeet-tdt-0.6b-v3"
    segs = backend.transcribe_file(tmp_path / "a.wav")
    assert len(segs) == 1
    assert (segs[0].start, segs[0].end, segs[0].text) == (0.2, 1.1, "hello world")

    local2, _ = _install_fake_parakeet(monkeypatch, sentences=None, text="  plain text  ")
    segs2 = local2.ParakeetBackend("m").transcribe_file(tmp_path / "a.wav")
    assert len(segs2) == 1
    assert (segs2[0].start, segs2[0].end, segs2[0].text) == (0.0, 0.0, "plain text")


def test_ensure_tool_path_is_idempotent(monkeypatch):
    local, _ = _install_fake_parakeet(monkeypatch)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    local._ensure_tool_path()
    after_first = os.environ["PATH"]
    local._ensure_tool_path()
    assert os.environ["PATH"] == after_first
