"""Learning state for a lesson, from what the camera sees and how the answers are going.

A face alone never decides: "frustrated" and "confused" need a wrong answer or an "I don't know" as well, and a
state must hold for two readings in a row before it changes (hysteresis). The teacher reads current(), which is
None when there is no fresh reading (no camera, a fault, the worker down, older than FRESH_S): then it teaches
from the answers alone, exactly as without a camera.

The child is never told what the camera read ("you look sad" is never said). States are not kept in history."""
import threading
import time
from collections import deque

FRESH_S = 10.0
WINDOW_S = 10.0
AWAY_S = 10.0
LOOK_AWAY = 0.6       # share of the window looking away -> distracted
UPSET = 0.35
PUZZLED = 0.30

STATES = ("engaged", "present", "writing", "confused", "frustrated", "distracted", "away")
_lock = threading.Lock()
_sessions = {}


class _S:
    def __init__(self):
        self.obs = deque()
        self.state, self.since, self.updated = None, None, None
        self.candidate, self.count = None, 0
        self.last_face = None
        self.started = None


def _mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def classify(obs, now, last_face, started, struggles, affect=True):
    """The state for a window of observations [(t, labels)]; struggles = recent wrong answers + "I don't know"s."""
    if not obs:
        return None
    seen_since = last_face if last_face is not None else started
    if seen_since is not None and now - seen_since >= AWAY_S:
        return "away"
    faces = [o for _, o in obs if (o.get("faces") or 0) > 0]
    if not faces:
        return None  # not long enough without a face to say "away", nothing else to say
    if not affect:
        return "present"
    if sum(1 for o in faces if o.get("writing")) * 2 > len(faces):
        return "writing"
    looks = [o.get("looking") for o in faces if o.get("looking")]
    if looks and sum(1 for x in looks if x == "away") / len(looks) >= LOOK_AWAY:
        return "distracted"
    cue = lambda k: _mean([float((o.get("cues") or {}).get(k) or 0) for o in faces])  # noqa: E731
    if cue("upset") >= UPSET and struggles >= 2:
        return "frustrated"
    if cue("puzzled") >= PUZZLED and struggles >= 1:
        return "confused"
    return "engaged"


def update(session_id, labels, struggles=0, affect=True, now=None):
    """Add one reading from the vision worker. Returns the state after it (or None)."""
    now = time.monotonic() if now is None else now
    with _lock:
        s = _sessions.setdefault(session_id, _S())
        if s.started is None:
            s.started = now
        s.obs.append((now, labels or {}))
        while s.obs and now - s.obs[0][0] > WINDOW_S:
            s.obs.popleft()
        if (labels or {}).get("faces"):
            s.last_face = now
        new = classify(list(s.obs), now, s.last_face, s.started, struggles, affect)
        s.updated = now
        if new == s.state:
            s.candidate, s.count = None, 0
        elif new is not None:
            if new == s.candidate:
                s.count += 1
            else:
                s.candidate, s.count = new, 1
            if s.count >= 2 or s.state is None or new == "away":
                s.state, s.since, s.candidate, s.count = new, now, None, 0
        return s.state


def current(session_id, now=None):
    """The state now, or None when there is no fresh reading (teach from the answers alone)."""
    if not session_id:
        return None
    now = time.monotonic() if now is None else now
    with _lock:
        s = _sessions.get(session_id)
        if not s or s.updated is None or now - s.updated > FRESH_S:
            return None
        return s.state


def snapshot(session_id, now=None):
    now = time.monotonic() if now is None else now
    with _lock:
        s = _sessions.get(session_id)
        if not s:
            return None
        faces = [o for _, o in s.obs if (o.get("faces") or 0) > 0]
        return {"state": s.state if s.updated and now - s.updated <= FRESH_S else None,
                "for_s": None if s.since is None else round(now - s.since),
                "readings": len(s.obs), "face_share": round(len(faces) / len(s.obs), 2) if s.obs else 0}


def forget(session_id):
    with _lock:
        _sessions.pop(session_id, None)


def stale(session_id):
    """Drop the readings (the camera went wrong): current() is None until fresh ones come."""
    with _lock:
        s = _sessions.get(session_id)
        if s:
            s.updated = None
