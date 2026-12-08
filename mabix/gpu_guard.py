"""Lessons first: video jobs give way while a child is being taught (Master spec Phase 6).

Speech (speech-to-text, the voices, the language model) and video generation share one GPU. A long diffusion
job could slow a lesson, or run the card out of memory in the middle of one. So:

- MabCat marks lesson activity (`touch`) on every turn of a teaching session: what the child says, types or taps,
  and what Mab Cat says. A robot resting in standby does not count.
- While a lesson was active in the last MABIX_LESSON_QUIET_SECONDS (default 90), the job worker starts no new
  job, and frees the loaded diffusion model so the GPU memory goes back to speech.
- A job already running pauses at its next checkpoint (between scenes, between stages) and goes on by itself when
  the lessons are quiet. Cancelling still works while it waits.
- MABIX_VIDEO_DURING_LESSONS=run turns this off (a machine with two GPUs, or no lessons on it).
  MABIX_VIDEO_MAX_WAIT_MINUTES (default 0 = no limit) lets a waiting job go on after that long.

Teaching never waits for video: `touch` only stores a time.
"""
import os
import threading
import time

_lock = threading.Lock()
_last = {}  # session id -> time of its last turn


def _quiet_seconds():
    try:
        return max(5.0, float(os.environ.get("MABIX_LESSON_QUIET_SECONDS", "90")))
    except ValueError:
        return 90.0


def enabled():
    return os.environ.get("MABIX_VIDEO_DURING_LESSONS", "wait").strip().lower() != "run"


def touch(session_id):
    """A lesson turn happened (called by MabCat; never blocks)."""
    if session_id:
        with _lock:
            _last[session_id] = time.monotonic()


def ended(session_id):
    with _lock:
        _last.pop(session_id, None)


def active_lessons(now=None):
    """Sessions with a turn in the last quiet window (old ones are forgotten)."""
    now = time.monotonic() if now is None else now
    window = _quiet_seconds()
    with _lock:
        for sid in [s for s, t in _last.items() if now - t > window]:
            _last.pop(sid, None)
        return len(_last)


def lesson_busy():
    return enabled() and active_lessons() > 0


def status():
    return {"policy": "wait" if enabled() else "run", "active_lessons": active_lessons(),
            "quiet_seconds": _quiet_seconds(), "max_wait_minutes": _max_wait()}


def _max_wait():
    try:
        return max(0.0, float(os.environ.get("MABIX_VIDEO_MAX_WAIT_MINUTES", "0")))
    except ValueError:
        return 0.0


def wait_for_quiet(ctx, poll=1.0):
    """Called at a job's checkpoints: waits while a lesson is active (cancel still works). Returns seconds waited."""
    if not lesson_busy():
        return 0.0
    start, limit = time.monotonic(), _max_wait() * 60
    ctx.log("Paused: a lesson is in progress (the GPU is kept for speech)")
    ctx.progress(_progress_of(ctx), "Paused while a lesson is in progress…")
    while lesson_busy():
        ctx.check_cancel(wait=False)
        if limit and time.monotonic() - start >= limit:
            ctx.log("Waited the longest allowed; going on during the lesson")
            break
        time.sleep(poll)
    waited = time.monotonic() - start
    ctx.log(f"Resumed after {waited:.0f} s")
    ctx.progress(_progress_of(ctx), "Resuming…")
    return waited


def _progress_of(ctx):
    try:
        from . import repo
        return (repo.get_job(ctx.id) or {}).get("progress") or 0
    except Exception:
        return 0
