"""Maths scenes: the problem in a step or question drawn being worked out, never the answer on a question."""
from mabixai.backend.teaching import mathscene, scenes

ROBOT_SHAPES, ROBOT_POINTS = 96, 720


def _ok_for_robot(pic):
    assert len(pic["shapes"]) <= ROBOT_SHAPES
    assert sum(len(s.get("pts") or ()) // 2 for s in pic["shapes"]) <= ROBOT_POINTS
    ats = [s["at"] for s in pic["shapes"]]
    assert ats == sorted(ats) and ats[0] == 0  # drawn in order, from the start


def _colors(pic):
    return [s.get("line") for s in pic["shapes"] if s["t"] == "line"]


def test_reads_symbols_words_and_stories():
    assert mathscene.problem("3 + 4")[:3] == ("add", 3, 4)
    assert mathscene.problem("What is twelve minus five?")[:3] == ("sub", 12, 5)
    assert mathscene.problem("3 x 4 = 12") == ("mul", 3, 4, 12)
    assert mathscene.problem("Ravi has 5 apples. He gets 3 more.")[:3] == ("add", 5, 3)
    assert mathscene.problem("Meena had 8 balls and lost 3.")[:3] == ("sub", 8, 3)
    assert mathscene.problem("There are 4 rows of 6 stars")[:3] == ("mul", 4, 6)
    assert mathscene.problem("Share 12 sweets equally among 3 children")[:3] == ("div", 12, 3)
    assert mathscene.problem("3/4 of the pizza")[:3] == ("frac", 3, 4)
    assert mathscene.problem("Half of the cake")[:3] == ("frac", 1, 2)
    assert mathscene.problem("Leaves need sunlight") is None
    assert mathscene.problem("3 + 4 + 5") is None  # one operation only


def test_every_kind_fits_the_robot():
    for text in ("3 + 4", "18 + 2", "9 - 4", "20 - 13", "3 x 4", "4 rows of 6 stars", "7 x 9", "12 ÷ 3", "30 ÷ 6",
                 "34 + 25", "245 - 120", "999 - 1", "3/4", "5/12", "Ravi has 5 apples. He gets 3 more apples."):
        for reveal in (True, False):
            pic = mathscene.scene(text, reveal)
            assert pic, text
            _ok_for_robot(pic)


def test_answer_drawn_only_when_revealed():
    shown, asked = mathscene.scene("3 + 4"), mathscene.scene("3 + 4", reveal=False)
    assert mathscene.ANSWER in _colors(shown) and shown["math"]["reveal"]
    assert mathscene.ANSWER not in _colors(asked) and not asked["math"]["reveal"]
    assert not any(s.get("line") == mathscene.ANSWER for s in asked["shapes"])  # no ring around the total
    # the step itself asks: no answer even outside a question
    assert not mathscene.scene("Try this: 6 + 2 = ?")["math"]["reveal"]


def test_wrong_stated_answer_is_not_drawn():
    assert mathscene.scene("3 + 4 = 8") is None


def test_story_things_are_drawn_and_stages_pause():
    pic = mathscene.scene("Ravi has 5 apples. He gets 3 more apples.")
    assert sum(1 for s in pic["shapes"] if s.get("fill") == "#ef4444") == 8  # eight apples
    gaps = [b["at"] - a["at"] for a, b in zip(pic["shapes"], pic["shapes"][1:])]
    assert max(gaps) >= mathscene.PAUSE_MS  # a pause between the stages


def test_subtraction_crosses_out_and_division_deals():
    sub = mathscene.scene("9 - 4")
    assert sum(1 for s in sub["shapes"] if s.get("line") == "#dc2626") == 4
    div = mathscene.scene("12 ÷ 3")
    assert sum(1 for s in div["shapes"] if s["t"] == "ellipse") == 3  # three plates
    asked = mathscene.scene("12 ÷ 3", reveal=False)  # the 12 to share, nothing dealt yet
    assert sum(1 for s in asked["shapes"] if s["t"] == "circle" and s.get("r", 0) > 2) == 12


def test_steps_and_questions_use_maths_scenes():
    q = scenes.for_step({"kind": "quiz", "title": "What is 6 + 2?", "lines": [], "say": ""})
    assert q["name"] == "math-add" and not q["math"]["reveal"]
    ex = scenes.for_step({"kind": "example", "title": "Adding", "lines": ["5 + 3 = 8"], "say": ""})
    assert ex["math"]["reveal"]
    # no problem in the words: the usual pictures, the abacus only when nothing better fits
    assert scenes.for_step({"kind": "words", "title": "Plants", "lines": ["Leaves need sunlight"], "say": ""})["name"] != "math-add"
