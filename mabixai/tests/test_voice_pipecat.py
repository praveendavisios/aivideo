"""Pipecat voice pipeline (mabixai/backend/voice) and the language/voice table.

Real: Pipecat pipeline + Silero VAD, espeak-ng speech in and out, the robot's binary "MC" frames.
Faked (clearly): the STT model (FakeSTT) and the Indic Parler-TTS service (a tiny local HTTP server).
"""
import io
import json
import threading
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mabixai.backend import languages
from mabixai.backend.api import protocol
from mabixai.backend.config import settings
from mabixai.backend.speech.audio import preprocessing as pp
from mabixai.backend.speech.tts import engines
from mabixai.tests.test_mabcat import FakeSTT, espeak, login, recv_spoken, recv_until, ws_auth


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    d = tmp_path_factory.mktemp("voice")
    from mabixai.backend.main import create_app
    return create_app(mount_studio=False, database_url=f"sqlite:///{d}/voice.db")


@pytest.fixture(scope="module")
def client(app):
    return TestClient(app)


@pytest.fixture(scope="module")
def home(client):
    admin = login(client, "admin@mabix.local", "admin")
    assert client.post("/api/v1/users", headers=admin, json={"email": "p@voice.test", "role": "parent",
                                                              "password": "secret-pass"}).status_code == 200
    parent = login(client, "p@voice.test", "secret-pass")
    st = client.post("/api/v1/students", headers=parent, json={"display_name": "Meera", "grade": "3", "age": 8,
                                                                "preferred_language": "en"}).json()
    client.put(f"/api/v1/students/{st['id']}/consent", headers=parent, json={"learning": True, "audio": True})
    dev = client.post("/api/v1/devices", headers=parent, json={"device_id": "mabcat-voice", "student_id": st["id"]}).json()
    return {"parent": parent, "student": st, "token": dev["device_token"]}


@pytest.fixture()
def fake_stt():
    from mabixai.backend.speech import router as rmod
    old = rmod.get_router()
    r = rmod.SpeechRouter(providers=[], routes={"*": "test-stt"})
    fake = FakeSTT(["What is photosynthesis?"])
    r.register(fake)
    rmod.set_router(r)
    yield fake
    rmod.set_router(old)


def start_session(ws, home, **extra):
    assert ws_auth(ws, home["token"])["type"] == "connected"
    ws.send_text(json.dumps({"type": "session_start", "student_id": home["student"]["id"], "tts_sample_rate": 16000,
                             **extra}))
    got, _ = recv_until(ws, {"session_started"})
    return got[-1]


def test_greeting_is_spoken_through_pipecat(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-voice") as ws:
        started = start_session(ws, home)
        assert started["voice_pipeline"] == "pipecat"
        got, frames = recv_spoken(ws)
        start = next(g for g in got if g["type"] == "tts_audio_start")
        sentence = next(g for g in got if g["type"] == "tts_sentence")
        end = got[-1]
        assert start["sample_rate"] == 16000 and sentence["engine"] == "espeak" and sentence["language"] == "en"
        assert end["frames"] == len(frames) > 3
        for i, f in enumerate(frames):
            kind, stream, seq, payload = protocol.unpack(f)
            assert kind == protocol.KIND_TTS and stream == start["stream_id"] and seq == i
            assert 0 < len(payload) <= 4096


def test_child_speaks_teacher_answers(client, home, fake_stt):
    """Robot flow: audio_start, 100 ms mic frames, Silero VAD ends the turn, transcript -> teacher -> voice."""
    a, sr = espeak("What is photosynthesis?", "en-us")
    gap = np.zeros(sr, dtype=np.float32)
    x = pp.resample(np.concatenate([gap[: sr // 2], a, gap, gap]), sr, 16000)
    pcm = pp.float_to_pcm16(x + np.random.default_rng(2).normal(0, 0.003, len(x)).astype(np.float32))
    with client.websocket_connect("/ws/mabcat/mabcat-voice") as ws:
        start_session(ws, home)
        recv_spoken(ws)  # greeting
        ws.send_text(json.dumps({"type": "audio_start", "sample_rate": 16000, "channels": 1,
                                 "audio_format": "pcm_s16le", "language": "auto", "stream_id": 1}))
        ready, _ = recv_until(ws, {"audio_ready"})
        assert ready[-1]["pipeline"] == "pipecat" and ready[-1]["vad"].startswith("silero")
        for seq, i in enumerate(range(0, len(pcm), 3200)):
            ws.send_bytes(protocol.pack(protocol.KIND_MIC, 1, seq, pcm[i:i + 3200]))
        ws.send_text(json.dumps({"type": "speech_ended"}))
        got, _ = recv_until(ws, {"student_transcript"})
        types = [g["type"] for g in got]
        assert "speech_detected" in types and "final_transcript" in types
        final = next(g for g in got if g["type"] == "final_transcript")
        assert final["text"] == "What is photosynthesis?" and final["provider"] == "test-stt"
        assert 1.0 < final["duration"] < 4.0
        got, frames = recv_spoken(ws)
        assert any(g["type"] == "teacher_response" for g in got) and frames
    assert len(fake_stt.calls) == 1


def test_interrupt_stops_speech(client, home):
    long_text = " ".join(f"This is sentence number {i} about plants and sunlight." for i in range(40))
    with client.websocket_connect("/ws/mabcat/mabcat-voice") as ws:
        start_session(ws, home)
        recv_spoken(ws)
        ws.send_text(json.dumps({"type": "tts_request", "text": long_text, "language": "en"}))
        recv_until(ws, {"tts_audio_start"})
        ws.send_text(json.dumps({"type": "interrupt"}))
        got, _ = recv_until(ws, {"tts_audio_end"})
        assert got[-1].get("interrupted") is True
        assert got[-1]["frames"] < 40 * 10  # far fewer frames than the whole text
        ws.send_text(json.dumps({"type": "tts_request", "text": "Still here!", "language": "en"}))
        got, _ = recv_spoken(ws)  # the pipeline keeps working after an interruption
        assert any(g["type"] == "tts_sentence" and g["text"] == "Still here!" for g in got)


def test_classic_pipeline_still_available(client, home, monkeypatch):
    monkeypatch.setattr(settings, "VOICE_PIPELINE", "classic")
    with client.websocket_connect("/ws/mabcat/mabcat-voice") as ws:
        assert start_session(ws, home)["voice_pipeline"] == "classic"
        got, frames = recv_spoken(ws)
        assert frames and any(g["type"] == "tts_sentence" for g in got)


def test_language_list_endpoint(client, home):
    r = client.get("/api/v1/tts/languages", headers=home["parent"])
    assert r.status_code == 200
    langs = {x["code"]: x for x in r.json()["languages"]}
    assert list(langs) == ["en", "hi", "ml", "ta", "kn", "te"]
    assert langs["te"]["native"] == "తెలుగు" and langs["te"]["stt"] == "indicconformer"
    assert langs["ml"]["native"] == "മലയാളം" and langs["ml"]["stt"] == "indicconformer"
    assert langs["en"]["speaks_with"] == "espeak"  # only espeak is enabled in tests


class FakeParler(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps({"ok": True, "device": "test", "languages": ["en", "hi", "ml", "ta", "kn", "te"]}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        FakeParler.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(44100)
            w.writeframes((np.sin(np.arange(22050) / 8) * 6000).astype("<i2").tobytes())
        self.send_response(200)
        self.end_headers()
        self.wfile.write(buf.getvalue())


def test_parler_voices_and_fallback(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), FakeParler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(settings, "TTS_PROVIDERS", ["parler", "espeak"])
    monkeypatch.setattr(settings, "PARLER_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("MABCAT_VOICES", "ta=parler:Kavitha")
    engines.engine("parler")._checked = 0
    try:
        out = {}
        for text in ("നമസ്കാരം!", "नमस्ते!", "வணக்கம்!", "ನಮಸ್ಕಾರ!", "నమస్కారం!"):
            p = list(engines.synthesize_stream(text, "en", out_rate=16000))[0]  # language from the script
            out[p["language"]] = (p["engine"], p["voice"], len(p["pcm"]))
        assert {k: v[:2] for k, v in out.items()} == {"ml": ("parler", "Anjali"), "hi": ("parler", "Divya"),
                                                      "ta": ("parler", "Kavitha"), "kn": ("parler", "Anu"),
                                                      "te": ("parler", "Lalitha")}
        # 0.5 s at 44.1 kHz resampled to 16 kHz s16, then the even pause after every Parler sentence
        gap = int(16000 * engines.SENTENCE_GAP_MS / 1000) * 2
        assert all(v[2] == 16000 + gap for v in out.values())
        assert [r["speaker"] for r in FakeParler.requests[-5:]] == ["Anjali", "Divya", "Kavitha", "Anu", "Lalitha"]
    finally:
        srv.shutdown()
        srv.server_close()
    engines.engine("parler")._checked = 0
    p = list(engines.synthesize_stream("മഴ പെയ്യുന്നു.", "ml"))[0]
    assert p["engine"] == "espeak"  # service gone -> the next engine speaks instead of silence
    assert languages.public_list(engines.status())[2]["speaks_with"] == "espeak"
