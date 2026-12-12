"""One Camera per robot: where its pictures come from, what it is asked to look for, and what Mab Cat does.

Frame sources (any of them; the first that gives pictures is used):
  * a camera module paired with the robot, pushing JPEGs on /ws/mabcat/camera/{camera_id} (api/camera.py)
  * the browser's webcam in the teaching console, on /ws/mabcat/camera/{robot_id} with the parent's sign-in
  * development only: MABCAT_CAMERA_PULL="robot_id=http://192.168.5.1/capture" (or just the URL, for every
    robot): the server fetches a picture each second from a camera on the home network (HiWonder factory firmware)

Modes (sent to the camera as camera_mode): off, presence (1 fps: is the child there), affect (1 fps: attention and
expression cues), sign (12 fps: hands, and an expression reading every 12th frame), test (self-test).
The mode follows the parent's consents; nothing is looked at outside a lesson.

Teaching never waits for anything here. Every call from the teaching socket is wrapped so an error in the camera
code cannot break a lesson (see api/camera.py: hooks)."""
import asyncio
import datetime
import logging
import os
import time

from . import client as vclient
from . import health as vhealth
from . import quality
from . import state as vstate

log = logging.getLogger("mabcat.vision")

FPS = {"off": 0, "presence": 1, "affect": 1, "sign": 12, "test": 5}
SIGN_HOLD_S = 20.0      # back from sign mode this long after the hands go down
HANDS_UP_S = 1.0        # hands raised this long switch to sign mode
NUDGE_EVERY_S = float(os.environ.get("MABCAT_NUDGE_EVERY_S", "60"))       # "{name}, please concentrate" at most this often
DISTRACTED_S = float(os.environ.get("MABCAT_DISTRACTED_S", "10"))         # looking away / doing something else this long
FAR_FACE_W = float(os.environ.get("MABCAT_FAR_FACE_W", "0.08"))           # face narrower than this share of the picture: too far
FAR_S = float(os.environ.get("MABCAT_FAR_S", "4"))                        # ... for this long
CLOSER_EVERY_S = float(os.environ.get("MABCAT_CLOSER_EVERY_S", "60"))     # "{name}, please come closer" at most this often
# MABCAT_VISION_DEBUG=1: one terminal line per reading (no picture, nothing stored), to check the camera at home
DEBUG = os.environ.get("MABCAT_VISION_DEBUG", "") not in ("", "0", "false", "no")
STRUGGLE_WINDOW_S = 120
TICK_S = 1.0
BLOCKING = {"offline", "sensor_error", "capture_error", "dark", "overexposed", "frozen", "blurry", "vision_down"}

_reactor = None  # async fn(robot_id, event, data): "say" {"key"}, "status" {...}; set by api/camera.py
cameras = {}


def set_reactor(fn):
    global _reactor
    _reactor = fn


async def _react(robot_id, event, data):
    if _reactor is None:
        return
    try:
        await _reactor(robot_id, event, data)
    except Exception:  # noqa: BLE001 - a reaction must never break the camera loop or the lesson
        log.exception("camera reaction failed")


def pull_url(robot_id):
    raw = os.environ.get("MABCAT_CAMERA_PULL", "").strip()
    if not raw:
        return None
    for part in raw.split(","):
        part = part.strip()
        if "=" in part.split("://")[0]:
            rid, url = part.split("=", 1)
            if rid.strip() == robot_id:
                return url.strip()
        elif part.startswith("http"):
            return part
    return None


class Camera:
    def __init__(self, robot_id):
        self.robot_id = robot_id
        self.health = vhealth.CameraHealth()
        self.conn = None              # the camera's websocket connection (send(dict))
        self.pull = pull_url(robot_id)
        self.pull_fails = 0
        self.paired = bool(self.pull)  # a camera is registered / configured for this robot
        self.session_id = self.student_id = self.owner_id = None
        self.consents = {}
        self.sign_pref = "none"
        self.mode = "off"
        self.busy = False
        self.frame_n = 0
        self.hands_up_since = None
        self.sign_until = 0.0
        self.away = False
        self.last_nudge = 0.0
        self.far_since = None
        self.last_closer = -1e9
        self.told = set()
        self.struggle_cache = (0.0, 0)
        self.task = None
        self.waiters = []
        self.testing = False
        self.dropped = 0
        self.analysed = 0
        self.last_labels = None

    # ---- mode -----------------------------------------------------------------------------------------------
    def desired_mode(self, now=None):
        now = time.monotonic() if now is None else now
        if self.testing:
            return "test"
        if not self.session_id or not self.consents.get("camera"):
            return "off"
        if self.consents.get("sign") and (self.sign_pref in ("isl", "asl") or now < self.sign_until):
            return "sign"
        return "affect" if self.consents.get("affect") else "presence"

    async def apply_mode(self):
        m = self.desired_mode()
        if m != self.mode:
            self.mode = m
            await self.send_mode()

    async def send_mode(self):
        if self.conn is not None:
            try:
                await self.conn.send({"type": "camera_mode", "mode": self.mode, "fps": FPS[self.mode],
                                      "max_width": 640 if self.mode == "test" else 320})
            except Exception:  # noqa: BLE001
                pass

    # ---- report ---------------------------------------------------------------------------------------------
    def report(self):
        cl = vclient.get()
        return {"robot_id": self.robot_id, "paired": self.paired,
                "source": "camera" if self.conn is not None else "pull" if self.pull else None,
                "mode": self.mode, "session_id": self.session_id,
                "consents": {k: bool(self.consents.get(k)) for k in ("camera", "affect", "sign")},
                "sign_language": self.sign_pref, "health": self.health.report(),
                "state": vstate.snapshot(self.session_id) if self.session_id else None,
                "worker": cl.info(), "frames": {"analysed": self.analysed, "dropped": self.dropped}}


def get(robot_id):
    cam = cameras.get(robot_id)
    if cam is None:
        cam = cameras[robot_id] = Camera(robot_id)
    return cam


# ---- database helpers (run in a thread) -------------------------------------------------------------------------
def _load(robot_id, session_id, student_id):
    from ..db import session_scope
    from ..models import Device, Student
    from ..teaching import accessibility
    from sqlalchemy import select
    with session_scope() as db:
        st = db.get(Student, student_id) if student_id else None
        robot = db.get(Device, robot_id)
        paired = db.scalar(select(Device.id).where(Device.paired_device_id == robot_id, Device.enabled.is_(True)))
        consents = {"camera": bool(st and st.consent_learning and st.consent_camera),
                    "affect": bool(st and st.consent_camera and st.consent_affect),
                    "sign": bool(st and st.consent_camera and st.consent_sign)}
        sign = accessibility.effective(st).get("sign_language", "none") if st else "none"
        return {"consents": consents, "sign": sign, "owner": robot.owner_id if robot else None,
                "paired": bool(paired)}


def _struggles(session_id):
    """Wrong answers and "I don't know"s in the last two minutes of this lesson."""
    from sqlalchemy import select
    from ..db import session_scope, utcnow
    from ..models import TeachingEvent
    since = utcnow() - datetime.timedelta(seconds=STRUGGLE_WINDOW_S)
    with session_scope() as db:
        rows = db.execute(select(TeachingEvent.event_type, TeachingEvent.data).where(
            TeachingEvent.session_id == session_id, TeachingEvent.created_at >= since,
            TeachingEvent.event_type.in_(("ANSWER_INCORRECT", "STUDENT_RESPONDED")))).all()
    return sum(1 for t, d in rows if t == "ANSWER_INCORRECT" or (d or {}).get("dont_know"))


def _event(session_id, event_type, **data):
    from ..db import session_scope
    from ..history import log as hlog
    from ..models import TeachingSession
    with session_scope() as db:
        s = db.get(TeachingSession, session_id)
        if s:
            hlog.event(db, s, event_type, (s.state or {}).get("node_id"), **data)


def _notify_fault(owner_id, robot_id, code):
    """One notification a day per fault per robot."""
    from sqlalchemy import select
    from ..db import session_scope, utcnow
    from ..events import notify
    from ..models import Notification
    title = f"Mab Cat camera: {vhealth.FAULTS[code][0]}"
    today = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    with session_scope() as db:
        seen = db.scalar(select(Notification.id).where(Notification.user_id == owner_id,
                                                       Notification.kind == "camera_fault",
                                                       Notification.title == title,
                                                       Notification.created_at >= today))
        if not seen:
            notify(db, [owner_id], "camera_fault", title,
                   f"{robot_id}: {vhealth.FAULTS[code][1]} Lessons go on without the camera.",
                   f"/portal#camera-{robot_id}")


async def _db(fn, *args, **kw):
    try:
        return await asyncio.to_thread(fn, *args, **kw)
    except Exception:  # noqa: BLE001
        log.exception("camera db helper %s failed", getattr(fn, "__name__", fn))
        return None


# ---- the lesson -------------------------------------------------------------------------------------------------
async def session_started(robot_id, session_id, student_id):
    cam = get(robot_id)
    info = await _db(_load, robot_id, session_id, student_id) or {}
    cam.session_id, cam.student_id = session_id, student_id
    cam.owner_id = info.get("owner")
    cam.consents = info.get("consents") or {}
    cam.sign_pref = info.get("sign") or "none"
    cam.paired = bool(info.get("paired") or cam.pull or cam.conn is not None)
    cam.told, cam.away, cam.last_nudge, cam.sign_until = set(), False, -1e9, 0.0
    cam.far_since, cam.last_closer = None, -1e9
    cam.health.faults.clear()
    await cam.apply_mode()
    cam.health.expecting(cam.mode != "off")
    if cam.mode != "off" and (cam.task is None or cam.task.done()):  # nothing to watch without consent
        cam.task = asyncio.create_task(_loop(cam))
    return cam


async def session_ended(robot_id):
    cam = cameras.get(robot_id)
    if not cam:
        return
    sid = cam.session_id
    cam.session_id = None
    cam.health.expecting(False)
    await cam.apply_mode()
    if cam.task is not None:
        cam.task.cancel()
        cam.task = None
    if sid:
        vstate.forget(sid)


async def _loop(cam):
    while cam.session_id:
        try:
            await tick(cam)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("camera loop")
        await asyncio.sleep(TICK_S)


def _grab(url):
    import requests
    r = requests.get(url, timeout=1.5)
    r.raise_for_status()
    return r.content


async def tick(cam):
    """Once a second during a lesson: fetch a picture (pull source), work out the faults, react to them."""
    if cam.pull and cam.mode not in ("off",) and cam.conn is None:
        try:
            jpeg = await asyncio.to_thread(_grab, cam.pull)
            if not cam.health.connected:
                cam.health.hello({"board": "pull", "firmware": "http"})
            cam.pull_fails = 0
            await on_frame(cam.robot_id, jpeg)
        except Exception:  # noqa: BLE001
            cam.pull_fails += 1
            if cam.pull_fails >= 3:
                cam.health.disconnected()
    await cam.apply_mode()
    cam.health.expecting(cam.mode != "off")
    worker_down = vclient.get().down and cam.mode in ("affect", "sign", "presence")
    started, cleared = cam.health.evaluate(FPS.get(cam.mode, 1), worker_down=worker_down, paired=cam.paired)
    for code in started:
        await fault_started(cam, code)
    if started or cleared:
        await _react(cam.robot_id, "status", cam.report())


async def fault_started(cam, code):
    log.warning("camera %s fault: %s", cam.robot_id, code)
    if cam.owner_id:
        await _db(_notify_fault, cam.owner_id, cam.robot_id, code)
    if code not in BLOCKING or not cam.session_id:
        return
    vstate.stale(cam.session_id)  # the teacher stops using camera readings now: answers only
    if "unavailable" not in cam.told:
        cam.told.add("unavailable")
        await _db(_event, cam.session_id, "CAMERA_UNAVAILABLE", fault=code)
    if cam.mode == "sign" and "cant_see_signs" not in cam.told:
        cam.told.add("cant_see_signs")
        await _react(cam.robot_id, "say", {"key": "cant_see_signs"})


# ---- pictures ---------------------------------------------------------------------------------------------------
async def on_frame(robot_id, jpeg):
    """A picture from any source. Returns what happened to it (for tests and the camera's own counters)."""
    cam = get(robot_id)
    if cam.mode == "off" and not cam.testing:
        cam.dropped += 1
        return "off"  # nothing is looked at outside a lesson or without consent
    q = await asyncio.to_thread(quality.measure, jpeg)
    cam.health.frame(q)
    for w in list(cam.waiters):  # a self-test waiting for pictures (it may run on another event loop)
        if not w.done():
            w.get_loop().call_soon_threadsafe(lambda w=w: w.done() or w.set_result(q))
    if cam.testing or cam.mode == "test":
        return "test"
    if not q.get("ok") or q.get("issue") in ("dark", "overexposed"):
        return q.get("issue") or "bad"
    if cam.busy:
        cam.dropped += 1
        return "busy"  # the worker is still on the last one: this one is dropped, never queued
    cam.frame_n += 1
    wmode = cam.mode
    if cam.mode == "sign" and cam.consents.get("affect") and cam.frame_n % 12 == 0:
        wmode = "sign+affect"
    cam.busy = True
    try:
        labels = await asyncio.to_thread(vclient.get().analyze, jpeg, wmode)
    finally:
        cam.busy = False
    if labels is None or not cam.session_id:
        return "no_labels"
    cam.analysed += 1
    cam.last_labels = {k: labels.get(k) for k in ("faces", "looking", "hands", "hands_up", "writing")}
    await after_labels(cam, labels)
    return "analysed"


async def after_labels(cam, labels, now=None):
    now = time.monotonic() if now is None else now
    struggles = 0
    if cam.consents.get("affect"):
        t, n = cam.struggle_cache
        if now - t > 3:
            n = await _db(_struggles, cam.session_id) or 0
            cam.struggle_cache = (now, n)
        struggles = n
    before = vstate.current(cam.session_id, now)
    after = vstate.update(cam.session_id, labels, struggles, affect=bool(cam.consents.get("affect")), now=now)
    # hands raised for a second: sign mode (with consent), back 20 s after the hands go down
    if cam.consents.get("sign"):
        if labels.get("hands_up") or (cam.mode == "sign" and (labels.get("hands") or 0) > 0):
            cam.hands_up_since = cam.hands_up_since or now
            if now - cam.hands_up_since >= HANDS_UP_S or cam.mode == "sign":
                cam.sign_until = now + SIGN_HOLD_S
        else:
            cam.hands_up_since = None
        await cam.apply_mode()
    if DEBUG:
        cues = labels.get("cues") or {}
        box = labels.get("face_box") or []
        log.info("vision %s mode=%s faces=%s looking=%s writing=%s puzzled=%.2f upset=%.2f face_w=%s wrong_answers=%s -> %s",
                 cam.robot_id, cam.mode, labels.get("faces"), labels.get("looking"), bool(labels.get("writing")),
                 float(cues.get("puzzled") or 0), float(cues.get("upset") or 0),
                 round(box[2], 2) if len(box) > 2 else "-", struggles, after)
    await reactions(cam, before, after, now)
    await distance(cam, labels, now)
    if before != after:
        await _react(cam.robot_id, "status", cam.report())


async def _closer(cam, now):
    if now - cam.last_closer >= CLOSER_EVERY_S:
        cam.last_closer = now
        await _react(cam.robot_id, "say", {"key": "come_closer"})


async def distance(cam, labels, now):
    """Too far from the camera: the face is small in the picture for FAR_S seconds."""
    box = labels.get("face_box") if (labels.get("faces") or 0) > 0 else None
    if box and len(box) == 4 and (box[2] - box[0]) < FAR_FACE_W:
        cam.far_since = cam.far_since if cam.far_since is not None else now
        if now - cam.far_since >= FAR_S:
            await _closer(cam, now)
    else:
        cam.far_since = None


async def reactions(cam, before, after, now):
    """What Mab Cat does about the state. She asks the child, by name, to concentrate or to come closer; she
    never says what she read from the face ("you look sad" is never said)."""
    if after == "away" and not cam.away:
        cam.away = True
        await _db(_event, cam.session_id, "SESSION_PAUSED", reason="child_away")
        await _closer(cam, now)  # out of the picture: "{name}, please come a little closer so I can see you!"
    elif cam.away and after not in (None, "away"):
        cam.away = False
        await _db(_event, cam.session_id, "SESSION_RESUMED", reason="child_back")
        await _react(cam.robot_id, "say", {"key": "welcome_back"})
    elif after == "distracted":
        snap = vstate.snapshot(cam.session_id, now) or {}
        if (snap.get("for_s") or 0) >= DISTRACTED_S and now - cam.last_nudge >= NUDGE_EVERY_S:
            cam.last_nudge = now  # looking away or doing something else, during the lesson or a question
            await _react(cam.robot_id, "say", {"key": "concentrate"})


# ---- the camera's own connection --------------------------------------------------------------------------------
async def camera_connected(robot_id, conn, hello=None):
    cam = get(robot_id)
    cam.conn = conn
    cam.paired = True
    cam.health.hello(hello or {})
    await cam.send_mode()
    return cam


async def camera_disconnected(robot_id, conn):
    cam = cameras.get(robot_id)
    if cam and cam.conn is conn:
        cam.conn = None
        cam.health.disconnected()


async def self_test(robot_id, frames=3, timeout=5.0):
    """Three pictures, checked for darkness, blur, a frozen picture or none at all. Never analysed."""
    cam = get(robot_id)
    qs = []
    if cam.conn is None and cam.pull:
        for _ in range(frames):
            try:
                jpeg = await asyncio.to_thread(_grab, cam.pull)
                qs.append(await asyncio.to_thread(quality.measure, jpeg))
            except Exception:  # noqa: BLE001
                break
            await asyncio.sleep(0.3)
    elif cam.conn is not None:
        loop = asyncio.get_running_loop()
        cam.testing = True
        prev = cam.mode
        cam.mode = "test"
        await cam.send_mode()
        try:
            deadline = loop.time() + timeout
            while len(qs) < frames and loop.time() < deadline:
                fut = loop.create_future()
                cam.waiters.append(fut)
                try:
                    qs.append(await asyncio.wait_for(fut, deadline - loop.time()))
                except asyncio.TimeoutError:
                    break
                finally:
                    cam.waiters.remove(fut)
        finally:
            cam.testing = False
            cam.mode = prev
            await cam.apply_mode()
            await cam.send_mode()
    res = vhealth.self_test(qs)
    res["at"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    cam.health.test = res
    return res


def reset():  # tests
    for cam in cameras.values():
        if cam.task is not None:
            cam.task.cancel()
    cameras.clear()
