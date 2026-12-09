"""The teaching socket's envelope, turn ids, duplicate handling and the real-time diagnostics (backend/realtime.py)."""
import json

from mabixai.backend import realtime
from mabixai.tests.test_conversation import app, client, end, home, open_session, send, until_said  # noqa: F401
from mabixai.tests.test_mabcat import login, recv_until


def test_every_message_has_an_envelope_and_replies_carry_the_turn_id(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        started, got = open_session(ws, home)
        seqs = [started["seq"]] + [g["seq"] for g in got]
        assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
        assert all(g["message_id"] and g["ts"] > 1e9 for g in got)
        send(ws, type="student_message", text="What is photosynthesis?", input="text", message_id="c-1")
        reply = until_said(ws)
        tids = {g.get("turn_id") for g in reply if g["type"] == "teacher_response"}
        assert len(tids) == 1 and next(iter(tids)).startswith("t_")
        # the same message again (a resend after a reconnect) is not answered twice
        send(ws, type="student_message", text="What is photosynthesis?", input="text", message_id="c-1")
        send(ws, type="heartbeat")
        got, _ = recv_until(ws, {"heartbeat_ack"})
        assert not any(g["type"] == "teacher_response" for g in got)
        end(ws)
    assert realtime.COUNTERS["duplicates_ignored"] >= 1


def test_turn_latency_and_barge_in_are_measured(client, home):
    realtime.reset()
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="Tell me about leaves", input="text")
        until_said(ws)
        send(ws, type="interrupt", reason="touch")
        recv_until(ws, {"interrupt_ack"})
        end(ws)
    s = realtime.summary()
    assert s["stages"]["first_text_ms"]["n"] >= 1 and s["stages"]["total_ms"]["n"] >= 1
    assert s["barge_in_ms"]["n"] == 1 and s["recent_barge_ins"][0]["reason"] == "touch"
    t = s["recent_turns"][0]
    assert t["kind"] == "student_message" and t["input"] == "text" and "text" not in t  # no child words kept


def test_diagnostics_endpoint_is_for_developers_and_admins(client, home):
    admin = home["admin"]
    client.post("/api/v1/users", headers=admin, json={"email": "dev@rt.test", "role": "developer", "password": "secret-pass"})
    dev = login(client, "dev@rt.test", "secret-pass")
    assert client.get("/api/v1/diagnostics/realtime", headers=home["parent"]).status_code == 403
    r = client.get("/api/v1/diagnostics/realtime", headers=dev)
    assert r.status_code == 200
    d = r.json()
    assert set(d["stages"]) == {"stt_ms", "first_text_ms", "first_audio_ms", "total_ms"}
    assert "retrieval_ms" in d and "live" in d and d["counters"]["messages_out"] > 0
    assert "Asha" not in json.dumps(d)
