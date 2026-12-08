"""Lessons first (mabix/gpu_guard.py): a video job does not start, and a running one pauses, while a child is taught."""
import threading
import time

from mabix import gpu_guard


class Ctx:
    def __init__(self):
        self.id, self.logs, self.stages, self.cancel = 0, [], [], False

    def log(self, m):
        self.logs.append(m)

    def progress(self, pct, stage=None):
        self.stages.append(stage)

    def check_cancel(self, wait=True):
        if self.cancel:
            raise RuntimeError("cancelled")


def test_a_lesson_turn_makes_video_wait_and_quiet_lets_it_go(monkeypatch):
    monkeypatch.setenv("MABIX_LESSON_QUIET_SECONDS", "5")
    gpu_guard._last.clear()
    assert not gpu_guard.lesson_busy()
    gpu_guard.touch("ses_a")
    assert gpu_guard.lesson_busy() and gpu_guard.status()["active_lessons"] == 1
    assert gpu_guard.active_lessons(now=time.monotonic() + 6) == 0  # quiet for longer than the window: forgotten
    gpu_guard.touch("ses_a")
    ctx = Ctx()
    threading.Timer(0.3, gpu_guard.ended, args=("ses_a",)).start()
    waited = gpu_guard.wait_for_quiet(ctx, poll=0.05)
    assert waited >= 0.25 and "Paused while a lesson is in progress…" in ctx.stages and "Resuming…" in ctx.stages


def test_cancel_works_while_waiting_and_the_policy_can_be_off(monkeypatch):
    gpu_guard._last.clear()
    gpu_guard.touch("ses_b")
    ctx = Ctx()
    ctx.cancel = True
    try:
        gpu_guard.wait_for_quiet(ctx, poll=0.01)
        raise AssertionError("not cancelled")
    except RuntimeError:
        pass
    monkeypatch.setenv("MABIX_VIDEO_DURING_LESSONS", "run")
    assert not gpu_guard.lesson_busy() and gpu_guard.wait_for_quiet(Ctx()) == 0.0
    monkeypatch.delenv("MABIX_VIDEO_DURING_LESSONS")
    monkeypatch.setenv("MABIX_VIDEO_MAX_WAIT_MINUTES", "0.001")  # waits at most ~0.06 s, then goes on
    assert gpu_guard.wait_for_quiet(Ctx(), poll=0.01) < 1
    gpu_guard._last.clear()


def test_the_job_worker_starts_no_job_during_a_lesson(monkeypatch):
    from mabix import jobs
    started = []
    monkeypatch.setattr(jobs.repo, "next_queued_job", lambda: {"id": 1, "kind": "x"})
    monkeypatch.setattr(jobs, "_run", lambda job: started.append(job) or (_ for _ in ()).throw(SystemExit))
    monkeypatch.setattr(jobs, "_free_gpu", lambda: started.append("freed"))
    gpu_guard._last.clear()
    gpu_guard.touch("ses_c")
    monkeypatch.setattr(jobs._wake, "wait", lambda timeout=None: (_ for _ in ()).throw(SystemExit))
    try:
        jobs._loop()
    except SystemExit:
        pass
    assert started == ["freed"]  # waited, GPU memory given back, nothing started
    gpu_guard._last.clear()
    monkeypatch.setattr(jobs._wake, "wait", lambda timeout=None: None)
    try:
        jobs._loop()
    except SystemExit:
        pass
    assert started[-1] == {"id": 1, "kind": "x"}  # quiet: the job runs


def test_a_lesson_marks_activity_and_health_shows_it(client, home):
    from mabixai.tests.test_conversation import open_session, send, until_said, end
    gpu_guard._last.clear()
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="hello", input="text")
        until_said(ws)
        assert gpu_guard.active_lessons() >= 1
        h = client.get("/api/v1/health").json()["video_jobs"]
        assert h["policy"] == "wait" and h["active_lessons"] >= 1
        end(ws)
    assert gpu_guard.active_lessons() == 0  # the session ended


from mabixai.tests.test_conversation import app, client, home  # noqa: E402,F401
