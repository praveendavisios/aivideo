"""Camera: the camera module's websocket, the parent's health card and self-test, and the vision diagnostics.

/ws/mabcat/camera/{device_id}
  first message {"type": "auth", "token": "<camera device token>"}   a camera registered with kind "camera"
             or {"type": "auth", "user_token": "<sign-in token>"}     the console's webcam, for the user's own robot
  then       {"type": "camera_hello", "firmware", "sensor", "reset_reason", "board"}
             {"type": "camera_status", "rssi", "temp_c", "capture_fail", "error", "fps"}
             {"type": "heartbeat"}
             binary MC frames, kind 3 (protocol.KIND_IMAGE): one JPEG each (or {"type": "frame", "data": "<b64>"})
  server     {"type": "connected", "robot_id"}, {"type": "camera_mode", "mode", "fps", "max_width"}

Pictures are measured and analysed in memory and dropped; none is stored. See docs/mabcat/VISION.md."""
import asyncio
import base64
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect

from ..db import session_scope, utcnow
from ..models import Device, User
from ..security import audit, authenticate_device, current_user, user_from_token
from ..vision import client as vclient
from ..vision import manager
from . import protocol

log = logging.getLogger("mabcat.camera")
router = APIRouter()
AUTH_TIMEOUT = 10
IDLE_TIMEOUT = 90
MAX_FRAME = 300_000
NOTEBOOK_WAIT_S = 3.5   # "Hold your notebook up..." then one picture
SHOW_WAIT_S = 3.0       # "Show me! Hold it up..." then one picture


async def _authenticate(ws, device_id):
    """(robot_id, actor) or (None, error)."""
    try:
        msg = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=AUTH_TIMEOUT))
    except (asyncio.TimeoutError, ValueError):
        return None, "auth_timeout"
    if msg.get("type") != "auth":
        return None, "auth_required"
    with session_scope() as db:
        if msg.get("token"):
            d = authenticate_device(db, device_id, msg["token"])
            if d and (d.kind or "robot") == "camera" and d.paired_device_id:
                d.last_seen = utcnow()
                d.firmware = str(msg.get("firmware", d.firmware))[:40]
                audit(db, device_id, "camera.connect", d.paired_device_id)
                return d.paired_device_id, device_id
        if msg.get("user_token"):  # the browser's webcam, standing in for the robot's camera
            u = user_from_token(db, msg["user_token"])
            d = db.get(Device, device_id)
            if u and d and d.enabled and (d.kind or "robot") == "robot" and (d.owner_id == u.id or u.role == "admin"):
                audit(db, u.id, "camera.connect", device_id, source="browser")
                return device_id, u.id
    return None, "auth_failed"


class _CamConn:
    def __init__(self, ws):
        self.ws, self.closed, self.lock = ws, False, asyncio.Lock()

    async def send(self, msg):
        if self.closed:
            return
        async with self.lock:
            try:
                await self.ws.send_text(json.dumps(msg))
            except Exception:  # noqa: BLE001
                self.closed = True


@router.websocket("/ws/mabcat/camera/{device_id}")
async def camera_ws(ws: WebSocket, device_id: str):
    await ws.accept()
    robot_id, actor = await _authenticate(ws, device_id)
    if not robot_id:
        await ws.send_text(json.dumps({"type": "error", "code": actor, "message": "Authentication failed"}))
        await ws.close(code=4401)
        return
    conn = _CamConn(ws)
    await conn.send({"type": "connected", "robot_id": robot_id, "protocol": protocol.PROTOCOL_VERSION,
                     "frame": "MC header (12 bytes, kind 3) + one JPEG", "max_frame_bytes": MAX_FRAME})
    hello_seen = False
    try:
        while True:
            try:
                data = await asyncio.wait_for(ws.receive(), timeout=IDLE_TIMEOUT)
            except asyncio.TimeoutError:
                break
            if data.get("type") == "websocket.disconnect":
                break
            jpeg = None
            if data.get("bytes") is not None:
                try:
                    kind, _, _, jpeg = protocol.unpack(data["bytes"])
                except protocol.FrameError as exc:
                    await conn.send({"type": "error", "code": "bad_frame", "message": str(exc)})
                    continue
                if kind != protocol.KIND_IMAGE:
                    await conn.send({"type": "error", "code": "bad_frame", "message": "camera frames are kind 3"})
                    continue
            else:
                try:
                    msg = json.loads(data.get("text") or "{}")
                except ValueError:
                    continue
                t = msg.get("type")
                if t == "camera_hello" or not hello_seen:
                    hello_seen = True
                    await manager.camera_connected(robot_id, conn, msg if t == "camera_hello" else {})
                    if t == "camera_hello":
                        continue
                if t == "camera_status":
                    manager.get(robot_id).health.status(msg)
                elif t == "heartbeat":
                    await conn.send({"type": "heartbeat_ack"})
                elif t == "frame":
                    try:
                        jpeg = base64.b64decode(msg.get("data", ""), validate=True)
                    except Exception:  # noqa: BLE001
                        await conn.send({"type": "error", "code": "bad_frame", "message": "data must be base64 JPEG"})
                        continue
            if jpeg is not None:
                if not hello_seen:
                    hello_seen = True
                    await manager.camera_connected(robot_id, conn, {})
                if len(jpeg) > MAX_FRAME:
                    await conn.send({"type": "error", "code": "frame_too_large", "message": f"max {MAX_FRAME} bytes"})
                    continue
                asyncio.create_task(_frame(robot_id, jpeg))  # never holds up the socket; busy frames are dropped
                jpeg = None  # the picture is not kept
    except WebSocketDisconnect:
        pass
    finally:
        conn.closed = True
        await manager.camera_disconnected(robot_id, conn)


async def _frame(robot_id, jpeg):
    try:
        await manager.on_frame(robot_id, jpeg)
    except Exception:  # noqa: BLE001
        log.exception("camera frame")


# ---- hooks from the teaching socket (never raise) ---------------------------------------------------------------
async def lesson_started(device_id, session_id, student_id):
    try:
        await manager.session_started(device_id, session_id, student_id)
    except Exception:  # noqa: BLE001 - the camera must never stop a lesson
        log.exception("camera session start")


async def lesson_ended(device_id):
    try:
        await manager.session_ended(device_id)
    except Exception:  # noqa: BLE001
        log.exception("camera session end")


async def _reactor(robot_id, event, data):
    from . import websocket as wsmod
    if event == "status":
        cam = data or {}
        msg = {"type": "vision_state", "mode": cam.get("mode"), "state": (cam.get("state") or {}).get("state"),
               "camera_ok": (cam.get("health") or {}).get("ok"),
               "faults": [f["code"] for f in (cam.get("health") or {}).get("faults", [])]}
        for c in wsmod.hub.peers(robot_id, "teach"):
            if not c.is_robot:  # consoles only: the robot's screen never shows what the camera read
                await c.send(msg)
        return
    if event == "say":
        conn = wsmod.hub.teaching_session(robot_id)
        if not conn:
            return
        if data["key"] == "hand_up":  # the child raised a hand: she stops talking and listens
            await wsmod._stop_speaking(conn)
        await _say(conn, data["key"], **{k: v for k, v in data.items() if k != "key"})
        if data["key"] == "hand_up":
            from ..teaching.teacher import expression
            await conn.send(expression("listening"))
    elif event in ("answer", "child"):  # held-up fingers / a thumbs up, thumbs down or wave
        conn = wsmod.hub.teaching_session(robot_id)
        if not conn:
            return
        if event == "answer":
            await _as_answer(conn, data["text"], data.get("input", "fingers"))
        else:
            await wsmod._stop_speaking(conn)
            await wsmod._student_said(conn, data["text"], data.get("input", "gesture"), conn.language)


manager.set_reactor(_reactor)


# ---- parent and developer ---------------------------------------------------------------------------------------
def _robot_for(db, user, device_id):
    d = db.get(Device, device_id)
    if not d or (d.owner_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Device not found")
    return d.paired_device_id if (d.kind or "robot") == "camera" else d.id


@router.get("/api/v1/devices/{device_id}/camera", tags=["devices"])
def camera_health(device_id: str, user: User = Depends(current_user)):
    """The camera's health card: connected, faults with fix hints, last self-test. No pictures, no states."""
    with session_scope() as db:
        robot_id = _robot_for(db, user, device_id)
        robot = db.get(Device, robot_id)
        student_id = robot.student_id if robot else None
    info = manager._load(robot_id, None, student_id)  # what is set now, not only what a lesson loaded
    cam = manager.get(robot_id)
    rep = cam.report()
    cl = vclient.get()
    return {"robot_id": robot_id, "paired": bool(info["paired"] or rep["paired"]), "source": rep["source"],
            "mode": rep["mode"], "health": rep["health"], "consents": info["consents"],
            "sign_language": info["sign"], "worker_ok": cl.breaker.state == "closed" and bool(cl.health().get("ok"))}


@router.post("/api/v1/devices/{device_id}/camera/test", tags=["devices"])
async def camera_test(device_id: str, user: User = Depends(current_user)):
    """Self-test: three pictures checked for darkness, blur, a frozen picture or none at all."""
    with session_scope() as db:
        robot_id = _robot_for(db, user, device_id)
        audit(db, user.id, "camera.test", robot_id)
    return await manager.self_test(robot_id)


@router.get("/api/v1/diagnostics/vision", tags=["diagnostics"])
def vision_diagnostics(user: User = Depends(current_user)):
    """Every camera the server knows: source, mode, faults, worker breaker and timing. Labels and numbers only;
    no pictures, no names."""
    if user.role not in ("admin", "developer"):
        raise HTTPException(403, "Requires role: developer")
    cl = vclient.get()
    return {"worker": cl.info() | {"health": cl.health()},
            "cameras": [cam.report() for cam in manager.cameras.values()]}


# ---- fingers, gestures, games, the notebook, show and tell (vision/interact.py) ---------------------------------
def _small(v):
    try:
        f = float(str(v).strip())
    except (TypeError, ValueError):
        return False
    return f.is_integer() and 1 <= f <= 10


def _lesson_context(session_id):
    import time
    from ..conversation.orchestrator import OFFER_TTL
    from ..models import TeachingSession
    with session_scope() as db:
        s = db.get(TeachingSession, session_id)
        state = dict(s.state) if s and isinstance(s.state, dict) else {}
    offer = (state.get("conv") or {}).get("offer")
    ctx = {"ask": bool(offer and (offer.get("kind") == "continue" or time.time() - float(offer.get("at") or 0) <= OFFER_TTL)),
           "after": bool(state.get("after")), "numeric": False, "awaiting": False, "qkey": None}
    if state.get("mode") == "lesson" and state.get("phase") == "awaiting_answer":
        qs, i = state.get("questions") or [], int(state.get("q_index") or 0)
        q = qs[i] if i < len(qs) else {}
        ctx.update(awaiting=True, qkey=f"q{i}", numeric=_small(q.get("expected_answer")))
    elif state.get("mode") == "lesson" and state.get("phase") == "teaching" and state.get("steps"):
        i = int(state.get("step") or 0)
        chk = (state["steps"][i] if i < len(state["steps"]) else {}).get("check") or {}
        if chk.get("kind") == "ready":
            ctx["ask"] = True  # "Are you ready?": a thumbs up is a yes
        elif chk:
            ctx.update(awaiting=True, qkey=f"s{i}", numeric=chk.get("kind") == "sum" and _small(chk.get("answer")))
    return ctx


async def _context(robot_id):
    """What the lesson is waiting for: a small number (fingers), a yes or no (thumbs), the done screen (a wave)."""
    from . import websocket as wsmod
    conn = wsmod.hub.teaching_session(robot_id)
    if not conn:
        return {}
    b = conn.board
    if b and b.problem and not b.problem.solved:
        walk = b.problem.walk or {}
        return {"awaiting": True, "qkey": f"{b.problem.id}:{walk.get('i', -1)}", "numeric": _small(b.problem.expected),
                "ask": b.problem.pending_confirm is not None, "after": False}
    return await asyncio.to_thread(_lesson_context, conn.session_id)


manager.set_context(_context)


async def _say(conn, key, **kw):
    """One camera reply, in the child's language: their name, the colour or shape in their words, and what comes
    next ("then": (key, kw)) in the same breath."""
    from . import websocket as wsmod
    from ..conversation import phrases
    lang = getattr(conn, "language", "en") or "en"
    name = ""
    if conn.student_id:
        from ..models import Student
        with session_scope() as db:
            st = db.get(Student, conn.student_id)
            name = st.display_name if st else ""

    def one(k, a):
        a = dict(a)
        if isinstance(a.get("target"), str):
            a["target"] = phrases.name_of(lang, a["target"])
        a.pop("then", None)
        if isinstance(a.get("thing"), str) and lang.startswith("en"):
            a["thing"] = ("an " if a["thing"][:1].lower() in "aeiou" else "a ") + a["thing"]
        return phrases.pick(lang, k, name=name or "friend", **a)

    text = one(key, kw)
    if kw.get("then"):
        text += " " + one(*kw["then"])
    await wsmod.deliver(conn, [{"type": "teacher_response", "session_id": conn.session_id, "text": text,
                                "emotion": "happy", "engine": "camera", "sources": [], "reason": key}], lang)


async def _as_answer(conn, text, input_kind):
    """Fingers or a notebook page: the same as typing the answer in the answer field."""
    from . import websocket as wsmod
    lang = getattr(conn, "language", "en") or "en"
    await wsmod._stop_speaking(conn)
    if await wsmod._board_text(conn, text, input_kind, lang):
        return
    out = await asyncio.to_thread(wsmod._run_teacher, conn.session_id, "student_message", text, lang, {"input": input_kind})
    await wsmod._board_from_teacher(conn, out)
    await wsmod.deliver(conn, out, lang)


def _read_page(jpeg):
    import io
    import numpy as np
    from PIL import Image
    from ..board import handwriting
    with Image.open(io.BytesIO(jpeg)) as im:
        rgb = np.asarray(im.convert("RGB"))
    return handwriting.read_image(rgb)


def _lesson_line(session_id, word):
    """A sentence of today's lesson that names the thing the child showed, if there is one."""
    import re
    from ..models import TeachingSession
    with session_scope() as db:
        s = db.get(TeachingSession, session_id)
        state = dict(s.state) if s and isinstance(s.state, dict) else {}
    rx = re.compile(rf"\b{re.escape(word)}(e?s)?\b", re.I)
    for st in state.get("steps") or []:
        for line in re.split(r"(?<=[.!?])\s+", str(st.get("say") or "")):
            if rx.search(line) and len(line) <= 180:
                return line.strip()
    return None


async def camera_action(conn, action):
    """The child asked for a camera game, to check the notebook, or "what is this?" (orchestrator: _do camera).
    The photo for the notebook and show and tell is read in memory and dropped: never stored, never logged."""
    from ..vision import interact
    robot_id = conn.device_id
    what = action.get("what")
    try:
        if not manager.can_see(robot_id):
            await _say(conn, "camera_needed")
            return
        if what == "camera_game":
            for kind, key, kw in await manager.start_game(robot_id, action.get("kind") or "colour") or []:
                await _say(conn, key, **kw)
            return
        if what == "notebook":
            await _say(conn, "notebook_hold")
            await asyncio.sleep(NOTEBOOK_WAIT_S)
            jpeg = await manager.snapshot(robot_id, wide=True)
            reading = await asyncio.to_thread(_read_page, jpeg) if jpeg else None
            jpeg = None
            if not reading or reading.get("text") is None or reading.get("confidence", 0) < 0.5:
                await _say(conn, "notebook_unsure")
                return
            ctx = await _context(robot_id)
            if ctx.get("awaiting"):
                await _as_answer(conn, reading["text"], "notebook")
            else:
                await _say(conn, "notebook_saw", answer=reading["text"])
            return
        if what == "show_tell":
            await _say(conn, "show_hold")
            await asyncio.sleep(SHOW_WAIT_S)
            jpeg = await manager.snapshot(robot_id)
            found = await asyncio.to_thread(vclient.get().objects, jpeg) if jpeg else None
            jpeg = None
            name, sure = interact.pick_object(found)
            if not name:
                await _say(conn, "show_unsure")
                return
            line = await asyncio.to_thread(_lesson_line, conn.session_id, name) if conn.session_id else None
            await _say(conn, "show_is" if sure else "show_maybe", thing=name,
                       **({"then": ("show_link", {"line": line})} if line else {}))
    except Exception:  # noqa: BLE001 - the camera must never stop a lesson
        log.exception("camera action %s", what)


async def game_words(conn, text):
    """During a camera game: "stop" ends it. Returns True when the words were for the game."""
    from ..board import math_practice
    from ..conversation import intents
    if not (manager.cameras.get(conn.device_id) and manager.cameras[conn.device_id].interact.game):
        return False
    if math_practice.wants_stop(text) or intents.BYE.search(text or "") or intents.NO.search(text or ""):
        manager.stop_game(conn.device_id)
        await _say(conn, "game_stop")
        return True
    return False
