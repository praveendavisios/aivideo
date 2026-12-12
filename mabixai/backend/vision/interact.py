"""What a child does in front of the camera, turned into answers and replies (with the camera consent, during a
session). Pure logic: no I/O, an explicit clock, so it is tested without a camera.

  fingers     a numeric question (answer 1-10) is waiting: the same number of fingers held up to the camera for
              FINGER_S, hand kept still -> that number is the child's answer (input "fingers"). After 8 s on such a question
              Mab Cat says once or twice a session that fingers work too.
  thumbs      thumbs up / down held for THUMB_S -> "yes" / "no" when Mab Cat asked something (an offer, a yes/no
              question); otherwise a thumbs up gets "Thumbs up to you too!".
  hand up     a hand raised above the chin and held still for HAND_UP_S -> Mab Cat stops talking: "Yes, {name}?
              What would you like to ask?". While a number is waited for, only a hand raised above the head is a
              question (fingers shown at face height are the answer). Not for a child whose profile signs (ISL/ASL).
  wave        an open hand moving side to side (2 turns in WAVE_S) -> "Hello!", or "bye" on the lesson's done screen.
  too close   the face wider than CLOSE_FACE_W of the picture for CLOSE_S -> "please sit back a little".
  games       colour ("Find something red!"), shape ("Show me a circle!") and finger ("Show me 3 fingers!") games:
              5 rounds, a hint at 15 s, the next one at 30 s.

update() returns actions: ("say", key, kw) | ("answer", text, input) | ("child", text, input).
"""
import random
from collections import deque

FINGER_S = 1.5        # the same count this long
FINGER_RAISED_Y = 0.72  # the hand held up (wrist above this share of the picture's height): fingers counted on
                        # the desk while working a sum out are not an answer
FINGER_STILL = 0.08   # the wrist moved less than this (share of the picture's height): not a wave
THUMB_S = 0.6
HAND_UP_S = 1.0       # a hand raised and held still this long: "Yes, {name}? What would you like to ask?"
HAND_UP_EVERY_S = 15
HIGH_NO_FACE_Y = 0.3  # with no face in the picture: a wrist above this is raised high
WAVE_S = 2.5
WAVE_AMP = 0.035
WAVE_EVERY_S = 20
THUMBS_BACK_EVERY_S = 45
CLOSE_FACE_W = 0.42
CLOSE_S = 4.0
SIT_BACK_EVERY_S = 120
FINGERS_HINT_AFTER_S = 8.0
FINGERS_HINTS = 2
GESTURE_HINT_AFTER_S, GESTURE_HINTS = 4.0, 6  # a child who answers with gestures (sign only, speech): sooner, more
GAME_ROUNDS = 5
GAME_HINT_S, GAME_SKIP_S = 15.0, 30.0
GAME_GRACE_S = 2.5    # after a success or a new round: let the child put the last thing down
GAME_HITS = 2         # readings in a row that match
COLOUR_SHARE = 0.10

GAME_TARGETS = {"colour": ("red", "blue", "green", "yellow", "orange", "purple", "pink"),
                "shape": ("circle", "square", "triangle", "rectangle"),
                "fingers": tuple(range(1, 11))}


class Interact:
    def __init__(self, gesture_help=False):
        self.gesture_help = gesture_help  # the child answers with gestures: the fingers hint comes sooner and more
        self.hand_pos = deque()           # (t, x, y) of the raised hand
        self.fingers = deque()      # (t, count, wrist_x, wrist_y) since this count was first seen
        self.sent = None            # (question key, count) already answered with fingers
        self.qkey, self.q_since, self.hints = None, 0.0, 0
        self.thumb, self.thumb_since, self.thumb_done = None, 0.0, False
        self.last_thumbs_back = -1e9
        self.hand_up_since, self.last_hand_up = None, -1e9
        self.wrists = deque()       # (t, x) of an open hand
        self.last_wave = -1e9
        self.close_since, self.last_sit_back = None, -1e9
        self.game = None

    # ---------------------------------------------------------------- games
    def start_game(self, kind, now, rng=random):
        targets = list(GAME_TARGETS[kind])
        rng.shuffle(targets)
        self.game = {"kind": kind, "targets": targets[:GAME_ROUNDS], "i": 0, "score": 0, "since": now,
                     "hinted": False, "hits": 0}
        return [("say", f"game_{kind}_start", self._target_kw())]

    def stop_game(self):
        g, self.game = self.game, None
        return g

    def _target_kw(self):
        g = self.game
        t = g["targets"][g["i"]]
        return {"target": t, "n": t} if g["kind"] == "fingers" else {"target": t}

    def _game_matches(self, labels):
        g = self.game
        t = g["targets"][g["i"]]
        if g["kind"] == "colour":
            return float((labels.get("colours") or {}).get(t) or 0) >= COLOUR_SHARE
        if g["kind"] == "shape":
            return labels.get("shape") == t
        return labels.get("fingers") == t and (labels.get("hands") or 0) > 0

    def _game_next(self, now, key):
        g = self.game
        kw = self._target_kw()
        g["i"] += 1
        g["since"], g["hinted"], g["hits"] = now + GAME_GRACE_S, False, 0
        if g["i"] >= len(g["targets"]):
            score, total = g["score"], len(g["targets"])
            self.game = None
            return [("say", key, {**kw, "then": ("game_done", {"score": score, "total": total})})]
        return [("say", key, {**kw, "then": (f"game_{g['kind']}_ask", self._target_kw())})]

    def _game_update(self, labels, now):
        g = self.game
        if now < g["since"]:
            return []
        if self._game_matches(labels):
            g["hits"] += 1
            if g["hits"] >= GAME_HITS:
                g["score"] += 1
                return self._game_next(now, f"game_{g['kind']}_yes")
            return []
        g["hits"] = 0
        waited = now - g["since"]
        if waited >= GAME_SKIP_S:
            return self._game_next(now, "game_skip")
        if waited >= GAME_HINT_S and not g["hinted"]:
            g["hinted"] = True
            return [("say", f"game_{g['kind']}_hint", self._target_kw())]
        return []

    # ---------------------------------------------------------------- every reading
    def update(self, labels, ctx, now, sign_mode=False):
        """labels: the worker's reading; ctx: what the lesson is waiting for (camera.context()):
        {"numeric": bool (a 1-10 answer is waited for), "qkey", "ask": bool (an offer or a yes/no question),
         "after": bool (the lesson's done screen)}."""
        ctx = ctx or {}
        out = []
        if self.game:
            return self._game_update(labels, now)  # during a game the hands are for the game
        self._labels = labels
        hands = labels.get("hands") or 0
        n = labels.get("fingers") if hands else None
        shapes = labels.get("hand_shapes") or []
        wrist = shapes[0]["wrist"] if shapes else None
        out += self._fingers(n, wrist, ctx, now)
        out += self._thumbs(labels.get("gesture") if hands else None, ctx, now)
        waved = self._wave(labels.get("gesture") if hands else None, wrist, ctx, now)
        if waved:
            self.hand_up_since = None
            self.hand_pos.clear()
            out += waved
        else:
            out += self._hand_up(labels, wrist, ctx, now, sign_mode)
        out += self._close(labels, now)
        return out

    def _fingers(self, n, wrist, ctx, now):
        if ctx.get("qkey") != self.qkey:
            self.qkey, self.q_since = ctx.get("qkey"), now
        if not ctx.get("numeric"):
            self.fingers.clear()
            return []
        out = []
        after_s, most = (GESTURE_HINT_AFTER_S, GESTURE_HINTS) if self.gesture_help else (FINGERS_HINT_AFTER_S, FINGERS_HINTS)
        if self.qkey and self.hints < most and now - self.q_since >= after_s \
                and (self.sent is None or self.sent[0] != self.qkey):
            self.hints += 1
            self.q_since = float("inf")  # once per question
            out.append(("say", "fingers_hint", {}))
        if not n or wrist is None or wrist[1] > FINGER_RAISED_Y or self._high(self._labels, wrist):
            self.fingers.clear()
            return out
        if self.fingers and self.fingers[-1][1] != n:
            self.fingers.clear()  # a different count: start again
        self.fingers.append((now, n, wrist[0], wrist[1]))
        if len(self.fingers) > 40:
            self.fingers.popleft()
        if len(self.fingers) < 3 or now - self.fingers[0][0] < FINGER_S:
            return out
        xs, ys = [f[2] for f in self.fingers], [f[3] for f in self.fingers]
        if max(xs) - min(xs) > FINGER_STILL or max(ys) - min(ys) > FINGER_STILL:
            self.fingers.popleft()  # moving: a wave, not an answer
            return out
        if self.sent == (self.qkey, n):
            return out
        self.sent = (self.qkey, n)
        self.fingers.clear()
        return out + [("answer", str(n), "fingers")]

    def _thumbs(self, gesture, ctx, now):
        g = gesture if gesture in ("thumbs_up", "thumbs_down") else None
        if g != self.thumb:
            self.thumb, self.thumb_since, self.thumb_done = g, now, False
            return []
        if not g or self.thumb_done or now - self.thumb_since < THUMB_S:
            return []
        self.thumb_done = True
        if ctx.get("ask"):
            return [("child", "yes" if g == "thumbs_up" else "no", "gesture")]
        if g == "thumbs_up" and now - self.last_thumbs_back >= THUMBS_BACK_EVERY_S and not ctx.get("numeric"):
            self.last_thumbs_back = now
            return [("say", "thumbs_back", {})]
        return []

    @staticmethod
    def _high(labels, wrist):
        """The wrist above the top of the face (above the head), or near the top of a picture with no face."""
        if wrist is None:
            return False
        box = labels.get("face_box") if (labels.get("faces") or 0) > 0 else None
        top = box[1] if box and len(box) == 4 else HIGH_NO_FACE_Y
        return wrist[1] < top

    def _hand_up(self, labels, wrist, ctx, now, sign_mode):
        up = bool(labels.get("hands_up")) and (labels.get("fingers") or 0) >= 1 and wrist is not None
        if up and ctx.get("numeric"):
            up = self._high(labels, wrist)  # at face height those fingers are an answer
        if not up or sign_mode:
            self.hand_up_since = None
            self.hand_pos.clear()
            return []
        self.hand_up_since = self.hand_up_since if self.hand_up_since is not None else now
        self.hand_pos.append((now, wrist[0], wrist[1]))
        while self.hand_pos and now - self.hand_pos[0][0] > HAND_UP_S + 0.5:
            self.hand_pos.popleft()
        xs, ys = [p[1] for p in self.hand_pos], [p[2] for p in self.hand_pos]
        if max(xs) - min(xs) > FINGER_STILL or max(ys) - min(ys) > FINGER_STILL:
            self.hand_up_since = now  # moving (a wave?): start again
            self.hand_pos.clear()
            return []
        if now - self.hand_up_since >= HAND_UP_S and now - self.last_hand_up >= HAND_UP_EVERY_S:
            self.last_hand_up = now
            self.fingers.clear()
            return [("say", "hand_up", {})]
        return []

    def _wave(self, gesture, wrist, ctx, now):
        if gesture == "open" and wrist is not None:
            self.wrists.append((now, wrist[0]))
        while self.wrists and now - self.wrists[0][0] > WAVE_S:
            self.wrists.popleft()
        if len(self.wrists) < 4 or now - self.last_wave < WAVE_EVERY_S:
            return []
        xs = [x for _, x in self.wrists]
        turns, direction, anchor = 0, 0, xs[0]
        for x in xs[1:]:
            if abs(x - anchor) < WAVE_AMP:
                continue
            d = 1 if x > anchor else -1
            if direction and d != direction:
                turns += 1
            direction, anchor = d, x
        if turns < 2:
            return []
        self.last_wave = now
        self.wrists.clear()
        self.fingers.clear()  # an open hand waving is not "5"
        return [("child", "bye", "gesture")] if ctx.get("after") else [("say", "wave_hello", {})]

    def _close(self, labels, now):
        box = labels.get("face_box") if (labels.get("faces") or 0) > 0 else None
        if box and len(box) == 4 and box[2] - box[0] > CLOSE_FACE_W:
            self.close_since = self.close_since if self.close_since is not None else now
            if now - self.close_since >= CLOSE_S and now - self.last_sit_back >= SIT_BACK_EVERY_S:
                self.last_sit_back = now
                return [("say", "sit_back", {})]
        else:
            self.close_since = None
        return []


# ------------------------------------------------------------------ show and tell
FRIENDLY = {  # model names -> what a child calls it
    "teddy": "teddy bear", "Granny Smith": "apple", "Egyptian cat": "cat", "tabby": "cat", "tiger cat": "cat",
    "Persian cat": "cat", "Siamese cat": "cat", "sports ball": "ball", "soccer ball": "football",
    "tennis ball": "ball", "rugby ball": "ball", "golf ball": "ball", "ping-pong ball": "ball",
    "water bottle": "bottle", "pop bottle": "bottle", "wine bottle": "bottle", "cellular telephone": "phone",
    "cell phone": "phone", "notebook": "notebook", "comic book": "book", "book jacket": "book", "pencil box": "pencil box",
    "ballpoint": "pen", "fountain pen": "pen", "crayon": "crayon", "rubber eraser": "eraser", "binder": "file",
    "cheeseburger": "burger", "hotdog": "hot dog", "pot": "plant pot", "daisy": "flower", "coffee mug": "mug",
    "cup": "cup", "orange": "orange", "banana": "banana", "lemon": "lemon", "strawberry": "strawberry",
    "pineapple": "pineapple", "remote": "remote control", "toothbrush": "toothbrush", "scissors": "scissors",
}
CONFUSED_BY_HANDS = {"Band Aid", "ice lolly", "mitten", "glove", "hand blower", "bolo tie", "nematode"}


def pick_object(objects):
    """The worker's guesses -> (name, sure) or (None, False). A detector guess of 0.5 or a classifier guess of 0.5
    counts; between 0.3 and 0.5 Mab Cat says "I think"; below that she asks the child."""
    best = None
    for o in objects or []:
        if o.get("source") == "classifier" and o.get("name") in CONFUSED_BY_HANDS:
            continue
        score = float(o.get("score") or 0)
        if o.get("source") == "classifier":
            score *= 0.95  # a little behind the detector, which found the thing itself
        if best is None or score > best[1]:
            best = (o["name"], score)
    if not best or best[1] < 0.3:
        return None, False
    name = FRIENDLY.get(best[0], best[0].split(",")[0].strip())
    return name.lower(), best[1] >= 0.5
