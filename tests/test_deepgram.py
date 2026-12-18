import io
import json

import pytest

from tape.backends import deepgram
from tape.backends.deepgram import DeepgramBackend, _segments


def test_needs_api_key(monkeypatch):
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="API key"):
        DeepgramBackend("nova-3")


def test_api_key_with_control_chars_is_rejected_without_echoing_secret():
    secret = "dg_secret_value\r\nX-Injected: 1"
    with pytest.raises(ValueError, match="control characters") as exc:
        DeepgramBackend("nova-3", api_key=secret)
    assert "dg_secret_value" not in str(exc.value)


def test_options_become_query_params(monkeypatch):
    backend = DeepgramBackend("nova-3", api_key="k", diarize=True, language="ta")
    assert "diarize=true" in backend._query
    assert "language=ta" in backend._query
    assert "model=nova-3" in backend._query
    assert "api_key" not in backend._query  # consumed, never sent as a param


def test_transcribe_parses_utterances(monkeypatch, tmp_path):
    payload = {"results": {"utterances": [
        {"start": 1.0, "end": 2.5, "transcript": "hello there", "speaker": 0},
        {"start": 3.0, "end": 4.0, "transcript": "hi", "speaker": 1},
        {"start": 5.0, "end": 5.5, "transcript": "   "},
    ]}}

    class FakeResponse(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    captured = {}
    def fake_urlopen(request, timeout):
        captured["auth"] = request.get_header("Authorization")
        return FakeResponse(json.dumps(payload).encode())
    monkeypatch.setattr(deepgram.urllib.request, "urlopen", fake_urlopen)

    wav = tmp_path / "x.wav"
    wav.write_bytes(b"RIFF")
    segments = DeepgramBackend("nova-3", api_key="secret").transcribe_file(wav)
    assert captured["auth"] == "Token secret"
    assert [(s.text, s.speaker) for s in segments] == [
        ("hello there", "Speaker 1"), ("hi", "Speaker 2")]
    assert segments[0].start == 1.0 and segments[1].end == 4.0


def test_segments_falls_back_to_channel_transcript():
    payload = {"results": {"channels": [
        {"alternatives": [{"transcript": "plain text"}]}]}}
    assert [s.text for s in _segments(payload)] == ["plain text"]


def test_registry_manifest_shape():
    from tape.engine.stt import BACKENDS
    for name, m in BACKENDS.items():
        assert {"factory", "extra", "label", "fields"} <= set(m), name
        keys = [f["key"] for f in m["fields"]]
        assert keys[0] == "model", name          # every backend has a model first
        assert all(f["type"] in ("text", "secret", "bool") for f in m["fields"])


def test_make_backend_drops_blank_options(monkeypatch):
    from tape.engine import stt
    seen = {}
    class Fake:
        def __init__(self, model, **options):
            seen.update(options)
            self.model_id = "f"
    monkeypatch.setattr(stt, "BACKENDS", {"f": {"factory": "tests.test_deepgram:Fake",
                        "extra": "", "label": "", "fields": []}})
    import tests.test_deepgram as me
    me.Fake = Fake
    stt.make_backend("f", "m", {"language": "", "diarize": True, "x": None})
    assert seen == {"diarize": True}


def test_empty_alternatives_is_not_an_error():
    assert _segments({"results": {"channels": [{"alternatives": []}]}}) == []
    assert _segments({"results": {"channels": []}}) == []


def test_retries_then_succeeds(monkeypatch, tmp_path):
    import urllib.error
    calls = {"n": 0}

    class FakeResponse(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def flaky_urlopen(request, timeout):
        calls["n"] += 1
        if calls["n"] < 3:
            raise urllib.error.HTTPError(request.full_url, 503, "busy", {"Retry-After": "0"},
                                         io.BytesIO(b"try later"))
        return FakeResponse(json.dumps({"results": {"utterances": [
            {"start": 0, "end": 1, "transcript": "ok"}]}}).encode())
    monkeypatch.setattr(deepgram.urllib.request, "urlopen", flaky_urlopen)
    monkeypatch.setattr(deepgram.time, "sleep", lambda s: None)
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"RIFF")
    segs = DeepgramBackend("nova-3", api_key="k").transcribe_file(wav)
    assert [s.text for s in segs] == ["ok"] and calls["n"] == 3


def test_client_errors_do_not_retry(monkeypatch, tmp_path):
    import urllib.error
    calls = {"n": 0}
    def unauthorized(request, timeout):
        calls["n"] += 1
        raise urllib.error.HTTPError(request.full_url, 401, "nope", {}, io.BytesIO(b"bad key"))
    monkeypatch.setattr(deepgram.urllib.request, "urlopen", unauthorized)
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"RIFF")
    with pytest.raises(RuntimeError, match="HTTP 401"):
        DeepgramBackend("nova-3", api_key="k").transcribe_file(wav)
    assert calls["n"] == 1


def test_http_error_response_body_scrubs_api_key(monkeypatch, tmp_path):
    import urllib.error

    secret = "dg_echoed_secret_xyz"

    def echo_auth(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url, 401, "nope", {}, io.BytesIO(f"bad token {secret}".encode())
        )

    monkeypatch.setattr(deepgram.urllib.request, "urlopen", echo_auth)
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"RIFF")
    with pytest.raises(RuntimeError, match="HTTP 401") as exc:
        DeepgramBackend("nova-3", api_key=secret).transcribe_file(wav)
    assert secret not in str(exc.value)


def test_408_slow_upload_is_retried(monkeypatch, tmp_path):
    import urllib.error
    calls = {"n": 0}
    class FakeResponse(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False
    def slow_then_ok(request, timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(request.full_url, 408, "timeout", {},
                                         io.BytesIO(b'{"err_code":"SLOW_UPLOAD"}'))
        return FakeResponse(json.dumps({"results": {"utterances": [
            {"start": 0, "end": 1, "transcript": "recovered"}]}}).encode())
    monkeypatch.setattr(deepgram.urllib.request, "urlopen", slow_then_ok)
    monkeypatch.setattr(deepgram.time, "sleep", lambda s: None)
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"RIFF")
    assert [s.text for s in DeepgramBackend("nova-3", api_key="k").transcribe_file(wav)] == ["recovered"]
    assert calls["n"] == 2
