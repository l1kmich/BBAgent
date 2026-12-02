from __future__ import annotations

import base64
import json
import sys
import wave
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as voice_app


def wav_audio(seconds: int) -> bytes:
    audio = BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0" * (seconds * 32_000))
    return audio.getvalue()


def test_health_endpoint():
    client = TestClient(voice_app.app)
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["provider"] == "openrouter"
    assert data["model"] == "openai/whisper-large-v3"


def test_transcribe_rejects_empty_file():
    client = TestClient(voice_app.app)
    resp = client.post(
        "/transcribe",
        files={"file": ("empty.wav", b"", "audio/wav")},
    )
    assert resp.status_code == 400


def test_transcribe_stream_exposes_status_and_final_transcript(openrouter, monkeypatch):
    async def recognize(_samples, _client):
        return "Переведи 500 BYN на счёт аренды", "ru"

    monkeypatch.setattr(voice_app, "_transcribe_openrouter", recognize)
    client = TestClient(voice_app.app)
    response = client.post(
        "/transcribe",
        headers={"Accept": "application/x-ndjson"},
        files={"file": ("voice.wav", wav_audio(1), "audio/wav")},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert [json.loads(line) for line in response.iter_lines()] == [
        {"type": "status", "stage": "decoding"},
        {"type": "status", "stage": "recognizing"},
        {"type": "final", "text": "Переведи 500 BYN на счёт аренды", "language": "ru", "duration_ms": 1000},
    ]


def test_transcribe_rejects_oversized_file(monkeypatch):
    monkeypatch.setattr(voice_app, "MAX_UPLOAD_BYTES", 16)
    client = TestClient(voice_app.app)
    resp = client.post(
        "/transcribe",
        files={"file": ("big.wav", b"0" * 32, "audio/wav")},
    )
    assert resp.status_code == 413


def test_transcribe_rejects_non_audio_mime():
    client = TestClient(voice_app.app)
    resp = client.post(
        "/transcribe",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert resp.status_code == 415

def test_rejects_long_or_invalid_audio_before_inference():
    client = TestClient(voice_app.app)
    for payload in (wav_audio(61), b"invalid"):
        response = client.post(
            "/transcribe", files={"file": ("voice.wav", payload, "audio/wav")}
        )
        assert response.status_code == 422


@pytest.fixture
def openrouter(monkeypatch):
    monkeypatch.setattr(voice_app, "OPENROUTER_API_KEY", "synthetic-test-key")
    monkeypatch.setattr(voice_app, "OPENROUTER_STT_MODEL", "openai/whisper-large-v3")
    monkeypatch.setattr(voice_app, "VOICE_LANGUAGE", "ru")


def test_openrouter_transcribes_only_valid_audio_with_zdr(openrouter, monkeypatch):
    requests = []

    def handle(request):
        requests.append(request)
        assert str(request.url) == "https://openrouter.ai/api/v1/audio/transcriptions"
        assert request.headers["Authorization"] == "Bearer synthetic-test-key"
        body = json.loads(request.content)
        assert body["provider"] == {"zdr": True, "data_collection": "deny"}
        assert body["model"] == "openai/whisper-large-v3"
        assert body["language"] == "ru"
        assert body["input_audio"]["format"] == "wav"
        with wave.open(BytesIO(base64.b64decode(body["input_audio"]["data"])), "rb") as audio:
            assert (audio.getnchannels(), audio.getframerate(), audio.getnframes()) == (1, 16_000, 16_000)
        return httpx.Response(200, json={"text": " Оплата\n счёта "})

    client_class = httpx.AsyncClient
    monkeypatch.setattr(voice_app.httpx, "AsyncClient", lambda **kwargs: client_class(
        transport=httpx.MockTransport(handle), **kwargs,
    ))
    with TestClient(voice_app.app) as client:
        assert client.get("/ready").status_code == 200
        assert client.get("/health").json()["provider"] == "openrouter"
        headers = {"X-BBAgent-Audio-Scope": "synthetic-smoke"}
        invalid = client.post("/transcribe", headers=headers, files={"file": ("bad.wav", wav_audio(61), "audio/wav")})
        assert invalid.status_code == 422
        assert not requests
        response = client.post("/transcribe", headers=headers, files={"file": ("private-name.wav", wav_audio(1), "audio/wav")})
    assert response.status_code == 200
    assert response.json() == {"text": "Оплата счёта", "language": "ru", "duration_ms": 1000}
    assert b"private-name.wav" not in requests[0].content
    assert len(requests) == 1


@pytest.mark.parametrize("upstream", [
    httpx.Response(302, headers={"Location": "https://other.invalid"}),
    httpx.Response(404, json={"error": {"message": "No eligible endpoints"}}),
    httpx.Response(200, json={"text": None}),
])
def test_openrouter_fails_closed(openrouter, monkeypatch, upstream):
    urls = []

    def handle(request):
        urls.append(str(request.url))
        return upstream

    client_class = httpx.AsyncClient
    monkeypatch.setattr(voice_app.httpx, "AsyncClient", lambda **kwargs: client_class(
        transport=httpx.MockTransport(handle), **kwargs,
    ))
    response = TestClient(voice_app.app).post(
        "/transcribe", headers={"X-BBAgent-Audio-Scope": "synthetic-smoke"},
        files={"file": ("voice.wav", wav_audio(1), "audio/wav")},
    )
    assert response.status_code == 503
    assert response.json() == {"detail": "Speech inference is unavailable"}
    assert urls == ["https://openrouter.ai/api/v1/audio/transcriptions"]


def test_openrouter_requires_credentials_at_startup(openrouter, monkeypatch):
    monkeypatch.setattr(voice_app, "OPENROUTER_API_KEY", "")
    with pytest.raises(RuntimeError, match="requires an API key"), TestClient(voice_app.app):
        pytest.fail("Voice started without credentials")
