"""Camera vision, unit level: picture quality, the worker circuit breaker, camera faults and the self-test, the
learning state, the worker's cue functions, a pull source, and the teacher's gentler help.

Real: Pillow, the fault logic with a fake clock, an HTTP server on 127.0.0.1 standing in for the HiWonder camera.
No MediaPipe here (it runs in the vision worker's own venv; see test notes in docs/mabcat/VISION.md)."""
import asyncio
import io
import random
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from PIL import Image, ImageFilter

from mabixai.backend.vision import client as vclient
from mabixai.backend.vision import health as vhealth
from mabixai.backend.vision import manager, quality
from mabixai.backend.vision import state as vstate
from mabixai.vision_worker import cues


def jpeg(kind="ok", seed=0, size=(320, 240)):
    rnd = random.Random(seed)
    img = Image.new("L", size)
    base = {"ok": 120, "dark": 8, "bright": 250, "blurry": 120}[kind]
    spread = {"ok": 90, "dark": 4, "bright": 4, "blurry": 90}[kind]
    img.putdata([max(0, min(255, base + rnd.randint(-spread, spread))) for _ in range(size[0] * size[1])])
    if kind == "blurry":
        img = img.filter(ImageFilter.GaussianBlur(8))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=80)
    return buf.getvalue()


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- quality
def test_quality_finds_dark_bright_blurry_and_broken_pictures():
    ok = quality.measure(jpeg("ok"))
    assert ok["ok"] and ok["issue"] is None and ok["width"] == 320 and 90 < ok["brightness"] < 150
    assert quality.measure(jpeg("dark"))["issue"] == "dark"
    assert quality.measure(jpeg("bright"))["issue"] == "overexposed"
    assert quality.measure(jpeg("blurry"))["issue"] == "blurry"
    assert quality.measure(b"not a jpeg")["ok"] is False
    assert quality.measure(b"")["issue"] == "empty"
    assert quality.measure(jpeg("ok", 1)[:300])["ok"] is False  # cut off in the middle
    assert quality.measure(jpeg("ok", 1))["digest"] != quality.measure(jpeg("ok", 2))["digest"]


# ---------------------------------------------------------------- breaker
def test_breaker_opens_after_three_failures_and_tries_one_frame_after_a_minute():
    clk = Clock()
    b = vclient.Breaker(clock=clk)
    for _ in range(3):
        assert b.allow()
        b.failure()
    assert b.state == "open" and not b.allow()
    clk.t += 61
    assert b.state == "half_open" and b.allow() and not b.allow()  # one trial frame only
    b.failure()
    assert b.state == "open"
    clk.t += 61
    assert b.allow()
    b.success()
    assert b.state == "closed" and b.allow()


def test_client_gives_none_quickly_when_the_worker_is_down():
    c = vclient.VisionClient(url="http://127.0.0.1:9", timeout=0.5)
    for _ in range(3):
        assert c.analyze(jpeg(), "affect") is None
    assert c.down and c.last_error
    assert c.analyze(jpeg(), "affect") is None  # breaker open: not even tried
    assert c.health()["ok"] is False


# ---------------------------------------------------------------- faults
def frame(h, clk, kind="ok", seed=None):
    q = quality.measure(jpeg(kind, seed if seed is not None else int(clk.t * 10)))
    h.frame(q)
    return q


def test_faults_need_time_and_clear_by_themselves():
    clk = Clock()
    h = vhealth.CameraHealth(clock=clk)
    h.expecting(True)
    assert h.evaluate() == ([], [])
    clk.t += 31
    assert h.evaluate()[0] == ["offline"]  # paired, lesson on, never connected
    h.hello({"firmware": "1.0", "sensor": "OV3660"})
    for _ in range(3):
        clk.t += 1
        frame(h, clk)
    started, cleared = h.evaluate()
    assert cleared == ["offline"] and h.usable
    for _ in range(4):
        clk.t += 1
        frame(h, clk, "dark")
    assert h.evaluate()[0] == []  # dark for 3 s: not yet
    for _ in range(3):
        clk.t += 1
        frame(h, clk, "dark")
    assert "dark" in h.evaluate()[0] and not h.usable
    clk.t += 1
    frame(h, clk)
    assert "dark" in h.evaluate()[1]
    same = jpeg("ok", 42)
    for _ in range(7):
        clk.t += 1
        h.frame(quality.measure(same))
    assert "frozen" in h.evaluate()[0]
    rep = h.report()
    assert rep["faults"][0]["code"] == "frozen" and "unplug" in rep["faults"][0]["hint"]


def test_sensor_capture_power_heat_and_no_frames():
    clk = Clock()
    h = vhealth.CameraHealth(clock=clk)
    h.hello({"reset_reason": "brownout"})
    h.status({"error": "0x105", "capture_fail": 9, "temp_c": 80})
    started, _ = h.evaluate()
    assert {"sensor_error", "capture_error", "power", "hot"} <= set(started)
    h.status({})
    h.expecting(True)
    clk.t += 11
    assert "offline" in h.evaluate()[0]  # connected, asked for pictures, none for 10 s
    h.disconnected()
    assert h.evaluate(paired=False)[1]  # no camera installed: nothing to report
    assert not h.faults


def test_slow_pictures_and_vision_worker_down():
    clk = Clock()
    h = vhealth.CameraHealth(clock=clk)
    h.hello({})
    h.expecting(True)
    for _ in range(16):  # 1 picture every 3 s when 12 were asked for
        clk.t += 3
        frame(h, clk)
    started, _ = h.evaluate(target_fps=12, worker_down=True)
    assert "slow" in started and "vision_down" in started


def test_self_test_result():
    assert vhealth.self_test([])["fault"] == "offline"
    q = [quality.measure(jpeg("ok", i)) for i in range(3)]
    assert vhealth.self_test(q)["ok"] is True
    assert vhealth.self_test([quality.measure(jpeg("dark", i)) for i in range(3)])["fault"] == "dark"
    assert vhealth.self_test([quality.measure(jpeg("ok", 5))] * 3)["fault"] == "frozen"
    assert vhealth.self_test([quality.measure(b"x")] * 3)["fault"] == "capture_error"


# ---------------------------------------------------------------- learning state
FACE = {"faces": 1, "looking": "screen", "cues": {}}


def test_state_needs_answers_as_well_as_a_face():
    sid, t = "ses_state1", 100.0
    upset = {"faces": 1, "looking": "screen", "cues": {"upset": 0.6, "puzzled": 0.5}}
    assert vstate.update(sid, upset, struggles=0, now=t) == "engaged"  # a face alone never decides
    assert vstate.update(sid, upset, struggles=2, now=t + 1) == "engaged"  # once: not yet (hysteresis)
    assert vstate.update(sid, upset, struggles=2, now=t + 2) == "frustrated"
    assert vstate.current(sid, now=t + 3) == "frustrated"
    assert vstate.current(sid, now=t + 13) is None  # no fresh reading: teach from the answers alone
    vstate.stale(sid)
    assert vstate.current(sid, now=t + 2) is None
    vstate.forget(sid)


def test_state_away_distracted_writing_and_presence_only():
    sid, t = "ses_state2", 0.0
    assert vstate.update(sid, FACE, now=t) == "engaged"
    for i in range(1, 12):
        st = vstate.update(sid, {"faces": 0}, now=t + i)
    assert st == "away"
    vstate.update(sid, FACE, now=20)
    assert vstate.update(sid, FACE, now=21) == "engaged"
    away = {"faces": 1, "looking": "away", "cues": {}}
    for i in range(22, 34):
        st = vstate.update(sid, away, now=i)
    assert st == "distracted"
    w = {"faces": 1, "looking": "down", "writing": True, "cues": {}}
    for i in range(34, 46):
        st = vstate.update(sid, w, now=i)
    assert st == "writing"
    vstate.forget(sid)
    assert vstate.update("ses_state3", {**FACE, "cues": {"upset": 0.9}}, struggles=5, affect=False, now=0) == "present"
    vstate.forget("ses_state3")


# ---------------------------------------------------------------- worker cue functions
def face_pts(yaw=0.0, pitch=0.5):
    pts = [(0.5, 0.5)] * 478
    pts = list(pts)
    pts[cues.EYE_L], pts[cues.EYE_R] = (0.4, 0.4), (0.6, 0.4)
    pts[cues.FOREHEAD], pts[cues.CHIN] = (0.5, 0.2), (0.5, 0.8)
    pts[cues.NOSE] = (0.5 + yaw * 0.2, 0.2 + pitch * 0.6)
    return pts


def test_cue_functions():
    assert cues.head_direction(face_pts()) == "screen"
    assert cues.head_direction(face_pts(yaw=0.4)) == "away"
    assert cues.head_direction(face_pts(pitch=0.75)) == "down"
    assert cues.head_direction([]) is None
    c = cues.expression_cues({"mouthSmileLeft": 0.9, "mouthSmileRight": 0.9})
    assert c["smile"] == 0.9 and c["upset"] < 0.1
    c = cues.expression_cues({"browDownLeft": 0.7, "browDownRight": 0.7, "mouthPressLeft": 0.5, "mouthPressRight": 0.5})
    assert c["puzzled"] >= vstate.PUZZLED and c["smile"] == 0
    c = cues.expression_cues({"mouthFrownLeft": 0.4, "mouthFrownRight": 0.4, "browDownLeft": 0.4, "browDownRight": 0.4})
    assert c["upset"] >= vstate.UPSET
    hand_up = [(0.5, 0.3)] + [(0.5, 0.25)] * 20
    hand_low = [(0.5, 0.8)] + [(0.5, 0.75)] * 20
    assert cues.hands_summary([hand_up], chin_y=0.5) == (1, True, False)
    assert cues.hands_summary([hand_low], chin_y=0.5) == (1, False, True)
    out = cues.labels([face_pts(pitch=0.75)], {}, [hand_low], "affect")
    assert out["faces"] == 1 and out["looking"] == "down" and out["writing"] is True
    pres = cues.labels([face_pts()], {"mouthSmileLeft": 1}, [], "presence")
    assert set(pres) - {"hands", "hands_up", "fingers", "gesture", "hand_shapes"} == {"faces", "face_box"}
    assert "cues" not in pres and "looking" not in pres  # presence: a face, its size, hands; no expression cues
    assert "cues" not in cues.labels([face_pts()], {}, [hand_up], "sign")  # signs without the cues consent


# ---------------------------------------------------------------- pull source (the HiWonder /capture URL)
class _Cam(BaseHTTPRequestHandler):
    n = 0

    def do_GET(self):  # noqa: N802
        _Cam.n += 1
        body = jpeg("ok", _Cam.n)
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def test_pull_source_self_test_and_pull_url_setting(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), _Cam)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/capture"
    monkeypatch.setenv("MABCAT_CAMERA_PULL", f"robot-a={url}, robot-b=http://x/capture")
    assert manager.pull_url("robot-a") == url and manager.pull_url("robot-c") is None
    monkeypatch.setenv("MABCAT_CAMERA_PULL", url)
    assert manager.pull_url("anything") == url
    manager.reset()
    try:
        cam = manager.get("robot-pull")
        assert cam.pull == url and cam.paired
        res = asyncio.run(manager.self_test("robot-pull"))
        assert res["ok"] is True and len(res["frames"]) == 3 and cam.health.test is res
        cam.pull = "http://127.0.0.1:9/capture"
        assert asyncio.run(manager.self_test("robot-pull"))["fault"] == "offline"
    finally:
        srv.shutdown()
        manager.reset()


# ---------------------------------------------------------------- the teacher: gentler help, never said
class _Stub:
    SCAFFOLD = ("hint", "example", "guided", "explain", "together")
    FUN_HELP = ("hint", "guided", "together")

    def __init__(self, affect):
        self.state, self.affect = {}, affect

    def _affect(self):
        return self.affect

    def _rough_example(self, q):
        return None

    def _walk_plan(self, q):
        return ["step"]

    def _guided_lines(self, q):
        return ["line"]


@pytest.mark.parametrize("affect,first", [(None, "hint"), ("engaged", "hint"), ("confused", "guided"),
                                          ("frustrated", "guided")])
def test_confused_or_frustrated_skips_the_bare_hint(affect, first):
    from mabixai.backend.teaching.teacher import TeacherEngine
    assert TeacherEngine._pick_help(_Stub(affect), {"question": "2+3?"})[0] == first
