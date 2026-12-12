"""The vision worker (mabixai/vision_worker, its own process and venv) over HTTP.

Never blocks teaching: 1 s timeout, and a circuit breaker so a worker that is down is not asked again for a minute.
3 failures in a row open the breaker; after OPEN_S one trial frame is sent; a success closes it again."""
import os
import threading
import time

import requests

TIMEOUT_S = float(os.environ.get("MABCAT_VISION_TIMEOUT_S", "1.0"))
FAILS_TO_OPEN = 3
OPEN_S = 60.0


class Breaker:
    def __init__(self, fails=FAILS_TO_OPEN, open_s=OPEN_S, clock=time.monotonic):
        self.fails_to_open, self.open_s, self.clock = fails, open_s, clock
        self.fails, self.opened_at, self.trial = 0, None, False
        self.lock = threading.Lock()

    @property
    def state(self):
        if self.opened_at is None:
            return "closed"
        return "half_open" if self.clock() - self.opened_at >= self.open_s else "open"

    def allow(self):
        with self.lock:
            st = self.state
            if st == "closed":
                return True
            if st == "half_open" and not self.trial:
                self.trial = True  # one trial frame
                return True
            return False

    def success(self):
        with self.lock:
            self.fails, self.opened_at, self.trial = 0, None, False

    def failure(self):
        with self.lock:
            self.fails += 1
            if self.trial or self.fails >= self.fails_to_open:
                self.opened_at, self.trial = self.clock(), False


class VisionClient:
    def __init__(self, url=None, token=None, timeout=TIMEOUT_S, breaker=None):
        self.url = (url or os.environ.get("MABCAT_VISION_URL", "http://127.0.0.1:8020")).rstrip("/")
        self.token = token if token is not None else os.environ.get("MABCAT_VISION_TOKEN", "")
        self.timeout = timeout
        self.breaker = breaker or Breaker()
        self.last_error = ""
        self.last_ms = None

    @property
    def down(self):
        return self.breaker.state == "open"

    def analyze(self, jpeg: bytes, mode: str):
        """The worker's labels for one frame ({"faces", "face", "hands", "cues", ...}), or None (worker down,
        slow, or breaker open). Called in a thread (asyncio.to_thread)."""
        if not self.breaker.allow():
            return None
        headers = {"Content-Type": "image/jpeg", "X-Mode": mode}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        t0 = time.monotonic()
        try:
            r = requests.post(f"{self.url}/analyze", data=jpeg, headers=headers, timeout=self.timeout)
            r.raise_for_status()
            out = r.json()
        except Exception as exc:  # noqa: BLE001 - down, slow, or a bad answer: teach without it
            self.last_error = f"{exc.__class__.__name__}: {exc}"[:200]
            self.breaker.failure()
            return None
        self.last_ms = round((time.monotonic() - t0) * 1000)
        self.breaker.success()
        self.last_error = ""
        return out if isinstance(out, dict) else None

    def objects(self, jpeg: bytes):
        """Show and tell: [{"name", "score", "source"}] for one photo, or None. Slower than a frame (two models):
        up to 4 s, and it does not count against the breaker (a slow first load is not a dead worker)."""
        if self.down:
            return None
        headers = {"Content-Type": "image/jpeg"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            r = requests.post(f"{self.url}/objects", data=jpeg, headers=headers, timeout=max(4.0, self.timeout))
            r.raise_for_status()
            return (r.json() or {}).get("objects") or []
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{exc.__class__.__name__}: {exc}"[:200]
            return None

    def health(self):
        try:
            r = requests.get(f"{self.url}/health", timeout=self.timeout,
                             headers={"Authorization": f"Bearer {self.token}"} if self.token else {})
            return r.json() if r.ok else {"ok": False, "status": r.status_code}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": exc.__class__.__name__}

    def info(self):
        return {"url": self.url, "breaker": self.breaker.state, "last_error": self.last_error, "last_ms": self.last_ms}


_client = None


def get():
    global _client
    if _client is None:
        _client = VisionClient()
    return _client


def set_client(c):  # tests
    global _client
    _client = c
