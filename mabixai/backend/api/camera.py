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
    from ..conversation import phrases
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
        lang = getattr(conn, "language", "en") or "en"
        name = ""
        if conn.student_id:
            from ..models import Student
            with session_scope() as db:
                st = db.get(Student, conn.student_id)
                name = st.display_name if st else ""
        text = phrases.pick(lang, data["key"], name=name or "friend")
        await wsmod.deliver(conn, [{"type": "teacher_response", "session_id": conn.session_id, "text": text,
                                    "emotion": "happy", "engine": "camera", "sources": [],
                                    "reason": data["key"]}], lang)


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
