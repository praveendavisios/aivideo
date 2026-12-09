"""Real-time diagnostics for the teaching socket: turn ids, the message envelope and per-stage latency.

Every JSON message the server sends carries, besides its own fields (unchanged, so the robot firmware and the
consoles keep working):
  seq         per-connection sequence number, +1 per JSON message (binary audio frames have their own)
  message_id  "<connection>-<seq>", unique on this server
  ts          server time (epoch seconds, ms precision)
  turn_id     the child turn it answers, when there is one
A client may send "message_id" with its own messages: a repeated id within the last 256 is ignored (a resend
after a reconnect is not answered twice).

A turn starts with each child message or final transcript and records, in ms from its start:
  stt_ms           end of the child's speech -> final transcript (voice only)
  first_text_ms    first teacher text sent (teacher_response, quiz_question, answer_evaluation, teach_show)
  first_audio_ms   first speech of the reply sent (tts_audio_start / tts_sentence)
  total_ms         until the next turn or the end of the session
Barge-in: interrupt received -> speech stopped and interrupt_ack sent (barge_in_ms).
Finished turns are kept in memory (the last 500) for GET /api/v1/diagnostics/realtime. Text is never stored here.
"""
import itertools
import statistics
import time
import uuid
from collections import deque

_conn_ids = itertools.count(1)
TURNS = deque(maxlen=500)
BARGE_INS = deque(maxlen=200)
COUNTERS = {"duplicates_ignored": 0, "messages_out": 0, "turns": 0}
TEXT_TYPES = {"teacher_response", "quiz_question", "answer_evaluation", "teach_show", "board_show"}
AUDIO_TYPES = {"tts_audio_start", "tts_sentence"}
STAGES = ("stt_ms", "first_text_ms", "first_audio_ms", "total_ms")


class Tracker:
    """One per WebSocket connection."""

    def __init__(self):
        self.conn_id = f"c{next(_conn_ids)}"
        self.seq = 0
        self.turn = None
        self.seen = deque(maxlen=256)
        self.session_id = None

    # ---- outgoing envelope
    def stamp(self, msg, session_id=None):
        self.seq += 1
        COUNTERS["messages_out"] += 1
        msg.setdefault("seq", self.seq)
        msg.setdefault("message_id", f"{self.conn_id}-{self.seq}")
        msg.setdefault("ts", round(time.time(), 3))
        if self.turn:
            msg.setdefault("turn_id", self.turn["turn_id"])
            t = msg.get("type")
            if t in TEXT_TYPES:
                self.mark("first_text_ms")
            elif t in AUDIO_TYPES:
                self.mark("first_audio_ms")
        return msg

    # ---- incoming
    def duplicate(self, msg):
        mid = msg.get("message_id")
        if not mid:
            return False
        if mid in self.seen:
            COUNTERS["duplicates_ignored"] += 1
            return True
        self.seen.append(mid)
        return False

    # ---- turns
    def begin(self, kind, session_id=None, input_kind="text", stt_ms=None):
        self.finish()
        COUNTERS["turns"] += 1
        self.turn = {"turn_id": f"t_{uuid.uuid4().hex[:10]}", "kind": kind, "input": input_kind,
                     "session_id": session_id, "t0": time.perf_counter(), "at": time.time(), "marks": {}}
        if stt_ms is not None:
            self.turn["marks"]["stt_ms"] = int(stt_ms)
        return self.turn["turn_id"]

    def mark(self, name):
        if self.turn and name not in self.turn["marks"]:
            self.turn["marks"][name] = int((time.perf_counter() - self.turn["t0"]) * 1000)

    def finish(self):
        t, self.turn = self.turn, None
        if t:
            t["marks"]["total_ms"] = int((time.perf_counter() - t["t0"]) * 1000)
            TURNS.append({k: v for k, v in t.items() if k != "t0"})


def barge_in(ms, reason, session_id=None):
    BARGE_INS.append({"ms": int(ms), "reason": reason, "session_id": session_id, "at": time.time()})


def _stats(values):
    v = sorted(x for x in values if x is not None)
    if not v:
        return {"n": 0}
    p95 = v[min(len(v) - 1, int(round(0.95 * (len(v) - 1))))]
    return {"n": len(v), "p50": int(statistics.median(v)), "p95": int(p95), "max": int(v[-1])}


def summary(limit=50):
    turns = list(TURNS)
    by_stage = {s: _stats([t["marks"].get(s) for t in turns]) for s in STAGES}
    by_input = {k: _stats([t["marks"].get("first_audio_ms") or t["marks"].get("first_text_ms")
                           for t in turns if t["input"] == k]) for k in ("voice", "text")}
    return {"stages": by_stage, "first_reply_by_input": by_input, "barge_in_ms": _stats([b["ms"] for b in BARGE_INS]),
            "counters": dict(COUNTERS), "recent_turns": turns[-limit:][::-1], "recent_barge_ins": list(BARGE_INS)[-20:][::-1]}


def reset():
    TURNS.clear()
    BARGE_INS.clear()
    for k in COUNTERS:
        COUNTERS[k] = 0
