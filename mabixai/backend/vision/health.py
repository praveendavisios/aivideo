"""Camera faults: what is wrong, since when, and what a parent can do about it.

A fault never stops a lesson. It switches the camera's part off (the teacher uses answers only), shows on the
parent's portal with a fix hint, sends one notification a day per fault, and is listed on /diagnostics/vision."""
import time
from collections import deque

FAULTS = {
    "offline": ("Camera not connected",
                "Check the camera's power cable and that it is on the same Wi-Fi as Mab Cat, then press Test camera."),
    "sensor_error": ("Camera sensor not found",
                     "Turn the camera off, re-seat the ribbon cable (contacts facing the board, latch closed), turn it on."),
    "capture_error": ("Camera stops giving pictures",
                      "Re-seat the ribbon cable and check the 5 V supply, then press Test camera."),
    "dark": ("Picture too dark", "Turn on a light, or face Mab Cat towards the room."),
    "overexposed": ("Picture too bright", "Turn Mab Cat away from a window or a lamp."),
    "frozen": ("Picture not changing", "Restart the camera: unplug it for 5 seconds."),
    "blurry": ("Picture blurry", "Wipe the lens gently and check the camera is fixed firmly."),
    "slow": ("Pictures arrive slowly", "Move Mab Cat nearer the Wi-Fi router."),
    "power": ("Camera restarted from low power",
              "Use a 5 V supply that gives at least 1 A, with a short cable."),
    "hot": ("Camera too hot", "Give the camera air and keep Mab Cat out of direct sun."),
    "vision_down": ("Vision service not running", "Start the vision worker on the server (terminal T4)."),
}
SENSOR_CODES = {"0x105", "0x20004", "261", "131076", "sensor_error", "esp_err_not_found", "sensor_not_found"}

OFFLINE_S = 30      # a paired camera not connected this long after a lesson starts
NO_FRAME_S = 10     # connected, asked for pictures, none for this long
LIGHT_S = 5         # dark / overexposed this long
FROZEN_S = 5        # the same picture this long
BLURRY_S = 10
SLOW_S = 15         # under half the asked frame rate this long
CAPTURE_FAILS = 5
HOT_C = 75


class CameraHealth:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.connected = False
        self.connected_at = None
        self.info = {}            # camera_hello: firmware, sensor, reset_reason
        self.status_info = {}     # last camera_status: rssi, temp_c, capture_fail, error
        self.expect_since = None  # since when pictures are wanted (a lesson with the camera on)
        self.last_frame = None
        self.last_quality = {}
        self.issue_since = {}     # "dark" / "overexposed" / "blurry" -> since
        self.digest, self.digest_since = None, None
        self.times = deque(maxlen=400)
        self.faults = {}          # code -> since (monotonic)
        self.test = None          # last self-test result

    # ---- what the camera says -------------------------------------------------------------------------------
    def hello(self, info):
        self.connected, self.connected_at = True, self.clock()
        self.info = {k: str(info.get(k))[:40] for k in ("firmware", "sensor", "reset_reason", "board") if info.get(k)}
        self.status_info = {}

    def status(self, info):
        self.status_info = {k: info[k] for k in ("rssi", "temp_c", "capture_fail", "error", "fps") if k in info}

    def disconnected(self):
        self.connected = False

    def frame(self, q):
        now = self.clock()
        self.last_frame = now
        self.times.append(now)
        self.last_quality = {k: q.get(k) for k in ("brightness", "sharpness", "issue", "width", "height")}
        issue = q.get("issue") if q.get("ok") else "capture"
        for k in ("dark", "overexposed", "blurry"):
            if issue == k:
                self.issue_since.setdefault(k, now)
            else:
                self.issue_since.pop(k, None)
        d = q.get("digest")
        if d and d == self.digest:
            pass
        else:
            self.digest, self.digest_since = d, now

    def expecting(self, on):
        if on and self.expect_since is None:
            self.expect_since = self.clock()
        elif not on:
            self.expect_since = None

    # ---- what is wrong --------------------------------------------------------------------------------------
    def fps(self, window=SLOW_S):
        now = self.clock()
        n = sum(1 for t in self.times if now - t <= window)
        return n / window

    def evaluate(self, target_fps=1.0, worker_down=False, paired=True):
        """Work out the faults now. Returns (started, cleared): fault codes that began / ended since last time."""
        now = self.clock()
        found = set()
        wanted = self.expect_since is not None and paired
        if wanted:
            if not self.connected and now - self.expect_since >= OFFLINE_S:
                found.add("offline")
            elif self.connected and now - max(self.expect_since, self.connected_at or 0) >= NO_FRAME_S \
                    and (self.last_frame is None or now - self.last_frame >= NO_FRAME_S):
                found.add("offline")
        err = str(self.status_info.get("error") or "").strip().lower()
        if self.connected and err and err in SENSOR_CODES:
            found.add("sensor_error")
        if self.connected and int(self.status_info.get("capture_fail") or 0) > CAPTURE_FAILS:
            found.add("capture_error")
        recent = self.last_frame is not None and now - self.last_frame < NO_FRAME_S
        if recent:
            for k, need in (("dark", LIGHT_S), ("overexposed", LIGHT_S), ("blurry", BLURRY_S)):
                if k in self.issue_since and now - self.issue_since[k] >= need:
                    found.add(k)
            if self.digest and self.digest_since is not None and now - self.digest_since >= FROZEN_S:
                found.add("frozen")
        if wanted and self.connected and recent and target_fps > 0 and self.times \
                and now - max(self.expect_since, self.connected_at or 0) >= SLOW_S \
                and self.fps() < target_fps * 0.5:
            found.add("slow")
        if self.connected and str(self.info.get("reset_reason", "")).lower() == "brownout":
            found.add("power")
        try:
            if self.connected and float(self.status_info.get("temp_c")) > HOT_C:
                found.add("hot")
        except (TypeError, ValueError):
            pass
        if worker_down and wanted:
            found.add("vision_down")
        started = sorted(found - set(self.faults))
        cleared = sorted(set(self.faults) - found)
        for k in started:
            self.faults[k] = now
        for k in cleared:
            self.faults.pop(k)
        return started, cleared

    @property
    def usable(self):
        """Pictures good enough to read: connected, recent, and nothing wrong with the camera itself."""
        bad = set(self.faults) - {"slow", "vision_down", "power", "hot"}
        return self.connected and not bad and self.last_frame is not None and \
            self.clock() - self.last_frame < NO_FRAME_S

    def report(self):
        now = self.clock()
        return {"connected": self.connected, "info": self.info, "status": self.status_info,
                "last_frame_s": None if self.last_frame is None else round(now - self.last_frame, 1),
                "fps": round(self.fps(5), 1), "quality": self.last_quality,
                "faults": [{"code": k, "title": FAULTS[k][0], "hint": FAULTS[k][1], "for_s": round(now - t)}
                           for k, t in sorted(self.faults.items())],
                "ok": self.connected and not self.faults, "test": self.test}


def self_test(qualities):
    """The result of the self-test from the quality of 3 frames (empty list: no picture came)."""
    if not qualities:
        return {"ok": False, "fault": "offline", "hint": FAULTS["offline"][1], "frames": []}
    frames = [{k: q.get(k) for k in ("ok", "brightness", "sharpness", "issue", "width", "height")} for q in qualities]
    if not all(q.get("ok") for q in qualities):
        return {"ok": False, "fault": "capture_error", "hint": FAULTS["capture_error"][1], "frames": frames}
    if len(qualities) >= 2 and len({q.get("digest") for q in qualities}) == 1:
        return {"ok": False, "fault": "frozen", "hint": FAULTS["frozen"][1], "frames": frames}
    issues = [q.get("issue") for q in qualities if q.get("issue")]
    if issues and len(issues) == len(qualities):
        k = max(set(issues), key=issues.count)
        return {"ok": False, "fault": k, "hint": FAULTS[k][1], "frames": frames}
    return {"ok": True, "fault": None, "hint": "The camera works.", "frames": frames}
