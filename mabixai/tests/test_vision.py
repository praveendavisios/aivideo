"""Camera vision end to end: pairing a camera with a robot, the parent's three consents, the camera websocket,
modes that follow consent, reactions (away, welcome back), the self-test, faults that never stop a lesson,
the health card, notifications and the developer diagnostics.

Real: the server, its database, both websockets, Pillow. Faked (clearly): the vision worker (FakeVision returns
labels we choose), or an unreachable worker for the fault tests."""
import base64
import json
import threading
import time

import pytest

from mabixai.backend.api import protocol
from mabixai.backend.vision import client as vclient
from mabixai.backend.vision import manager
from mabixai.backend.vision import state as vstate
from mabixai.tests.test_conversation import app, client, end, home, open_session, send, until_said  # noqa: F401
from mabixai.tests.test_mabcat import recv_until
from mabixai.tests.test_vision_units import jpeg

ROBOT = "mabcat-conv"


class FakeVision:
    """Stands in for the vision worker: returns the labels the test sets."""

    def __init__(self, labels=None):
        self.labels = labels or {"faces": 1, "looking": "screen", "cues": {}}
        self.calls = []
        self.breaker = vclient.Breaker()

    @property
    def down(self):
        return False

    def analyze(self, data, mode):
        self.calls.append(mode)
        return dict(self.labels)

    def info(self):
        return {"url": "fake", "breaker": "closed", "last_error": "", "last_ms": 1}

    def health(self):
        return {"ok": True}


@pytest.fixture(autouse=True)
def clean():
    manager.reset()
    yield
    manager.reset()
    vclient.set_client(None)


@pytest.fixture(scope="module")
def camera(client, home):
    r = client.post("/api/v1/devices", headers=home["parent"],
                    json={"device_id": "cam-conv", "name": "Head camera", "kind": "camera", "paired_device_id": ROBOT})
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "camera" and r.json()["paired_device_id"] == ROBOT
    return r.json()["device_token"]


def consent(client, home, camera=True, affect=False, sign=False, who="parent"):
    return client.put(f"/api/v1/students/{home['student']['id']}/camera-consent", headers=home[who],
                      json={"camera": camera, "affect": affect, "sign": sign})


def cam_connect(ws, token):
    ws.send_text(json.dumps({"type": "auth", "token": token}))
    hello = json.loads(ws.receive_text())
    assert hello["type"] == "connected" and hello["robot_id"] == ROBOT, hello
    ws.send_text(json.dumps({"type": "camera_hello", "firmware": "mabcat-cam 0.1", "sensor": "OV3660",
                             "reset_reason": "poweron"}))
    return mode(ws)


def mode(ws, want=None):
    for _ in range(50):
        m = json.loads(ws.receive_text())
        if m["type"] == "camera_mode" and (want is None or m["mode"] == want):
            return m
    raise AssertionError(f"no camera_mode {want}")


def push(ws, seed):
    ws.send_bytes(protocol.pack(protocol.KIND_IMAGE, 1, seed, jpeg("ok", seed)))


def wait(cond, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.05)
    return False


# ---------------------------------------------------------------- pairing and consent
def test_pairing_rules(client, home, camera):
    p = home["parent"]
    r = client.post("/api/v1/devices", headers=home["stranger"],
                    json={"device_id": "cam-x", "kind": "camera", "paired_device_id": ROBOT})
    assert r.status_code == 400  # not their robot
    assert client.post("/api/v1/devices", headers=p, json={"device_id": "cam-y", "kind": "camera",
                                                           "paired_device_id": "cam-conv"}).status_code == 400  # a camera
    assert client.post("/api/v1/devices", headers=p, json={"device_id": "bot-y", "paired_device_id": ROBOT}).status_code == 400
    assert client.post("/api/v1/devices", headers=p, json={"device_id": "cam-z", "kind": "toaster"}).status_code == 422
    devs = {d["id"]: d for d in client.get("/api/v1/devices", headers=p).json()}
    assert devs["cam-conv"]["kind"] == "camera" and devs[ROBOT]["kind"] == "robot"


def test_camera_cannot_teach_and_bad_tokens_are_refused(client, camera):
    with client.websocket_connect("/ws/mabcat/cam-conv") as ws:
        ws.send_text(json.dumps({"type": "auth", "token": camera}))
        assert json.loads(ws.receive_text())["code"] == "camera_device"
    with client.websocket_connect("/ws/mabcat/camera/cam-conv") as ws:
        ws.send_text(json.dumps({"type": "auth", "token": "wrong"}))
        assert json.loads(ws.receive_text())["code"] == "auth_failed"


def db_events(session_id, kinds=None):
    from sqlalchemy import select
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import TeachingEvent
    with session_scope() as db:
        return [(e.event_type, dict(e.data or {})) for e in db.scalars(
            select(TeachingEvent).where(TeachingEvent.session_id == session_id).order_by(TeachingEvent.id))
            if kinds is None or e.event_type in kinds]


def test_three_consents_off_by_default_and_only_the_parent_sets_them(client, home):
    st = [s for s in client.get("/api/v1/students", headers=home["parent"]).json() if s["id"] == home["student"]["id"]][0]
    assert st["consent_camera"] is False and st["consent_affect"] is False and st["consent_sign"] is False
    assert consent(client, home, who="stranger").status_code == 404
    assert consent(client, home, who="admin").status_code == 200  # admin may
    r = consent(client, home, camera=False, affect=True, sign=True)
    assert r.status_code == 200 and not r.json()["consent_affect"] and not r.json()["consent_sign"]  # need the camera
    r = consent(client, home, camera=True, affect=True)
    assert r.json()["consent_camera"] and r.json()["consent_affect"] and not r.json()["consent_sign"]
    from sqlalchemy import select
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import AuditLog
    with session_scope() as db:
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "student.camera_consent")).all()
        assert rows and rows[-1].detail == {"camera": True, "affect": True, "sign": False}
    r = client.put(f"/api/v1/students/{home['student']['id']}/consent", headers=home["parent"],
                   json={"learning": False, "audio": False})
    assert r.json()["consent_camera"] is False  # no tutoring, no camera
    assert consent(client, home).status_code == 400  # the camera needs consent to tutoring first
    client.put(f"/api/v1/students/{home['student']['id']}/consent", headers=home["parent"],
               json={"learning": True, "audio": True})
    consent(client, home, camera=False)


# ---------------------------------------------------------------- modes follow consent; nothing outside a lesson
def test_no_consent_no_looking_and_mode_follows_consent(client, home, camera):
    fake = FakeVision()
    vclient.set_client(fake)
    consent(client, home, camera=False)
    with client.websocket_connect(f"/ws/mabcat/camera/cam-conv") as cam:
        assert cam_connect(cam, camera)["mode"] == "off"
        push(cam, 1)  # outside a lesson: dropped unread
        assert wait(lambda: manager.get(ROBOT).dropped >= 1)
        with client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
            open_session(ws, home)  # no camera consent: the lesson starts as always, camera stays off
            push(cam, 2)
            assert wait(lambda: manager.get(ROBOT).dropped >= 2) and fake.calls == []
            end(ws)
        consent(client, home, camera=True)
        with client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
            open_session(ws, home)
            assert mode(cam, "presence")["fps"] == 3
            push(cam, 3)
            assert wait(lambda: fake.calls == ["presence"])
            end(ws)
        assert mode(cam, "off")["fps"] == 0
        consent(client, home, camera=True, affect=True, sign=True)
        with client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
            open_session(ws, home)
            assert mode(cam, "affect")
            fake.labels = {"faces": 1, "looking": "screen", "cues": {}, "hands": 2, "hands_up": True}
            push(cam, 4)
            assert wait(lambda: fake.calls[-1:] == ["affect"])
            time.sleep(1.1)
            push(cam, 5)  # hands up for a second: sign mode, 12 pictures a second
            assert mode(cam, "sign")["fps"] == 12
            end(ws)
    consent(client, home, camera=False)


def said_for(ws, reason, all_msgs=False, limit=20):
    """The next teacher_response from the camera with this reason (all messages up to it with all_msgs)."""
    seen = []
    for _ in range(limit):
        got = until_said(ws)
        seen += got
        hit = [g for g in got if g["type"] == "teacher_response" and g.get("reason") == reason]
        if hit:
            return seen if all_msgs else hit[-1]
    raise AssertionError(f"Mab Cat did not say {reason}")


# ---------------------------------------------------------------- away and back
def test_away_then_welcome_back(client, home, camera, monkeypatch):
    monkeypatch.setattr(vstate, "AWAY_S", 0.3)
    monkeypatch.setattr(manager, "STATE_EVERY_S", 0.0)  # every picture read (the test sends them fast)
    fake = FakeVision({"faces": 0})
    vclient.set_client(fake)
    consent(client, home, camera=True, affect=True)
    with client.websocket_connect(f"/ws/mabcat/camera/cam-conv") as cam, \
            client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
        cam_connect(cam, camera)
        started, _ = open_session(ws, home)
        mode(cam, "affect")
        for i in range(3):
            push(cam, 10 + i)
            time.sleep(0.25)
        assert wait(lambda: manager.get(ROBOT).away)
        from mabixai.backend.conversation import phrases
        closer = said_for(ws, "come_closer")  # out of the picture: asked by name to come closer
        assert closer["text"] in [t.format(name="Asha") for t in phrases.P["en"]["come_closer"]]
        fake.labels = {"faces": 1, "looking": "screen", "cues": {}}
        push(cam, 20)
        time.sleep(0.1)
        push(cam, 21)
        got = said_for(ws, "welcome_back", all_msgs=True)
        back = got[-1]
        assert back["text"] in phrases.P["en"]["welcome_back"]
        # what the camera read goes to consoles only, never to the robot's screen, never said to the child
        assert all("frustrated" not in g.get("text", "") for g in got)
        end(ws)
    ev = db_events(started["session_id"], {"SESSION_PAUSED", "SESSION_RESUMED"})
    assert ev == [("SESSION_PAUSED", {"reason": "child_away"}), ("SESSION_RESUMED", {"reason": "child_back"})]
    consent(client, home, camera=False)


# ---------------------------------------------------------------- concentrate, come closer (by name)
def test_concentrate_and_come_closer_by_name(client, home, camera, monkeypatch):
    monkeypatch.setattr(manager, "DISTRACTED_S", 0.0)
    monkeypatch.setattr(manager, "FAR_S", 0.2)
    fake = FakeVision({"faces": 1, "looking": "away", "cues": {}, "face_box": [0.3, 0.2, 0.6, 0.6]})
    vclient.set_client(fake)
    consent(client, home, camera=True, affect=True)
    from mabixai.backend.conversation import phrases
    with client.websocket_connect("/ws/mabcat/camera/cam-conv") as cam, \
            client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
        cam_connect(cam, camera)
        open_session(ws, home)
        mode(cam, "affect")
        for i in range(8):  # looking away, reading after reading
            push(cam, 60 + i)
            time.sleep(0.15)
        msg = said_for(ws, "concentrate")
        assert msg["text"] in [t.format(name="Asha") for t in phrases.P["en"]["concentrate"]]
        assert "Asha" in msg["text"] and msg["engine"] == "camera"
        fake.labels = {"faces": 1, "looking": "screen", "cues": {}, "face_box": [0.47, 0.45, 0.52, 0.5]}  # small face
        for i in range(6):
            push(cam, 80 + i)
            time.sleep(0.15)
        msg = said_for(ws, "come_closer")
        assert msg["text"] in [t.format(name="Asha") for t in phrases.P["en"]["come_closer"]]
        n_closer = manager.get(ROBOT).last_closer
        for i in range(4):  # still far: not said again within a minute
            push(cam, 90 + i)
            time.sleep(0.15)
        assert manager.get(ROBOT).last_closer == n_closer
        end(ws)
    consent(client, home, camera=False)


# ---------------------------------------------------------------- faults never stop a lesson
def test_vision_worker_down_lesson_goes_on_parent_told_once(client, home, camera):
    vclient.set_client(vclient.VisionClient(url="http://127.0.0.1:9", timeout=0.3))
    consent(client, home, camera=True, affect=True)
    with client.websocket_connect(f"/ws/mabcat/camera/cam-conv") as cam, \
            client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
        cam_connect(cam, camera)
        started, _ = open_session(ws, home)
        mode(cam, "affect")
        for i in range(4):
            push(cam, 30 + i)
            time.sleep(0.15)
        assert wait(lambda: any(f == "vision_down" for f in manager.get(ROBOT).health.faults), 4)
        assert vstate.current(manager.get(ROBOT).session_id) is None  # answers only
        send(ws, type="student_message", text="Okay", input="voice")  # the lesson carries on as always
        got = recv_until(ws, {"teach_show"})[0]
        assert got[-1]["step"] == 1
        assert wait(lambda: db_events(started["session_id"], {"CAMERA_UNAVAILABLE"}))  # written in the background
        end(ws)
    assert db_events(started["session_id"], {"CAMERA_UNAVAILABLE"}) == [("CAMERA_UNAVAILABLE", {"fault": "vision_down"})]
    notes = client.get("/api/v1/notifications", headers=home["parent"]).json()["items"]
    mine = [n for n in notes if n["kind"] == "camera_fault" and "Vision service" in n["title"]]
    assert len(mine) == 1 and "without the camera" in mine[0]["body"]
    consent(client, home, camera=False)


def test_no_camera_at_all_changes_nothing(client, home):
    """A robot with no camera connected, consent on: the lesson runs; after 30 s the parent would be told the
    camera is offline (here: the fault logic, not a 30 s wait)."""
    vclient.set_client(FakeVision())
    consent(client, home, camera=True)
    with client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="Okay", input="voice")
        assert recv_until(ws, {"teach_show"})[0][-1]["step"] == 1
        cam = manager.get(ROBOT)
        assert wait(lambda: cam.mode == "presence") and cam.paired and cam.conn is None
        cam.health.expect_since -= 31
        started, _ = cam.health.evaluate()
        assert started == ["offline"]
        end(ws)
    consent(client, home, camera=False)


# ---------------------------------------------------------------- health card, self-test, diagnostics
def test_self_test_health_card_and_diagnostics(app, home, camera):
    from fastapi.testclient import TestClient
    vclient.set_client(FakeVision())
    with TestClient(app) as client, client.websocket_connect("/ws/mabcat/camera/cam-conv") as cam:
        # one event loop for the camera's socket and the parent's request, as under uvicorn
        cam_connect(cam, camera)
        result = {}
        t = threading.Thread(target=lambda: result.update(
            client.post("/api/v1/devices/cam-conv/camera/test", headers=home["parent"]).json()))
        t.start()
        assert mode(cam, "test")["fps"] == 5
        for i in range(3):
            cam.send_text(json.dumps({"type": "frame", "data": base64.b64encode(jpeg("ok", 50 + i)).decode()}))
        t.join(10)
        assert result.get("ok") is True and len(result["frames"]) == 3, result
        assert mode(cam, "off")
        card = client.get(f"/api/v1/devices/{ROBOT}/camera", headers=home["parent"]).json()
        assert card["health"]["connected"] and card["health"]["info"]["sensor"] == "OV3660"
        assert card["health"]["test"]["ok"] is True and "state" not in card  # no learning state on the card
        assert client.get(f"/api/v1/devices/{ROBOT}/camera", headers=home["stranger"]).status_code == 404
        assert client.get("/api/v1/diagnostics/vision", headers=home["parent"]).status_code == 403
        diag = client.get("/api/v1/diagnostics/vision", headers=home["admin"]).json()
        assert diag["worker"]["health"]["ok"] and any(c["robot_id"] == ROBOT for c in diag["cameras"])
        cam.send_text(json.dumps({"type": "camera_status", "error": "0x105", "temp_c": 41}))
        cam.send_text(json.dumps({"type": "heartbeat"}))
        assert json.loads(cam.receive_text())["type"] == "heartbeat_ack"
        manager.get(ROBOT).health.evaluate()
        card = client.get(f"/api/v1/devices/cam-conv/camera", headers=home["parent"]).json()
        assert card["health"]["faults"][0]["code"] == "sensor_error" and "ribbon" in card["health"]["faults"][0]["hint"]
        cam.send_bytes(b"MC\x01\x01" + b"\0" * 8)  # a microphone frame on the camera socket
        assert json.loads(cam.receive_text())["code"] == "bad_frame"


def test_browser_webcam_for_own_robot_only(client, home):
    tok = home["parent"]["Authorization"].split()[1]
    with client.websocket_connect(f"/ws/mabcat/camera/{ROBOT}") as ws:
        ws.send_text(json.dumps({"type": "auth", "user_token": tok}))
        assert json.loads(ws.receive_text())["robot_id"] == ROBOT
    other = home["stranger"]["Authorization"].split()[1]
    with client.websocket_connect(f"/ws/mabcat/camera/{ROBOT}") as ws:
        ws.send_text(json.dumps({"type": "auth", "user_token": other}))
        assert json.loads(ws.receive_text())["code"] == "auth_failed"


# ---------------------------------------------------------------- fingers, notebook, show and tell, games, light
def hand_labels(n, wrist=(0.5, 0.5)):
    return {"faces": 1, "face_box": [0.4, 0.3, 0.6, 0.6], "hands": 1, "hands_up": False, "fingers": n,
            "gesture": None, "hand_shapes": [{"fingers": n, "gesture": None, "wrist": list(wrist)}]}


def keep_pushing(cam, stop, seed=100, every=0.25):
    def go():
        i = 0
        while not stop.is_set():
            try:
                push(cam, seed + i)
            except Exception:  # noqa: BLE001 - the socket closed at the end of the test
                return
            i += 1
            time.sleep(every)
    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t


def test_fingers_held_up_answer_the_board_problem(client, home, camera):
    fake = FakeVision({"faces": 1, "face_box": [0.4, 0.3, 0.6, 0.6]})
    vclient.set_client(fake)
    consent(client, home, camera=True)
    stop = threading.Event()
    with client.websocket_connect("/ws/mabcat/camera/cam-conv") as cam, \
            client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
        cam_connect(cam, camera)
        open_session(ws, home)
        assert mode(cam, "presence")["fps"] == 3
        send(ws, type="student_message", text="What is 3 + 4?")
        recv_until(ws, {"board_show"})
        fake.labels = hand_labels(7)  # seven fingers held up, still
        keep_pushing(cam, stop)
        try:
            res = recv_until(ws, {"board_result"})[0][-1]
        finally:
            stop.set()
        assert res["status"] == "correct" and res["read"] == "7"
        end(ws)
    consent(client, home, camera=False)


def _page_jpeg(n):
    import io
    from PIL import Image
    from mabixai.tests.test_camera_interact import page
    buf = io.BytesIO()
    Image.fromarray(page(n, seed=n)).save(buf, "JPEG", quality=85)
    return buf.getvalue()


def test_check_my_notebook_reads_the_page_as_the_answer(client, home, camera, monkeypatch):
    from mabixai.backend.api import camera as camera_api
    monkeypatch.setattr(camera_api, "NOTEBOOK_WAIT_S", 0.0)
    shots = []

    async def one_picture(robot_id, timeout=4.0, wide=False):
        shots.append(wide)
        return _page_jpeg(12)
    monkeypatch.setattr(manager, "snapshot", one_picture)
    vclient.set_client(FakeVision({"faces": 1, "face_box": [0.4, 0.3, 0.6, 0.6]}))
    consent(client, home, camera=True)
    with client.websocket_connect("/ws/mabcat/camera/cam-conv") as cam, \
            client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
        cam_connect(cam, camera)
        open_session(ws, home)
        mode(cam, "presence")
        send(ws, type="student_message", text="What is 7 + 5?")
        recv_until(ws, {"board_show"})
        send(ws, type="student_message", text="check my notebook")
        said_for(ws, "notebook_hold")
        res = recv_until(ws, {"board_result"})[0][-1]
        assert res["status"] == "correct" and res["read"] == "12" and shots == [True]
        end(ws)
    consent(client, home, camera=False)


def test_notebook_and_games_need_the_camera(client, home):
    consent(client, home, camera=False)
    with client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="check my notebook")
        from mabixai.backend.conversation import phrases
        assert phrases.P["en"]["camera_needed"] in [g.get("text") for g in until_said(ws)]
        end(ws)


def test_show_and_tell_names_the_thing(client, home, camera, monkeypatch):
    from mabixai.backend.api import camera as camera_api
    monkeypatch.setattr(camera_api, "SHOW_WAIT_S", 0.0)

    async def one_picture(robot_id, timeout=4.0, wide=False):
        return jpeg("ok", 7)
    monkeypatch.setattr(manager, "snapshot", one_picture)
    fake = FakeVision({"faces": 1, "face_box": [0.4, 0.3, 0.6, 0.6]})
    fake.objects = lambda data: [{"name": "Band Aid", "score": 0.95, "source": "classifier"},
                                 {"name": "Granny Smith", "score": 0.81, "source": "classifier"}]
    vclient.set_client(fake)
    consent(client, home, camera=True)
    with client.websocket_connect("/ws/mabcat/camera/cam-conv") as cam, \
            client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
        cam_connect(cam, camera)
        open_session(ws, home)
        mode(cam, "presence")
        send(ws, type="student_message", text="what is this?")
        said_for(ws, "show_hold")
        assert said_for(ws, "show_is")["text"] == "That is an apple!"
        end(ws)
    consent(client, home, camera=False)


def finished_lesson(session_id):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import TeachingSession
    from mabixai.backend.teaching import stages
    with session_scope() as db:
        s = db.get(TeachingSession, session_id)
        s.state = {**(s.state or {}), "stage": stages.LESSON_COMPLETED}


def test_colour_game_by_voice_then_found_and_stopped(client, home, camera, monkeypatch):
    from mabixai.backend.vision import interact
    monkeypatch.setattr(interact, "GAME_GRACE_S", 0.0)
    fake = FakeVision({"faces": 1, "face_box": [0.4, 0.3, 0.6, 0.6]})
    vclient.set_client(fake)
    consent(client, home, camera=True)
    stop = threading.Event()
    with client.websocket_connect("/ws/mabcat/camera/cam-conv") as cam, \
            client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
        cam_connect(cam, camera)
        started, _ = open_session(ws, home)
        mode(cam, "presence")
        send(ws, type="student_message", text="let's play a colour game")  # a syllabus is assigned: lesson first
        from mabixai.backend.conversation import phrases
        assert phrases.P["en"]["game_after_lesson"] in [g.get("text") for g in until_said(ws)]
        assert manager.get(ROBOT).interact.game is None
        finished_lesson(started["session_id"])  # today's lesson done: free time
        send(ws, type="student_message", text="let's play a colour game")
        said_for(ws, "game_colour_start")
        target = manager.get(ROBOT).interact.game["targets"][0]
        fake.labels = {"faces": 1, "colours": {target: 0.4}}
        keep_pushing(cam, stop)
        try:
            yes = said_for(ws, "game_colour_yes")
        finally:
            stop.set()
        assert target in yes["text"] and "presence+game" in fake.calls
        send(ws, type="student_message", text="stop")
        said_for(ws, "game_stop")
        assert manager.get(ROBOT).interact.game is None
        end(ws)
    consent(client, home, camera=False)


def test_too_dark_asks_for_the_light(client, home, camera, monkeypatch):
    from mabixai.backend.vision import health as vhealth
    monkeypatch.setattr(vhealth, "LIGHT_S", 0.3)
    vclient.set_client(FakeVision())
    consent(client, home, camera=True)
    with client.websocket_connect("/ws/mabcat/camera/cam-conv") as cam, \
            client.websocket_connect(f"/ws/mabcat/{ROBOT}") as ws:
        cam_connect(cam, camera)
        open_session(ws, home)
        mode(cam, "presence")
        for i in range(8):
            cam.send_bytes(protocol.pack(protocol.KIND_IMAGE, 1, 300 + i, jpeg("dark", i)))
            time.sleep(0.2)
        from mabixai.backend.conversation import phrases
        assert said_for(ws, "too_dark")["text"] == phrases.P["en"]["too_dark"]
        end(ws)
    consent(client, home, camera=False)
