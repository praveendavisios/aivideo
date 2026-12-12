"""Camera interactions without a camera: held-up fingers as answers, thumbs, a raised hand, a wave, sitting too
close, the colour / shape / finger games (backend/vision/interact.py), what the child calls a thing, the voice
commands, the worker's finger and gesture reading (synthetic hand landmarks), colours and shapes (synthetic
pictures) and the notebook reader (a simulated page). The flows through the server are in test_vision.py."""
import random

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

from mabixai.backend.board import glyphs
from mabixai.backend.board import handwriting as hw
from mabixai.backend.conversation import intents
from mabixai.backend.vision import interact as vi
from mabixai.vision_worker import cues, looks

NUM = {"numeric": True, "awaiting": True, "qkey": "q0", "ask": False, "after": False}


def hand(n, wrist=(0.5, 0.5)):
    return {"hands": 1, "fingers": n, "gesture": "open" if n == 5 else None,
            "hand_shapes": [{"fingers": n, "gesture": None, "wrist": list(wrist)}]}


def run(it, frames, ctx, t0=0.0, dt=0.33, **kw):
    out = []
    for i, lab in enumerate(frames):
        out += it.update(lab, ctx, t0 + i * dt, **kw)
    return out


# ---------------------------------------------------------------- fingers
def test_held_up_fingers_answer_a_small_number_question_once():
    it = vi.Interact()
    out = run(it, [hand(3)] * 7, NUM)
    assert out == [("answer", "3", "fingers")]
    assert run(it, [hand(3)] * 7, NUM, t0=3) == []            # not sent twice for the same question
    assert run(it, [hand(4)] * 7, NUM, t0=6) == [("answer", "4", "fingers")]  # another try is fine


def test_fingers_are_not_an_answer_when_moving_low_or_not_asked():
    moving = [hand(3, (0.3 + 0.1 * (i % 2), 0.5)) for i in range(8)]
    assert run(vi.Interact(), moving, NUM) == []                          # moving: not an answer
    assert run(vi.Interact(), [hand(3, (0.5, 0.85))] * 8, NUM) == []      # counting on the desk
    assert run(vi.Interact(), [hand(3)] * 8, {**NUM, "numeric": False}) == []  # no small-number question
    assert run(vi.Interact(), [hand(3)] * 3, NUM) == []                   # not held long enough


def test_fingers_hint_after_a_while_at_most_twice():
    it = vi.Interact()
    says = []
    for q in range(4):
        ctx = {**NUM, "qkey": f"q{q}"}
        says += [a for a in run(it, [{"faces": 1}] * 30, ctx, t0=q * 20, dt=0.5) if a[0] == "say"]
    assert says == [("say", "fingers_hint", {})] * 2


# ---------------------------------------------------------------- thumbs, a raised hand, a wave, too close
def thumb(g):
    return {"hands": 1, "fingers": 1, "gesture": g, "hand_shapes": [{"fingers": 1, "gesture": g, "wrist": [0.5, 0.6]}]}


def test_thumbs_are_yes_and_no_when_asked_and_a_thumbs_up_otherwise():
    ask = {"ask": True}
    assert run(vi.Interact(), [thumb("thumbs_up")] * 4, ask) == [("child", "yes", "gesture")]
    assert run(vi.Interact(), [thumb("thumbs_down")] * 4, ask) == [("child", "no", "gesture")]
    it = vi.Interact()
    assert run(it, [thumb("thumbs_up")] * 4, {}) == [("say", "thumbs_back", {})]
    assert run(it, [{"hands": 0}] + [thumb("thumbs_up")] * 4, {}, t0=5) == []  # not again so soon


def test_a_raised_hand_is_a_question():
    face = {"faces": 1, "face_box": [0.35, 0.35, 0.65, 0.75]}
    up = {**hand(5, (0.7, 0.5)), **face, "hands_up": True}
    assert run(vi.Interact(), [up] * 5, {}) == [("say", "hand_up", {})]
    one = {**hand(1, (0.7, 0.5)), **face, "hands_up": True}  # one finger up, as many children do
    assert run(vi.Interact(), [one] * 5, {}) == [("say", "hand_up", {})]
    assert run(vi.Interact(), [up] * 5, {}, sign_mode=True) == []   # a child who signs: the hands are signing
    # while a number is waited for: at face height the fingers are the answer, above the head a question
    assert run(vi.Interact(), [up] * 6, NUM) == [("answer", "5", "fingers")]
    high = {**hand(5, (0.7, 0.2)), **face, "hands_up": True}
    assert run(vi.Interact(), [high] * 6, NUM) == [("say", "hand_up", {})]
    # a hand moving about is not a raised hand (a wave says hello instead)
    moving = [{**hand(5, (0.6 + 0.12 * (i % 2), 0.5)), **face, "hands_up": True} for i in range(6)]
    assert ("say", "hand_up", {}) not in run(vi.Interact(), moving, {})


def test_gesture_children_get_the_fingers_hint_sooner():
    it = vi.Interact(gesture_help=True)
    out = run(it, [{"faces": 1}] * 14, NUM, dt=0.33)
    assert out == [("say", "fingers_hint", {})]


def test_a_wave_says_hello_and_bye_on_the_done_screen():
    wave = [{**hand(5, (0.40 if i % 2 else 0.50, 0.4)), "gesture": "open"} for i in range(7)]
    assert run(vi.Interact(), wave, {}) == [("say", "wave_hello", {})]
    assert run(vi.Interact(), wave, {"after": True}) == [("child", "bye", "gesture")]
    still = [{**hand(5, (0.45, 0.4)), "gesture": "open"}] * 7
    assert run(vi.Interact(), still, {}) == []


def test_sitting_too_close_gets_a_gentle_sit_back():
    near = {"faces": 1, "face_box": [0.2, 0.1, 0.75, 0.9]}
    it = vi.Interact()
    assert run(it, [near] * 20, {}, dt=0.5) == [("say", "sit_back", {})]
    assert run(it, [near] * 20, {}, t0=20, dt=0.5) == []  # at most every two minutes
    assert run(vi.Interact(), [{"faces": 1, "face_box": [0.4, 0.3, 0.6, 0.6]}] * 20, {}, dt=0.5) == []


# ---------------------------------------------------------------- games
def test_colour_game_five_rounds_with_hint_and_skip():
    it = vi.Interact()
    first = it.start_game("colour", 0.0, rng=random.Random(3))
    targets = list(it.game["targets"])
    assert first == [("say", "game_colour_start", {"target": targets[0]})] and len(targets) == 5
    t = 0.0
    said = []
    for i, colour in enumerate(targets):
        if i == 2:  # this one is never found: a hint at 15 s, the next one at 30 s
            for k in range(70):
                t += 0.5
                said += it.update({"colours": {}}, {}, t)
            continue
        t += vi.GAME_GRACE_S + 0.1
        for _ in range(2):
            t += 0.3
            said += it.update({"colours": {colour: 0.3}}, {}, t)
    keys = [a[1] for a in said]
    assert keys.count("game_colour_yes") == 4 and keys.count("game_colour_hint") == 1 and keys.count("game_skip") == 1
    done = said[-1][2]["then"]
    assert done == ("game_done", {"score": 4, "total": 5}) and it.game is None
    assert said[0][2]["then"] == ("game_colour_ask", {"target": targets[1]})


def test_shape_and_finger_games_and_stop():
    it = vi.Interact()
    it.start_game("shape", 0.0, rng=random.Random(1))
    want = it.game["targets"][0]
    out = run(it, [{"shape": want}] * 2, {}, t0=vi.GAME_GRACE_S + 3)
    assert out[0][1] == "game_shape_yes"
    it.start_game("fingers", 0.0, rng=random.Random(1))
    n = it.game["targets"][0]
    out = run(it, [hand(n)] * 2, {}, t0=3)
    assert out[0][1] == "game_fingers_yes" and out[0][2]["n"] == n
    assert it.stop_game() is not None and it.game is None
    # during a game the hands are for the game: no answers, no thumbs replies
    it.start_game("fingers", 0.0)
    assert all(a[0] == "say" for a in run(it, [thumb("thumbs_up")] * 6, {"ask": True}, t0=3))


# ---------------------------------------------------------------- show and tell
def test_pick_object_friendly_names_and_doubt():
    assert vi.pick_object([{"name": "Granny Smith", "score": 0.9, "source": "classifier"}]) == ("apple", True)
    assert vi.pick_object([{"name": "sports ball", "score": 0.4, "source": "detector"}]) == ("ball", False)
    assert vi.pick_object([{"name": "Band Aid", "score": 0.9, "source": "classifier"}]) == (None, False)  # a hand
    assert vi.pick_object([{"name": "cup", "score": 0.1, "source": "detector"}]) == (None, False)
    assert vi.pick_object(None) == (None, False)
    assert vi.pick_object([{"name": "teddy", "score": 0.6, "source": "classifier"},
                           {"name": "dog", "score": 0.5, "source": "detector"}]) == ("teddy bear", True)


# ---------------------------------------------------------------- voice commands
@pytest.mark.parametrize("text,intent,kind", [
    ("let's play a colour game", "camera_game", "colour"),
    ("can we play the shape game", "camera_game", "shape"),
    ("finger counting game please", "camera_game", "fingers"),
    ("നമുക്ക് നിറം കളി കളിക്കാം", "camera_game", "colour"),
    ("check my notebook", "notebook", None),
    ("can you look at my homework", "notebook", None),
    ("what is this?", "show_tell", None),
    ("ഇതെന്താ?", "show_tell", None),
    ("let's play a game", "play_game", None),
])
def test_camera_voice_commands(text, intent, kind):
    it = intents.classify(text)
    assert it["intent"] == intent and it.get("kind") == kind


def test_what_is_this_while_a_question_waits_is_not_show_and_tell():
    assert intents.classify("what is this?", in_lesson=True, phase="awaiting_answer")["intent"] != "show_tell"


# ---------------------------------------------------------------- the worker: fingers and gestures
def synth_hand(up=(True, True, True, True), thumb=True, thumb_dir=None):
    """21 landmarks of an upright right hand (y grows downwards), fingers straight or curled."""
    pts = [(0.5, 0.8)] + [(0, 0)] * 20
    knuckles = {5: 0.44, 9: 0.50, 13: 0.56, 17: 0.62}
    for (k, m, t), is_up in zip(cues.FINGERS, up):
        x = knuckles[k]
        pts[k] = (x, 0.62)
        if is_up:
            pts[m], pts[m + 1], pts[t] = (x, 0.52), (x, 0.47), (x, 0.42)
        else:  # curled back down towards the palm
            pts[m], pts[m + 1], pts[t] = (x, 0.58), (x + 0.01, 0.64), (x + 0.01, 0.68)
    pts[1], pts[2] = (0.42, 0.75), (0.38, 0.70)
    if thumb_dir == "up":
        pts[1], pts[2], pts[3], pts[4] = (0.42, 0.72), (0.38, 0.66), (0.37, 0.58), (0.36, 0.50)
    elif thumb_dir == "down":
        pts[1], pts[2], pts[3], pts[4] = (0.42, 0.70), (0.36, 0.66), (0.35, 0.74), (0.34, 0.82)
    elif thumb:
        pts[3], pts[4] = (0.32, 0.66), (0.27, 0.62)
    else:
        pts[3], pts[4] = (0.42, 0.68), (0.46, 0.66)
    return pts


def test_hand_shape_counts_fingers_and_reads_gestures():
    assert cues.hand_shape(synth_hand()) ["fingers"] == 5
    assert cues.hand_shape(synth_hand())["gesture"] == "open"
    two = cues.hand_shape(synth_hand(up=(True, True, False, False), thumb=False))
    assert two["fingers"] == 2 and two["gesture"] is None
    point = cues.hand_shape(synth_hand(up=(True, False, False, False), thumb=False))
    assert point["fingers"] == 1 and point["gesture"] == "point"
    fist = cues.hand_shape(synth_hand(up=(False,) * 4, thumb=False))
    assert fist["fingers"] == 0 and fist["gesture"] == "fist"
    assert cues.hand_shape(synth_hand(up=(False,) * 4, thumb_dir="up"))["gesture"] == "thumbs_up"
    assert cues.hand_shape(synth_hand(up=(False,) * 4, thumb_dir="down"))["gesture"] == "thumbs_down"
    both = cues.hands_detail([synth_hand(), synth_hand(up=(True, True, True, False), thumb=False)])
    assert both["fingers"] == 8  # two hands: up to ten
    assert cues.hand_shape([]) is None


# ---------------------------------------------------------------- the worker: colours and shapes
def picture(draw, bg=(225, 225, 220)):
    im = Image.new("RGB", (320, 240), bg)
    draw(ImageDraw.Draw(im))
    return np.asarray(im)


def test_colours_and_shapes_held_up():
    red_ball = picture(lambda d: d.ellipse([110, 70, 210, 170], fill=(210, 30, 35)))
    out = looks.look(red_ball)
    assert max(out["colours"], key=out["colours"].get) == "red" and out["shape"] == "circle"
    assert looks.look(picture(lambda d: d.rectangle([110, 70, 210, 170], fill=(30, 70, 200))))["shape"] == "square"
    assert looks.look(picture(lambda d: d.polygon([(160, 60), (95, 180), (225, 180)], fill=(40, 160, 60))))["shape"] == "triangle"
    drawn = picture(lambda d: d.ellipse([110, 70, 210, 170], outline=(25, 25, 30), width=5))  # drawn in pen
    assert looks.look(drawn)["shape"] == "circle"
    skin = picture(lambda d: d.ellipse([110, 70, 210, 170], fill=(205, 150, 120)))
    assert not looks.look(skin)["colours"]  # a hand or face is not "orange"


# ---------------------------------------------------------------- the notebook
def page(num, h=70, seed=1):
    rng = random.Random(seed)
    im = Image.new("RGB", (640, 480), (232, 228, 214))
    d = ImageDraw.Draw(im)
    for y in range(40, 480, 34):
        d.line([(0, y), (640, y)], fill=(170, 190, 215), width=2)
    s = str(num)
    x = 320 - (len(s) * glyphs.W + (len(s) - 1) * glyphs.GAP) * h / 2
    for ch in s:
        for st in glyphs.GLYPHS[ch]:
            pts = [(x + (px + rng.uniform(-0.03, 0.03)) * h, 200 + (py + rng.uniform(-0.03, 0.03)) * h) for px, py in st]
            d.line(pts if len(pts) > 1 else pts * 2, fill=(30, 35, 60), width=6, joint="curve")
        x += (glyphs.W + glyphs.GAP) * h
    return np.asarray(im.rotate(3, fillcolor=(232, 228, 214)).filter(ImageFilter.GaussianBlur(1.0)))


def test_notebook_page_numbers_are_read():
    for n in (3, 7, 12, 45, 90):
        r = hw.read_image(page(n, seed=n))
        assert r["value"] == n and r["confidence"] > 0.5, (n, r["text"])
    blank = hw.read_image(np.full((480, 640, 3), 230, np.uint8))
    assert blank["value"] is None


# ---------------------------------------------------------------- disabilities
def test_disabilities_change_how_she_teaches():
    from mabixai.backend.teaching import accessibility as acc
    assert {"colour_blind", "sign_only", "autism", "adhd", "dyslexia", "dyscalculia", "intellectual", "seizures",
            "anxiety"} <= set(acc.NEEDS) and set(acc.STYLE) == set(acc.NEEDS) == set(acc.NEED_LABELS)
    e = acc.effective({"needs": ["colour_blind"]})
    assert e["colour_safe"] and not e["gesture_answers"]
    e = acc.effective({"needs": ["sign_only"]})
    assert e["gesture_answers"] and e["captions"] and e["tap_answers"] and e["no_repeat_after"]
    e = acc.effective({"needs": ["hearing", "seizures"]})
    assert e["no_flashing"] and e["visual_cues"] is False  # nothing flashes, even the "your turn" cue
    assert "colour alone" in acc.style_prompt(type("S", (), {"accessibility": {"needs": ["colour_blind"]}})())
    assert acc.clean({"needs": ["autism"], "settings": {"colour_safe": True}})["settings"] == {"colour_safe": True}
    with pytest.raises(ValueError):
        acc.clean({"needs": ["unknown"]})


def test_colour_blind_child_gets_the_shape_game_instead():
    import asyncio
    from mabixai.backend.vision import manager
    cam = manager.get("bot-colour-safe")
    cam.mode, cam.colour_safe = "presence", True
    try:
        out = asyncio.run(manager.start_game("bot-colour-safe", "colour"))
        assert out[0][1] == "game_shape_start" and cam.interact.game["kind"] == "shape"
    finally:
        manager.cameras.pop("bot-colour-safe", None)
