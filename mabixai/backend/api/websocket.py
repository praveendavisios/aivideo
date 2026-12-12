"""WebSocket endpoints.

/ws/mabcat/{device_id}        — teaching session: text/voice chat, lessons, quizzes, TTS audio, robot commands
/ws/mabcat/audio/{device_id}  — dedicated real-time speech-to-text stream

Both authenticate with the FIRST message (tokens never appear in URLs / access logs):
  {"type": "auth", "token": "<device token>"}            robot firmware
  {"type": "auth", "user_token": "<login token>"}        web console (user must own the device)
See docs/mabcat/WEBSOCKET_PROTOCOL.md for every message.
"""
import asyncio
import json
import logging
import os
import re
import threading
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect

from ..config import settings
from ..db import session_scope, utcnow
from ..models import Device, Student, TeachingSession, Turn, User
from ..security import audit, authenticate_device, current_user, user_from_token, visible_student_ids
from ..speech.audio.preprocessing import FORMATS as AUDIO_FORMATS, AudioError
from ..speech.session_manager import AudioSession
from ..speech.tts import engines as tts
from .. import languages
from ..board import handwriting, math_practice
from ..speech.language import code_switching
from ..teaching import student_engine
from ..teaching.teacher import DONT_KNOW, TeacherEngine, expression
from ..conversation import intents as conv_intents
from ..conversation.language import LanguageManager, describe as describe_language
from ..conversation.orchestrator import ConversationOrchestrator
from ..conversation.self_echo import SelfEcho
from . import camera, protocol
from .. import realtime

try:  # lessons first: video jobs in the studio give way while a child is taught (mabix/gpu_guard.py)
    from mabix import gpu_guard
except ImportError:  # the teaching server without the studio
    gpu_guard = None

LESSON_TURNS = {"teacher_response", "teach_show", "quiz_question", "board_show", "quiz_help"}
CHILD_TURNS = {"start_lesson", "teach_next", "teach_tap", "teach_drawing", "student_message", "student_answer",
               "board_start", "board_answer", "board_confirm", "board_next", "tts_request"}


def _lesson_turn(conn):
    if gpu_guard is not None and conn.session_id:
        gpu_guard.touch(conn.session_id)

try:  # the Pipecat voice pipeline (MABCAT_VOICE_PIPELINE=pipecat, the default) when Pipecat is installed
    from ..voice import pipecat_session
except ImportError:  # pragma: no cover - Pipecat missing: the classic pipeline is used
    pipecat_session = None

log = logging.getLogger("mabcat.ws")
router = APIRouter()
AUTH_TIMEOUT = 10
FALSE_INTERRUPT_S = float(__import__("os").environ.get("MABCAT_FALSE_INTERRUPT_S", "2.5"))


def _status_event(device_id, online):
    try:
        from .. import events
        events.fire("mabcat.status_changed", {"device_id": device_id, "online": online})
    except Exception:  # webhooks must never break the robot connection
        log.exception("status webhook failed")


class Hub:
    """Live connections per device (robot, consoles, audio sockets)."""

    def __init__(self):
        self.conns = {}

    def add(self, device_id, conn):
        first = not self.conns.get(device_id)
        self.conns.setdefault(device_id, set()).add(conn)
        if first:
            _status_event(device_id, True)

    def remove(self, device_id, conn):
        had = bool(self.conns.get(device_id))
        self.conns.get(device_id, set()).discard(conn)
        if had and not self.conns.get(device_id):
            _status_event(device_id, False)

    def peers(self, device_id, kind=None):
        return [c for c in self.conns.get(device_id, set()) if kind is None or c.kind == kind]

    async def broadcast(self, device_id, msg, kind=None, exclude=None):
        for c in self.peers(device_id, kind):
            if c is not exclude:
                await c.send(msg)

    def teaching_session(self, device_id):
        for c in self.peers(device_id, "teach"):
            if c.session_id:
                return c
        return None


hub = Hub()


class Conn:
    def __init__(self, ws: WebSocket, device_id, kind):
        self.ws, self.device_id, self.kind = ws, device_id, kind
        self.lock = asyncio.Lock()
        self.student_id = None
        self.session_id = None
        self.tts_task = None
        self.tts_enabled = True
        self.tts_rate = 16000
        self.tts_stream = 0
        self.audio = None          # classic AudioSession
        self.voice = None          # Pipecat VoiceSession (speech in and out for this connection)
        self.voice_audio = None    # microphone format while the Pipecat pipeline is listening
        self.board = None          # math_practice.MathPractice while the board is open
        self.features = set()      # what the client can show, e.g. {"board", "teach"}
        self.is_robot = False      # signed in with the device token (the robot itself, not a console)
        self.langs = None          # conversation LanguageManager (the language Mab Cat listens and speaks in)
        self.interrupt_info = None # what Mab Cat had not said yet when the child talked over her
        self.self_echo = SelfEcho()  # what she just said, so her own voice is not taken for the child
        self.last_activity = time.time()
        self.closed = False
        self.rt = realtime.Tracker()  # envelope (seq, message_id, ts, turn_id) and per-turn latency

    async def send(self, msg):
        if self.closed:
            return
        async with self.lock:
            try:
                if isinstance(msg, (bytes, bytearray)):
                    await self.ws.send_bytes(bytes(msg))
                else:
                    msg = self.rt.stamp(dict(msg)) if isinstance(msg, dict) else msg
                    await self.ws.send_text(json.dumps(msg, default=str, ensure_ascii=False))
            except Exception:
                self.closed = True

    async def error(self, code, message, **extra):
        await self.send({"type": "error", "code": code, "message": message, **extra})


async def _authenticate(ws, device_id):
    try:
        raw = await asyncio.wait_for(ws.receive_text(), timeout=AUTH_TIMEOUT)
        msg = json.loads(raw)
    except (asyncio.TimeoutError, ValueError):
        return None, "auth_timeout"
    if msg.get("type") != "auth":
        return None, "auth_required"
    with session_scope() as db:
        if msg.get("token"):
            d = authenticate_device(db, device_id, msg["token"])
            if d and (d.kind or "robot") == "camera":
                return None, "camera_device"  # a camera module signs in at /ws/mabcat/camera/{id}, and never teaches
            if d:
                d.last_seen = utcnow()
                d.firmware = str(msg.get("firmware", d.firmware))[:40]
                audit(db, device_id, "device.connect")
                return {"device": device_id, "student_id": d.student_id, "actor": device_id}, None
        if msg.get("user_token"):
            u = user_from_token(db, msg["user_token"])
            d = db.get(Device, device_id)
            if u and d and d.enabled and (d.owner_id == u.id or u.role == "admin"):
                audit(db, u.id, "console.connect", device_id)
                return {"device": device_id, "student_id": d.student_id, "actor": u.id}, None
    return None, "auth_failed"


def _device_may_teach(db, device, student):
    """A robot may teach: the student it is linked to, its owner's own children, any student when an
    admin owns it, and students a teacher-owner can see (their center / classes)."""
    if device.student_id == student.id or student.parent_id == device.owner_id:
        return True
    owner = db.get(User, device.owner_id)
    if not owner or not owner.active:
        return False
    if owner.role == "admin":
        return True
    return owner.role == "teacher" and student.id in (visible_student_ids(db, owner) or set())


def _student_ok(db, device_id, student_id, need_audio=False):
    d = db.get(Device, device_id)
    st = db.get(Student, student_id) if student_id else None
    if not st or not d or not _device_may_teach(db, d, st):
        return None, ("student_not_found", "Student not linked to this device's account")
    if not st.consent_learning:
        return None, ("consent_required", "A parent must give consent before Mab Cat can teach this student")
    if need_audio and not st.consent_audio:
        return None, ("audio_consent_required", "A parent must allow voice processing for this student")
    if student_engine.over_limit(db, st):
        return None, ("usage_limit_reached", f"Daily learning time of {st.daily_limit_minutes} minutes reached")
    return st, None


def _run_teacher(session_id, method, *args):
    """Run a TeacherEngine call in its own DB transaction (called in a worker thread)."""
    with session_scope() as db:
        s = db.get(TeachingSession, session_id)
        if not s or s.status != "active":
            return [{"type": "error", "code": "session_not_active", "message": "Start a session first"}]
        st = db.get(Student, s.student_id)
        engine = TeacherEngine(db, s, st)
        if method.startswith("conv."):  # the conversation layer in front of the teacher
            out = getattr(ConversationOrchestrator(engine), method[5:])(*args)
        else:
            out = getattr(engine, method)(*args)
        engine.settle_stage()  # a lesson that asked something now waits for the child (teaching/stages.py)
        now = utcnow()
        last = s.state.get("_last") if isinstance(s.state, dict) else None
        s.active_seconds += 30 if not last else min(120, max(0, int(now.timestamp() - last)))
        s.state = {**engine.state, "_last": now.timestamp()}
        if student_engine.over_limit(db, st):
            out.append({"type": "usage_limit_reached", "session_id": s.id, "minutes": st.daily_limit_minutes})
        return out


SPOKEN = ("teacher_response", "quiz_question")


WAIT_FOR_ANSWER = {"quiz_question", "quiz_help", "board_show", "board_hint", "board_rough"}
DONE_WAITING = {"teach_show", "teach_close", "board_close", "session_ended"}


def _patience(conn, messages):
    """While a question waits for the child, Mab Cat lets them pause to think mid-sentence before she decides
    they have finished (VAD_THINK_SECS instead of VAD_STOP_SECS)."""
    v = getattr(conn, "voice", None)
    if not v or not hasattr(v, "set_patience"):
        return
    wait = None
    for m in messages:
        t = m.get("type")
        if t in WAIT_FOR_ANSWER or (t == "teacher_response" and (m.get("support") or m.get("waiting_for_student"))) \
                or (t == "teach_show" and m.get("check")):
            wait = True
        elif t in DONE_WAITING or (t == "board_result" and m.get("next")):
            wait = False
    if wait is not None:
        v.set_patience(wait)


async def deliver(conn, messages, language="en"):
    """Send teacher messages, then stream TTS for the spoken ones (cancellable)."""
    _patience(conn, messages)
    if any(m.get("type") in LESSON_TURNS for m in messages):  # Mab Cat is teaching: video jobs wait
        _lesson_turn(conn)
    spoken = []
    for m in messages:
        if str(m.get("type", "")).startswith("_"):
            continue  # instructions for this module, not for the client
        if m.get("type") in SPOKEN and m.get("text") and not m.get("silent"):
            m["audio_status"] = "generating" if conn.tts_enabled else "disabled"
            spoken.append(m)
        await conn.send(m)
        if m.get("type") == "robot_expression":
            await hub.broadcast(conn.device_id, m, kind="teach", exclude=conn)
    await _lesson_sum_board(conn, messages)
    if spoken and conn.tts_enabled:
        conn.self_echo.spoke(" ".join(m["text"] for m in spoken))
        if conn.voice:
            await conn.voice.speak(" ".join(m["text"] for m in spoken), language)
            return
        if conn.tts_task and not conn.tts_task.done():
            conn.tts_task.cancel()
        conn.tts_task = asyncio.create_task(_speak(conn, spoken, language))


def use_pipecat():
    return settings.VOICE_PIPELINE == "pipecat" and pipecat_session is not None and pipecat_session.available()


async def _stop_speaking(conn):
    """Stop Mab Cat's current speech (Pipecat interruption or the classic TTS task)."""
    if conn.voice:
        await conn.voice.interrupt()
    if conn.tts_task and not conn.tts_task.done():
        conn.tts_task.cancel()


async def _start_voice(conn):
    """One Pipecat pipeline per teaching session (speaks typed and spoken replies, listens after audio_start)."""
    await _stop_voice(conn)
    with session_scope() as db:
        st = db.get(Student, conn.student_id) if conn.student_id else None
        if st:
            db.expunge(st)
    conn.voice = await pipecat_session.VoiceSession(conn, st, language=getattr(conn, "language", None),
                                                    on_final=_make_on_final(conn, True)).start()
    conn.voice.choose_language = conn.langs.stt_language if conn.langs else None
    conn.voice.on_interrupt = lambda reason, played_ms=None: _note_interrupt(conn, reason, played_ms, time.perf_counter())
    conn.voice.on_no_speech = lambda: _on_no_speech(conn)


async def _stop_voice(conn):
    voice, conn.voice, conn.voice_audio = conn.voice, None, None
    if voice:
        await voice.stop()


async def _speak(conn, messages, language):
    conn.tts_stream += 1
    sid = conn.tts_stream
    seq = 0
    text = " ".join(m["text"] for m in messages)
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()
    stop = threading.Event()

    def produce():
        try:
            for part in tts.synthesize_stream(text, language, out_rate=conn.tts_rate,
                                                speed=getattr(conn, "tts_speed", 1.0)):
                if stop.is_set():
                    return
                loop.call_soon_threadsafe(queue.put_nowait, part)
        except Exception as exc:
            loop.call_soon_threadsafe(queue.put_nowait, exc)
        loop.call_soon_threadsafe(queue.put_nowait, None)

    loop.run_in_executor(None, produce)
    started = False
    try:
        while True:
            part = await queue.get()
            if part is None:
                break
            if isinstance(part, Exception):
                await conn.send({"type": "tts_error", "stream_id": sid, "message": str(part)})
                break
            if not started:
                started = True
                await conn.send({"type": "tts_audio_start", "stream_id": sid, "format": "pcm_s16le",
                                 "sample_rate": part["sample_rate"], "channels": 1, "engine": part["engine"],
                                 "session_id": conn.session_id})
                await conn.send(expression("speaking"))
                if conn.audio:
                    conn.audio.robot_speaking = True
            await conn.send({"type": "tts_sentence", "stream_id": sid, "text": part["text"], "language": part["language"],
                             "engine": part["engine"], "voice": part["voice"], "approximate": part["approximate"]})
            pcm = part["pcm"]
            for i in range(0, len(pcm), 4096):  # 128 ms per frame at 16 kHz
                await conn.send(protocol.pack(protocol.KIND_TTS, sid, seq, pcm[i:i + 4096]))
                seq += 1
        if started:
            await conn.send({"type": "tts_audio_end", "stream_id": sid, "frames": seq})
    except asyncio.CancelledError:
        stop.set()  # stop synthesising the remaining sentences
        await conn.send({"type": "tts_audio_end", "stream_id": sid, "frames": seq, "interrupted": True})
        raise


# ---------------------------------------------------------- teaching socket
@router.websocket("/ws/mabcat/{device_id}")
async def teaching_ws(ws: WebSocket, device_id: str):
    await ws.accept()
    ident, err = await _authenticate(ws, device_id)
    if not ident:
        await ws.send_text(json.dumps({"type": "error", "code": err, "message": "Authentication failed"}))
        await ws.close(code=4401)
        return
    conn = Conn(ws, device_id, "teach")
    conn.student_id = ident["student_id"]
    conn.is_robot = ident.get("actor") == device_id
    hub.add(device_id, conn)
    await conn.send({"type": "connected", "device_id": device_id, "protocol": protocol.PROTOCOL_VERSION,
                     "heartbeat_s": settings.HEARTBEAT_S, "student_id": conn.student_id,
                     "audio_frame": "MC header (12 bytes) + PCM; see protocol docs"})
    await conn.send(expression("neutral"))
    try:
        while True:
            try:
                data = await asyncio.wait_for(ws.receive(), timeout=settings.HEARTBEAT_S * 3)
            except asyncio.TimeoutError:
                await conn.error("heartbeat_timeout", "No heartbeat received")
                break
            if data.get("type") == "websocket.disconnect":
                break
            conn.last_activity = time.time()
            if data.get("bytes") is not None:
                await _teach_audio_bytes(conn, data["bytes"])
                continue
            try:
                msg = json.loads(data.get("text") or "{}")
            except ValueError:
                await conn.error("bad_json", "Messages must be JSON")
                continue
            try:
                await _teach_message(conn, msg)
            except protocol.FrameError as exc:
                await conn.error("bad_message", str(exc))
            except AudioError as exc:
                await conn.error("bad_audio", str(exc))
            except Exception as exc:
                log.exception("ws handler error")
                await conn.error("server_error", f"{exc.__class__.__name__}: {exc}")
    except WebSocketDisconnect:
        pass
    finally:
        conn.closed = True
        conn.rt.finish()
        hub.remove(device_id, conn)
        if conn.session_id and hub.teaching_session(device_id) is None:
            await camera.lesson_ended(device_id)
        if conn.tts_task:
            conn.tts_task.cancel()
        await _stop_voice(conn)


async def _teach_audio_bytes(conn, frame):
    try:
        kind, _, seq, payload = protocol.unpack(frame)
    except protocol.FrameError as exc:
        await conn.error("bad_frame", str(exc))
        return
    if kind == protocol.KIND_MIC and conn.voice and conn.voice_audio:
        await conn.voice.feed(payload, seq, **conn.voice_audio)
        return
    if kind != protocol.KIND_MIC or not conn.audio:
        await conn.error("audio_not_started", "Send audio_start before microphone frames")
        return
    await conn.audio.feed(payload, seq)


async def _start_session(conn, msg):
    student_id = msg.get("student_id") or conn.student_id
    with session_scope() as db:
        st, err = _student_ok(db, conn.device_id, student_id)
        if err:
            return None, err
        cid = msg.get("curriculum_id")
        if cid and cid not in student_engine.curricula_for(db, st):
            cid = None  # only a curriculum this child is given (assigned, published, same family/center)
        s = TeachingSession(id=msg.get("session_id") or f"ses_{uuid.uuid4().hex[:10]}", student_id=st.id,
                            device_id=conn.device_id, curriculum_id=cid,
                            state={"mode": "chat", **({"persona": msg["persona"]} if msg.get("persona") else {}),
                                   **({"teach": True} if "teach" in (msg.get("features") or []) else {})})
        db.add(s)
        audit(db, conn.device_id, "session.start", s.id, student=st.id)
        from ..teaching import accessibility
        return {"id": s.id, "student": st.display_name, "language": st.preferred_language,
                "next": student_engine.next_node(db, st), "accessibility": accessibility.effective(st)}, None


async def _teach_message(conn, msg):
    t = msg.get("type")
    if conn.rt.duplicate(msg):  # the same message sent again (a resend after a reconnect): answered once
        log.info("duplicate message %s ignored", msg.get("message_id"))
        return
    if t in CHILD_TURNS:
        _lesson_turn(conn)
        if t != "tts_request":
            conn.rt.begin(t, conn.session_id, str(msg.get("input") or "text")[:10])
    if t == "heartbeat":
        await conn.send({"type": "heartbeat_ack", "server_time": time.time(), "session_id": conn.session_id})
        return
    if t == "session_start":
        info, err = await _start_session(conn, msg)
        if err:
            await conn.error(*err)
            if err[0] == "usage_limit_reached":
                await conn.send({"type": "usage_limit_reached", "message": err[1]})
            return
        conn.session_id, conn.student_id = info["id"], msg.get("student_id") or conn.student_id
        conn.tts_enabled = msg.get("tts", True) is not False
        conn.tts_rate = int(msg.get("tts_sample_rate", 16000))
        conn.acc = info["accessibility"]
        conn.tts_speed = float(conn.acc.get("speech_rate", 1.0))
        asked = languages.base(msg.get("language")) if msg.get("language") not in (None, "", "auto") else None
        # English unless the console/robot setting names a language; the student's profile language does not
        # decide it: Mab Cat changes language only when the child asks (conversation/language.py)
        default = languages.base(os.environ.get("MABCAT_DEFAULT_LANGUAGE", "en")) or "en"
        conn.language = asked if asked in languages.LANGUAGES else (default if default in languages.LANGUAGES else "en")
        conn.langs = LanguageManager(conn.language)
        conn.features = {str(f) for f in (msg.get("features") or [])}
        conn.board = None
        conn.interrupt_info = None
        await conn.send({"type": "session_started", "session_id": conn.session_id, "student": info["student"],
                         "next_lesson": info["next"], "voice_pipeline": "pipecat" if use_pipecat() else "classic",
                         "language": conn.language, "language_switch": conn.langs.policy,
                         "accessibility": conn.acc})
        # the camera (if any, and only with the parent's consent) starts in the background: never waited for
        asyncio.create_task(camera.lesson_started(conn.device_id, conn.session_id, conn.student_id))
        if use_pipecat():
            await _start_voice(conn)
        # greeting by name and time of day, with the lesson to continue or the next one
        out = await asyncio.to_thread(_run_teacher, conn.session_id, "conv.start", conn.language, conn.langs.to_state(),
                                      not msg.get("node_id"))
        if msg.get("node_id"):
            out = await asyncio.to_thread(_run_teacher, conn.session_id, "start_lesson", msg["node_id"])
        await deliver(conn, out, conn.language)
        return
    if t in ("robot_expression", "ear_move"):
        cmd = protocol.robot_command(msg)
        await conn.send(cmd | {"echo": True})
        await hub.broadcast(conn.device_id, cmd, kind="teach", exclude=conn)
        return
    if t in ("playback_started", "playback_finished"):
        if conn.audio:
            conn.audio.robot_speaking = t == "playback_started"
        if conn.voice:
            conn.voice.robot_speaking = t == "playback_started"
        return
    if t == "interrupt":
        t0 = time.perf_counter()
        await _stop_speaking(conn)
        await conn.send(expression("listening"))
        await _note_interrupt(conn, str(msg.get("reason") or "touch")[:20], msg.get("played_ms"))
        realtime.barge_in((time.perf_counter() - t0) * 1000, str(msg.get("reason") or "touch")[:20], conn.session_id)
        return
    if t == "standby":  # the robot rests: only speech with the wake phrase ("Hey Mab Cat") is answered
        on = bool(msg.get("on", True))
        if conn.voice:
            conn.voice.standby = on
        await conn.send({"type": "standby", "on": on, "session_id": conn.session_id})
        return
    if not conn.session_id:
        await conn.error("no_session", "Send session_start first")
        return
    if t == "start_lesson":
        await _start_lesson(conn, msg.get("node_id"), bool(msg.get("course")))
    elif t in TEACH_ACTIONS:
        auto = bool(msg.get("auto"))  # the screen's step timer, not a tap: held while the lesson waits
        if not auto:
            await _stop_speaking(conn)
        out = await asyncio.to_thread(_run_teacher, conn.session_id, "teach", TEACH_ACTIONS[t], msg.get("step"), auto)
        await deliver(conn, out, getattr(conn, "language", "en"))
    elif t == "teach_tap":  # a part of the lesson picture tapped (docs/mabcat/WEBSOCKET_PROTOCOL.md section 8)
        await _stop_speaking(conn)
        out = await asyncio.to_thread(_run_teacher, conn.session_id, "teach_tap", msg.get("part"), msg.get("step"))
        await deliver(conn, out, getattr(conn, "language", "en"))
    elif t == "teach_drawing":  # the child's drawing for a "draw it" step
        await _stop_speaking(conn)
        out = await asyncio.to_thread(_run_teacher, conn.session_id, "teach_drawing", msg.get("strokes"), msg.get("step"))
        await deliver(conn, out, getattr(conn, "language", "en"))
    elif t in ("student_message", "student_answer"):
        text = msg.get("text") or ""
        if t == "student_answer" and "option_index" in msg and msg.get("options"):
            text = str(msg["options"][int(msg["option_index"])])
        if not text.strip():
            await conn.error("empty_message", "text is required")
            return
        await _stop_speaking(conn)  # the student spoke → stop talking
        if t == "student_answer":  # an answer button / answer field: straight to the answer flow
            if await _board_text(conn, text, msg.get("input", "text"), msg.get("language")):
                return
            out = await asyncio.to_thread(_run_teacher, conn.session_id, "student_message", text[:2000],
                                          msg.get("language"), {"input": msg.get("input", "text")})
            await _board_from_teacher(conn, out)
            await deliver(conn, out, getattr(conn, "language", "en"))
            return
        await _student_said(conn, text, msg.get("input", "text"), msg.get("language"))
    elif t == "tts_request":
        await deliver(conn, [{"type": "teacher_response", "session_id": conn.session_id, "text": str(msg.get("text", ""))[:1000],
                              "emotion": "speaking", "engine": "tts-test", "sources": []}], msg.get("language", "en"))
    elif t == "audio_start":
        if conn.voice:
            await _start_voice_audio(conn, msg)
        else:
            await _start_audio(conn, msg, forward=True)
    elif t == "audio_chunk" and conn.voice and conn.voice_audio:
        await conn.voice.feed(protocol.b64_audio(msg), msg.get("sequence"), **conn.voice_audio)
    elif t in ("speech_ended", "audio_stop") and conn.voice and conn.voice_audio:
        await conn.voice.speech_ended()
        if t == "audio_stop":
            conn.voice_audio = None
            await conn.send({"type": "audio_stopped", **conn.voice.stats()})
    elif t == "audio_chunk":
        if not conn.audio:
            await conn.error("audio_not_started", "Send audio_start first")
            return
        await conn.audio.feed(protocol.b64_audio(msg), msg.get("sequence"))
    elif t in ("speech_ended", "audio_stop"):
        if conn.audio:
            await conn.audio.speech_ended()
            if t == "audio_stop":
                await conn.audio.stop()
                await conn.send({"type": "audio_stopped", **conn.audio.stats()})
                conn.audio = None
    elif t == "board_start":
        await _board_start(conn, msg)
    elif t == "board_answer":
        await _board_answer(conn, msg)
    elif t == "board_confirm":
        await _board_confirm(conn, msg)
    elif t == "board_next":
        await _board_next(conn, msg)
    elif t == "board_close":
        await _board_close(conn, "closed")
    elif t == "session_end":
        await _end_session(conn)
    else:
        await conn.error("unknown_type", f"Unknown message type {t!r}")


TEACH_ACTIONS = {"teach_next": "next", "teach_back": "back", "teach_repeat": "repeat", "teach_close": "close"}


async def _start_lesson(conn, node_id=None, course=False):
    """A lesson from the student's assigned curricula (no node_id: the next one), on the lesson board when
    the client shows it. The math board closes first: one board at a time."""
    if conn.board:
        conn.board = None
        await conn.send({"type": "board_close", "reason": "lesson"})
    await _stop_speaking(conn)
    camera.manager.stop_game(conn.device_id)
    out = await asyncio.to_thread(_run_teacher, conn.session_id, "start_lesson", node_id, course)
    await deliver(conn, out, getattr(conn, "language", "en"))
    return out


def _lesson_on_board(session_id):
    """A lesson is being taught or quizzed (its own flow: no math board popping up over it)."""
    with session_scope() as db:
        s = db.get(TeachingSession, session_id)
        state = s.state if s and isinstance(s.state, dict) else {}
        return state.get("mode") == "lesson" and state.get("phase") in ("teaching", "awaiting_answer")


async def _student_said(conn, text, input_kind="text", language=None, meta=None, lid=(None, None)):
    """Words from the child, typed or transcribed: the wake phrase, the conversation language, the math board,
    then the conversation orchestrator (which hands lessons, answers and questions to the AI teacher)."""
    meta = meta or {"input": input_kind}
    if await camera.game_words(conn, text):  # "stop" during a colour, shape or finger game
        return
    woke, rest = conv_intents.strip_wake(text)
    if woke:
        if not rest.strip():
            await deliver(conn, await asyncio.to_thread(_run_teacher, conn.session_id, "conv.wake"), conn.language)
            return
        text = rest
    if conn.langs:
        sw = conn.langs.observe(text, *(lid or (None, None)))
        if sw:
            await _switch_language(conn, sw)
            if sw["explicit"] and len(text.split()) <= 8:
                return  # "Can we speak in Malayalam?" is all they said
    if conn.board or math_practice.parse_problem(text):
        if await _board_text(conn, text, input_kind, language, allow_start=False):
            return
    out = await asyncio.to_thread(_run_teacher, conn.session_id, "conv.handle", text[:2000], language, meta,
                                  {"board": conn.board is not None, "features": sorted(conn.features),
                                   "camera": camera.manager.can_see(conn.device_id)})
    actions = [m for m in out if m.get("type") == "_do"]
    await _board_from_teacher(conn, out)
    await deliver(conn, out, conn.language)
    for a in actions:
        if a["action"] == "math_practice":
            await _board_start(conn, language=conn.language)
        elif a["action"] == "camera":  # a camera game, the notebook, show and tell: in the background
            asyncio.create_task(camera.camera_action(conn, a))
        elif a["action"] == "end_session":
            spoken = " ".join(m.get("text", "") for m in out if m.get("type") == "teacher_response")
            conn.end_task = asyncio.create_task(_end_session_later(conn, spoken))


async def _end_session_later(conn, spoken):
    """After "bye": let her finish saying goodbye, then end the session."""
    if conn.tts_enabled:
        await asyncio.sleep(min(8.0, 1.0 + len(spoken) / 14))
    if conn.session_id and not conn.closed:
        await _end_session(conn)


async def _switch_language(conn, sw):
    """Speech-to-text routing, the teacher's reply language, the voice and the lesson's explanation language
    change together; the lesson and its step stay."""
    lang = sw["language"]
    await _stop_speaking(conn)
    if not sw.get("same"):
        conn.language = lang
        if conn.voice:
            conn.voice.set_language(lang)
        if conn.board:
            conn.board.language = lang
        await conn.send({"type": "language_changed", "session_id": conn.session_id, **describe_language(lang),
                         "reason": sw["reason"], "explicit": bool(sw["explicit"])})
    out = await asyncio.to_thread(_run_teacher, conn.session_id, "set_language", lang, conn.langs.to_state(),
                                  bool(sw.get("same")))
    await deliver(conn, out, lang)


async def _note_interrupt(conn, reason, played_ms=None, t0=None):
    """The child talked over Mab Cat (voice) or tapped her (touch): remember what was left unsaid and which
    lesson step was interrupted. The lesson then waits for "continue" (its step timer is held)."""
    remaining = conn.voice.remaining(played_ms) if conn.voice else []
    conn.interrupt_info = {"at": time.time(), "reason": reason, "remaining": remaining}
    if conn.session_id:
        await asyncio.to_thread(_run_teacher, conn.session_id, "conv.interrupted",
                                {"reason": reason, "unsaid": " ".join(remaining)[:600]})
    await conn.send({"type": "interrupt_ack", "session_id": conn.session_id, "reason": reason,
                     "unsaid_sentences": len(remaining)})
    if t0 is not None:  # voice barge-in (the pipeline already cut the audio): noticed -> acknowledged
        realtime.barge_in((time.perf_counter() - t0) * 1000, reason, conn.session_id)


async def _on_no_speech(conn):
    """Nothing was said after an interruption (a cough, a door, her own echo): she goes on where she stopped."""
    info, conn.interrupt_info = conn.interrupt_info, None
    if not info or not info["remaining"] or time.time() - info["at"] > FALSE_INTERRUPT_S or not conn.session_id:
        return
    await asyncio.to_thread(_run_teacher, conn.session_id, "conv.clear_interrupt")
    await conn.send({"type": "speech_resumed", "session_id": conn.session_id, "reason": "false_interruption",
                     "sentences": len(info["remaining"])})
    if conn.voice:
        conn.self_echo.spoke(" ".join(info["remaining"]))
        await conn.voice.speak(" ".join(info["remaining"]), conn.language)


async def _end_session(conn):
    with session_scope() as db:
        s = db.get(TeachingSession, conn.session_id)
        st = db.get(Student, s.student_id)
        s.status, s.ended_at = "ended", utcnow()
        summary = student_engine.summary(db, st)
    await conn.send({"type": "session_ended", "session_id": conn.session_id, "summary": summary})
    conn.rt.finish()
    if gpu_guard is not None:
        gpu_guard.ended(conn.session_id)
    await conn.send(expression("sleeping"))
    conn.session_id = None
    conn.board = None
    await camera.lesson_ended(conn.device_id)
    await _stop_voice(conn)


def _make_on_final(conn, forward):
    """Final transcript -> student_transcript event -> AI teacher -> deliver (speech + screen)."""
    async def on_final(ev):
        if not forward:
            return
        target = conn if conn.kind == "teach" else hub.teaching_session(conn.device_id)
        if not target or not target.session_id:
            await conn.send({"type": "processing_status", "status": "no_teaching_session",
                             "message": "Transcript not sent to the AI teacher: no active teaching session"})
            return
        if any(c.self_echo.is_echo(ev["text"]) for c in {conn, target}):
            log.info("ignored Mab Cat's own voice heard back as the student: %r", ev["text"][:120])
            await conn.send({"type": "processing_status", "status": "own_voice_ignored",
                             "message": "Mab Cat heard her own voice; not answered"})
            await _on_no_speech(target)  # if it stopped her, she goes on where she stopped
            return
        target.interrupt_info = None  # real words: not a false interruption
        end_t = getattr(conn.voice, "speech_end_t", None) if conn.voice else None
        target.rt.begin("voice", target.session_id, "voice",
                        (time.perf_counter() - end_t) * 1000 if end_t else None)  # STT + end-of-turn wait
        await target.send({"type": "student_transcript", "session_id": target.session_id, "text": ev["text"],
                           "language": ev["language"], "provider": ev["provider"]})
        lid = ev.get("lid") or {}
        await _student_said(target, ev["text"], "voice", ev.get("language"),
                            {"input": "voice", "stt_provider": ev["provider"], "stt_model": ev.get("model"),
                             "utterance_id": ev["utterance_id"]}, (lid.get("language"), lid.get("probability")))
    return on_final


# ------------------------------------------------------------- board (math practice)
MAX_STROKES, MAX_POINTS = 40, 6000


def _board_say(conn, text, emotion="speaking"):
    return [expression(emotion), {"type": "teacher_response", "session_id": conn.session_id, "text": text,
                                  "emotion": emotion, "engine": "board", "sources": []}]


def _board_turns(session_id, turns):
    """Board talk goes into the chat history too, so the AI teacher knows what was asked and solved."""
    with session_scope() as db:
        for role, text in turns:
            if text:
                db.add(Turn(session_id=session_id, role=role, text=str(text)[:2000], meta={"kind": "board"}))


def _reply_language(conn, text, given=None):
    """Answer in the language the child just used: the one picked or heard, else the words' script
    ("What is 7 + 5?" -> en, "७ + ५ कितना?" -> hi); only digits ("7 + 5") -> the session's language."""
    lang = languages.base(given)
    if lang in languages.LANGUAGES:
        return lang
    if sum(ch.isalpha() and ch not in "xX" for ch in text or "") >= 2:  # words, not only "7 x 5"
        lang = languages.base(code_switching.label(text))
        if lang in languages.LANGUAGES:
            return lang
    return getattr(conn, "language", None) or "en"


def _load_student(conn):
    with session_scope() as db:
        st = db.get(Student, conn.student_id) if conn.student_id else None
        if st:
            db.expunge(st)
    return st


def _record_board_attempt(session_id, question, answer, expected, correct, evaluator):
    with session_scope() as db:
        s = db.get(TeachingSession, session_id)
        st = db.get(Student, s.student_id) if s else None
        if s and st:
            student_engine.record_attempt(db, s, st, None, question, str(answer), str(expected), 1.0 if correct else 0.0,
                                          correct, evaluator)


def _curriculum_problems(conn):
    """(sums from the student's assigned curricula, the current session's curriculum first; whether any
    curriculum is assigned)."""
    from ..curriculum import service
    with session_scope() as db:
        st = db.get(Student, conn.student_id) if conn.student_id else None
        if not st:
            return [], True
        cids = student_engine.curricula_for(db, st)
        s = db.get(TeachingSession, conn.session_id) if conn.session_id else None
        if s and s.curriculum_id in cids:
            cids = [s.curriculum_id] + [c for c in cids if c != s.curriculum_id]
        nodes = [n for cid in cids for n in service.leaf_nodes_in_order(db, cid)]
        return math_practice.curriculum_problems(nodes), bool(cids)


LESSON_MOVED_ON = {"quiz_question", "teach_show", "teach_close", "lesson_update"}


async def _lesson_sum_board(conn, messages):
    """A lesson or worksheet question that is a sum ("What is 12 + 7?") opens the math board, so the child
    writes the answer with a finger (or says it); hints, the rough sheet and working it out together happen on
    the board. When it is solved the lesson goes on (_board_advance -> TeacherEngine.board_answered).
    When the lesson moves on some other way, its board closes."""
    if "board" not in getattr(conn, "features", ()):
        return
    b = conn.board
    quiz = [m for m in messages if m.get("type") == "quiz_question"
            or (m.get("type") == "teach_show" and (m.get("check") or {}).get("kind") == "sum")]
    q = quiz[-1] if quiz else None
    prob, which = None, None
    if q and q["type"] == "teach_show":  # a step's own question: "What is 23 + 45?"
        prob = math_practice.asked_problem(q["check"]["question"]) or math_practice.parse_problem(q["check"]["question"])
        which = f"step:{q.get('step')}"
    elif q and not q.get("options"):
        prob = math_practice.asked_problem(q.get("text")) or math_practice.parse_problem(q.get("text") or "")
        which = q.get("question_index") or 1
    if b and getattr(b, "lesson", None):
        same = prob and which == b.lesson and b.problem and not b.problem.solved \
            and (b.problem.op, b.problem.a, b.problem.b) == prob
        if same or not any(m.get("type") in LESSON_MOVED_ON for m in messages):
            return  # the same question again, or only talk: the board stays
        conn.board = None
        await conn.send({"type": "board_close", "reason": "lesson"})
        b = None
    if not prob or b:
        return
    st = await asyncio.to_thread(_load_student, conn)
    lang = languages.base(getattr(conn, "language", None)) or "en"
    board = math_practice.MathPractice(st, lang, total=1)
    board.examples = (await asyncio.to_thread(_curriculum_problems, conn))[0]  # rough sheet examples
    board.lesson = which  # which lesson question this board answers: its number, or "step:<n>"
    board.lesson_result = None
    conn.board = board
    show = board.set_problem(*prob).show()
    show["lesson"] = True
    await conn.send(show)


async def _board_start(conn, msg=None, language=None):
    """A practice round ("let's do maths", or the Math button), with sums from the student's curriculum.
    Made-up sums for the child's age only in curiosity mode (turned on by a parent or teacher) or in the fun
    corner (no curriculum assigned yet: teaching/fun.py)."""
    msg = msg or {}
    st = await asyncio.to_thread(_load_student, conn)
    problems, assigned = await asyncio.to_thread(_curriculum_problems, conn)
    lang = languages.base(language or getattr(conn, "language", "en")) or "en"
    if not problems and assigned and not getattr(st, "curiosity_mode", False):
        text = math_practice._say(lang, "none")
        await asyncio.to_thread(_board_turns, conn.session_id, [("teacher", text)])
        await deliver(conn, _board_say(conn, text, "thinking"), lang)
        return
    level = msg.get("level")
    conn.board = math_practice.MathPractice(st, lang, level=int(level) if str(level or "").isdigit() else None,
                                            total=max(1, min(10, int(msg.get("count") or math_practice.ROUND))),
                                            problems=problems)
    p = conn.board.next_problem()
    await conn.send(p.show())
    text = conn.board.say("start") + " " + conn.board.question_text()
    await asyncio.to_thread(_board_turns, conn.session_id, [("teacher", text)])
    await deliver(conn, _board_say(conn, text, "happy"), conn.board.language)


async def _board_problem(conn, op, a, b, speak=True, language=None):
    """One problem the child or the teacher asked ("what is 7 + 5?"), on the board: the answer is worked
    out here, never by the language model. Returns the board problem."""
    language = language or getattr(conn, "language", None) or "en"
    if not (conn.board and conn.board.single):
        st = await asyncio.to_thread(_load_student, conn)
        conn.board = math_practice.MathPractice(st, language, total=1)
        conn.board.examples = (await asyncio.to_thread(_curriculum_problems, conn))[0]  # rough sheet examples
    conn.board.language = languages.base(language) or "en"
    p = conn.board.set_problem(op, a, b)
    await conn.send(p.show())
    if speak:
        text = (conn.board.say("solve") + " " if "board" in conn.features else "") + conn.board.question_text()
        await asyncio.to_thread(_board_turns, conn.session_id, [("teacher", text)])
        await deliver(conn, _board_say(conn, text, "happy"), conn.board.language)
    return p


async def _board_from_teacher(conn, out):
    """The AI teacher asked a sum while chatting ("Great! Now, what is 5 + 2?"): open the board with it,
    so the child writes the answer. Lesson quiz questions keep their own answer flow."""
    if conn.board or "board" not in conn.features or any(m.get("type") in ("quiz_question", "teach_show") for m in out):
        return
    said = [m for m in out if m.get("type") == "teacher_response" and m.get("text")]
    prob = math_practice.asked_problem(said[-1]["text"]) if said else None
    if not prob or await asyncio.to_thread(_lesson_on_board, conn.session_id):
        return
    await _board_problem(conn, *prob, speak=False, language=_reply_language(conn, said[-1]["text"]))
    said[-1]["text"] += " " + conn.board.say("your_turn")


async def _board_send_outcome(conn, status, read=None, reading=None, evaluator="board", dont_know=False):
    b = conn.board
    p = b.problem
    walking = p.walk is not None  # a small step of working it out together, not an answer to the whole sum
    msgs, text, emotion = b.outcome(status, read, reading, dont_know=dont_know)
    if getattr(b, "lesson", None):
        if p.solved and b.lesson_result is None:  # the lesson saves it (with its lesson) when it goes on
            b.lesson_result = (read, status == "correct" and not walking)
    elif status in ("correct", "wrong", "mirrored") and (not walking or p.solved):
        # worked out together step by step: saved as practised, not as answered alone
        await asyncio.to_thread(_record_board_attempt, conn.session_id, p.expression, read, p.answer,
                                status == "correct" and not walking, "board-walk" if walking else evaluator)
    for m in msgs:
        await conn.send(m)
    if status in ("correct", "wrong", "mirrored"):
        await asyncio.to_thread(_board_turns, conn.session_id, [("student", read), ("teacher", text)])
    if any(m.get("next") for m in msgs) and "board" not in conn.features:
        # a client without a board (older robot firmware): carry on by voice
        text += " " + await _board_advance(conn, speak=False)
    await deliver(conn, _board_say(conn, text, emotion), b.language)


async def _board_advance(conn, speak=True):
    """Next problem, or the end of the round. Returns the text to say."""
    b = conn.board
    if getattr(b, "lesson", None):  # a lesson's sum is solved: the board closes and the lesson goes on
        conn.board = None
        await conn.send({"type": "board_close", "reason": "lesson"})
        read, correct = b.lesson_result or (b.problem.expected if b.problem else None, False)
        out = await asyncio.to_thread(_run_teacher, conn.session_id, "board_answered", b.lesson, read, correct)
        await deliver(conn, out, b.language)
        return ""
    if b.finished:
        text = b.summary_text()
        await conn.send({"type": "board_close", "reason": "finished",
                         "summary": {"correct": b.correct, "total": b.total, "level": b.level}})
        conn.board = None
    else:
        p = b.next_problem()
        await conn.send(p.show())
        text = b.question_text()
    if speak and text:
        await deliver(conn, _board_say(conn, text, "happy" if conn.board is None else "speaking"), b.language)
    return text


async def _board_answer(conn, msg):
    b = conn.board
    if not b or not b.problem or msg.get("board_id") != b.problem.id or b.problem.solved:
        await conn.error("board_not_open", "No open board problem with this board_id")
        return
    strokes = msg.get("strokes")
    try:
        assert isinstance(strokes, list) and len(strokes) <= MAX_STROKES
        assert sum(len(s) for s in strokes) <= MAX_POINTS
        strokes = [[[float(v) for v in pt[:3]] for pt in s] for s in strokes]
    except (AssertionError, TypeError, ValueError):
        await conn.error("bad_strokes", f"strokes: up to {MAX_STROKES} lists of [x, y(, t)] points, {MAX_POINTS} in all")
        return
    await _stop_speaking(conn)
    await conn.send(expression("thinking"))
    try:
        status, reading = await asyncio.to_thread(b.judge_strokes, strokes)
    except handwriting.HandwritingUnavailable as exc:
        log.warning("handwriting: %s", exc)
        await conn.send({"type": "board_result", "board_id": b.problem.id, "status": "unavailable", "clear": False})
        await deliver(conn, _board_say(conn, "I can't read writing right now. Please tell me the answer.", "concerned"),
                      b.language)
        return
    await _board_send_outcome(conn, status, reading["text"], reading, "board-handwriting")


async def _board_confirm(conn, msg):
    b = conn.board
    if not b or not b.problem or b.problem.pending_confirm is None or msg.get("board_id") != b.problem.id:
        return
    read, b.problem.pending_confirm = b.problem.pending_confirm, None
    if msg.get("yes"):
        await _board_send_outcome(conn, b.judge_value(int(read)), read, None, "board-handwriting")
    else:
        await _board_send_outcome(conn, "unreadable")


async def _board_next(conn, msg):
    """The client showed the result (and Mab Cat finished speaking): next problem or the end."""
    b = conn.board
    if b and b.problem and b.problem.solved and (msg or {}).get("board_id") in (None, b.problem.id):
        await _board_advance(conn)


async def _board_close(conn, reason):
    b, conn.board = conn.board, None
    if not b:
        return
    if getattr(b, "lesson", None):  # the lesson's question stays: the child can still say the answer
        await conn.send({"type": "board_close", "reason": reason})
        return
    await conn.send({"type": "board_close", "reason": reason,
                     "summary": {"correct": b.correct, "total": b.done, "level": b.level}})
    await deliver(conn, _board_say(conn, b.say("stop"), "happy"), b.language)


async def _board_text(conn, text, input_kind="text", language=None, allow_start=True):
    """Typed or spoken words for the board. Returns True when the board handled them:
    - a problem is open: an answer ("7", "4 plus 3 is 7"), yes/no for "Did you write 7?", "stop";
      reading the problem aloud ("4 plus 3...") is thinking, not an answer: Mab Cat waits;
    - a problem ("what is 7 + 5?", "3 x 4") opens the board with it;
    - "let's do maths" starts a practice round."""
    b = conn.board
    if not b and "teach" in conn.features and await asyncio.to_thread(_lesson_on_board, conn.session_id):
        return False  # in a lesson the child's words go to the lesson
    asked = math_practice.parse_problem(text)
    if b and b.problem and not b.problem.solved:
        yes = math_practice.yes_no(text) if b.problem.pending_confirm is not None else None
        if yes is not None:
            await _board_confirm(conn, {"board_id": b.problem.id, "yes": yes})
            return True
        if math_practice.wants_stop(text):
            await _board_close(conn, "stopped")
            return True
        lang = _reply_language(conn, text, language)
        if conv_intents.thinking(text):  # "let me think", "umm": not an answer; Mab Cat waits and listens
            from ..conversation import phrases
            say = phrases.text(lang, "thinking_ok")
            await asyncio.to_thread(_board_turns, conn.session_id, [("student", text), ("teacher", say)])
            await deliver(conn, _board_say(conn, say, "happy") + [expression("listening")], lang)
            return True
        reply = math_practice.read_reply(text)
        if reply["answer"] is None and DONT_KNOW.search(text):  # stuck: the next help, never the answer straight away
            b.problem.pending_confirm = None
            await _board_send_outcome(conn, "wrong", "", None, f"board-{input_kind}", dont_know=True)
            return True
        if reply["answer"] is None and reply["problem"]:
            if b.single and asked and asked != (b.problem.op, b.problem.a, b.problem.b) and not b.problem.walk:
                await _board_problem(conn, *asked, language=_reply_language(conn, text, language))  # that one now
            return True  # reading the problem aloud: wait for the answer
        if reply["answer"] is not None:
            n = reply["answer"]
            b.problem.pending_confirm = None
            await _board_send_outcome(conn, b.judge_value(n), str(n), None, f"board-{input_kind}")
            return True
        return False
    if asked and (not b or (b.single and b.problem and b.problem.solved)):
        await _board_problem(conn, *asked, language=_reply_language(conn, text, language))
        return True
    if allow_start and not b and math_practice.wants_math(text):
        await _board_start(conn, language=_reply_language(conn, text, language))
        return True
    return False


async def _start_voice_audio(conn, msg):
    """audio_start on the Pipecat pipeline: check voice consent, then listen."""
    with session_scope() as db:
        st, err = _student_ok(db, conn.device_id, msg.get("student_id") or conn.student_id, need_audio=True)
        if err:
            await conn.error(*err)
            return
        db.expunge(st)
    fmt = msg.get("audio_format", "pcm_s16le")
    sr, ch = int(msg.get("sample_rate", 16000)), int(msg.get("channels", 1))
    if fmt not in AUDIO_FORMATS or not 8000 <= sr <= 48000 or not 1 <= ch <= 8:
        await conn.error("bad_audio", "Unsupported audio format, sample_rate (8000-48000) or channels (1-8)")
        return
    conn.voice.student = st
    conn.voice.stt_language = msg.get("language", "auto")
    conn.voice.provider = msg.get("provider")
    conn.voice_audio = {"sample_rate": sr, "channels": ch, "audio_format": fmt}
    await conn.send({"type": "audio_ready", "session_id": conn.voice.id, "stream_id": int(msg.get("stream_id", 0)),
                     "sample_rate_in": sr, "internal_format": "pcm_s16le 16 kHz mono", "vad": "silero (pipecat)",
                     "end_of_utterance_ms": int(settings.VAD_STOP_SECS * 1000), "pipeline": "pipecat"})


async def _start_audio(conn, msg, forward):
    with session_scope() as db:
        st, err = _student_ok(db, conn.device_id, msg.get("student_id") or conn.student_id, need_audio=True)
        if err:
            await conn.error(*err)
            return None
        db.expunge(st)

    on_final = _make_on_final(conn, forward)
    target = conn if conn.kind == "teach" else hub.teaching_session(conn.device_id)

    conn.audio = AudioSession(conn.send, conn.device_id, st, sample_rate=msg.get("sample_rate", 16000),
                              channels=msg.get("channels", 1), audio_format=msg.get("audio_format", "pcm_s16le"),
                              language=msg.get("language", "auto"), provider=msg.get("provider"), on_final=on_final,
                              session_id=msg.get("session_id"))
    if target and target.langs:
        conn.audio.choose = target.langs.stt_language  # transcribe in the conversation language
    await conn.send({"type": "session_ready" if conn.kind == "audio" else "audio_ready", "session_id": conn.audio.id,
                     "stream_id": int(msg.get("stream_id", 0)), "sample_rate_in": conn.audio.sr,
                     "internal_format": "pcm_s16le 16 kHz mono", "vad": conn.audio.vad.name,
                     "end_of_utterance_ms": settings.END_OF_UTTERANCE_MS})
    return conn.audio


# ------------------------------------------------------------- audio socket
@router.websocket("/ws/mabcat/audio/{device_id}")
async def audio_ws(ws: WebSocket, device_id: str):
    await ws.accept()
    ident, err = await _authenticate(ws, device_id)
    if not ident:
        await ws.send_text(json.dumps({"type": "transcription_error", "code": err, "message": "Authentication failed"}))
        await ws.close(code=4401)
        return
    conn = Conn(ws, device_id, "audio")
    conn.student_id = ident["student_id"]
    hub.add(device_id, conn)
    await conn.send({"type": "connected", "device_id": device_id, "protocol": protocol.PROTOCOL_VERSION})
    try:
        while True:
            try:
                data = await asyncio.wait_for(ws.receive(), timeout=settings.HEARTBEAT_S * 3)
            except asyncio.TimeoutError:
                break
            if data.get("type") == "websocket.disconnect":
                break
            try:
                if data.get("bytes") is not None:
                    if not conn.audio:
                        await conn.send({"type": "transcription_error", "code": "no_session", "message": "Send session_start first"})
                        continue
                    kind, _, seq, payload = protocol.unpack(data["bytes"])
                    if kind == protocol.KIND_MIC:
                        await conn.audio.feed(payload, seq)
                    continue
                msg = json.loads(data.get("text") or "{}")
                t = msg.get("type")
                if t == "heartbeat":
                    await conn.send({"type": "heartbeat_ack", "server_time": time.time()})
                elif t == "session_start":
                    if conn.audio:
                        await conn.audio.stop()
                    await _start_audio(conn, msg, forward=msg.get("forward_to_teacher", True))
                elif t == "audio_chunk":
                    if conn.audio:
                        await conn.audio.feed(protocol.b64_audio(msg), msg.get("sequence"))
                elif t == "speech_detected":
                    pass  # client-side VAD hint; the server runs its own VAD
                elif t == "speech_ended":
                    if conn.audio:
                        await conn.audio.speech_ended()
                elif t == "playback_started" and conn.audio:
                    conn.audio.robot_speaking = True
                elif t == "playback_finished" and conn.audio:
                    conn.audio.robot_speaking = False
                elif t == "session_stop":
                    if conn.audio:
                        await conn.audio.stop()
                        await conn.send({"type": "session_stopped", **conn.audio.stats()})
                        conn.audio = None
                else:
                    await conn.send({"type": "transcription_error", "code": "unknown_type", "message": f"Unknown type {t!r}"})
            except (protocol.FrameError, AudioError, ValueError) as exc:
                await conn.send({"type": "transcription_error", "code": "bad_input", "message": str(exc)})
    except WebSocketDisconnect:
        pass
    finally:
        conn.closed = True
        hub.remove(device_id, conn)
        if conn.audio:
            await conn.audio.stop()


# ------------------------------------------------------------ lessons on the robot, started from the dashboard
@router.post("/api/v1/devices/{device_id}/teach", tags=["devices"])
async def teach_on_robot(device_id: str, body: dict, user=Depends(current_user)):
    """Start a lesson on the robot itself (its own connection and screen), e.g. from the console's lesson
    library: {"node_id": "...", "course": false}. The robot must be online with a teaching session; the
    lesson must be in a curriculum assigned to the student it teaches."""
    with session_scope() as db:
        d = db.get(Device, device_id)
        if not d or not d.enabled or not (d.owner_id == user.id or user.role == "admin"):
            raise HTTPException(404, "Robot not found")
        audit(db, user.id, "robot.teach", device_id, node=str(body.get("node_id") or ""))
    robot = next((c for c in hub.peers(device_id, "teach") if c.is_robot and c.session_id and not c.closed), None)
    if not robot:
        raise HTTPException(409, "The robot is not connected (switch it on and wait for its face), or it has no "
                                 "teaching session yet")
    out = await _start_lesson(robot, body.get("node_id"), bool(body.get("course")))
    err = next((m for m in out if m.get("type") == "error"), None)
    if err:
        raise HTTPException(400, err.get("message") or err.get("code"))
    return {"ok": True, "device_id": device_id, "session_id": robot.session_id,
            "board": "teach" in robot.features,
            "title": next((m.get("title") for m in out if m.get("type") == "lesson_update"), None)}


# ------------------------------------------------------------- real-time diagnostics (developer, admin)
@router.get("/api/v1/diagnostics/realtime", tags=["diagnostics"])
def realtime_diagnostics(limit: int = 50, user: User = Depends(current_user)):
    """Per-stage latency of recent turns (STT, first text, first audio, total), barge-in time, curriculum
    search time, live connections and message counters. No child's words or names."""
    if user.role not in ("admin", "developer"):
        raise HTTPException(403, "Requires role: developer")
    from sqlalchemy import select as _select
    from ..models import RetrievalLog
    out = realtime.summary(max(1, min(limit, 500)))
    with session_scope() as db:
        rows = db.execute(_select(RetrievalLog.latency_ms, RetrievalLog.status).order_by(RetrievalLog.id.desc())
                          .limit(500)).all()
    out["retrieval_ms"] = realtime._stats([r[0] for r in rows])
    out["retrieval_status"] = {k: sum(1 for r in rows if r[1] == k) for k in {r[1] for r in rows}}
    out["live"] = {"devices": sum(1 for v in hub.conns.values() if v),
                   "connections": sum(len(v) for v in hub.conns.values()),
                   "robots": sum(1 for v in hub.conns.values() for c in v if c.is_robot),
                   "teaching_sessions": sum(1 for v in hub.conns.values() for c in v if c.kind == "teach" and c.session_id),
                   "voice_pipelines": sum(1 for v in hub.conns.values() for c in v if c.voice)}
    return out
