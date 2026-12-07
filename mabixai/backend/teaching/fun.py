"""Fun corner: games for a child who has no curriculum assigned yet.

Mab Cat teaches strictly from the curriculum a parent or teacher assigned. Until there is one, she does not
make up lessons: she offers two small games instead (conversation/orchestrator.py):

  * sums on the maths board, made up for the child's age (board/math_practice.py, websocket._board_start);
  * "What is this?": a moving picture of one drawing (pictures.py) and three names to choose from, in the
    child's language (scenes.NAMES). Stuck: a clue (the first letter), then the answer said together.

Nothing here is a curriculum fact: the answers are the pictures' own names. Assigning a curriculum turns the
fun corner off (the games become the curriculum's own worksheets and sums).
"""
import random
import re
import unicodedata

from ..conversation import phrases
from . import pictures, scenes

GAME_QS = 5
# drawings a child knows by sight (and that have a name in every launch language)
EASY = ("sun", "cloud", "rain", "rainbow", "tree", "leaf", "flower", "moon", "star", "fish", "bird", "cat",
        "butterfly", "apple", "heart", "eye", "ball", "car", "boat", "house")


def _drawings():
    return [n for n in EASY if n in scenes.NAMES and n in pictures.PICTURES]


def questions(seed=None, count=GAME_QS):
    """Questions as drawing names: {"fun": the drawing, "choices": three drawings (it is one of them)}."""
    rng = random.Random(seed)
    pool = _drawings()
    out = []
    for n in rng.sample(pool, min(count, len(pool))):
        others = rng.sample([x for x in pool if x != n], 2)
        choices = others + [n]
        rng.shuffle(choices)
        out.append({"fun": n, "choices": choices})
    return out


def localize(q, lang):
    """The question in the language: its text, the three names to tap, the answer."""
    q["question"] = phrases.text(lang, "fun_what")
    q["expected_answer"] = scenes.name(q["fun"], lang)
    q["options"] = [scenes.name(c, lang) for c in q["choices"]]
    return q


def picture(q, lang):
    return scenes.compose([q["fun"]], lang)


def _first_letter(word):
    """The first letter as a child sees it (with its vowel signs: "പൂ" in "പൂച്ച")."""
    out = ""
    for ch in word or "":
        if out and not unicodedata.category(ch).startswith("M") and ch != "‍":
            break
        out += ch
    return out


VIRAMA = "\u094d\u0d4d\u0ccd\u0c4d"  # Hindi, Malayalam, Kannada, Telugu (Tamil's pulli stays visible)


def _graphemes(word):
    out = []
    for ch in word or "":
        if out and (unicodedata.category(ch).startswith("M") or ch == "\u200d" or out[-1].endswith("\u200d")
                    or out[-1][-1] in VIRAMA):  # a conjunct ("ച്ച") is one letter to a child
            out[-1] += ch
        else:
            out.append(ch)
    return out


def pattern(word):
    """The first letter and a gap for each other letter: "c _ _" for cat."""
    words = [[x for x in _graphemes(w)] for w in (word or "").split()]
    if not words or not words[0]:
        return None
    first, *rest = words
    out = [" ".join([first[0]] + ["_"] * (len(first) - 1))] + [" ".join(["_"] * len(w)) for w in rest]
    return "   ".join(out)


def hint(q, lang):
    return phrases.text(lang, "fun_hint", letter=_first_letter(q.get("expected_answer")))


def _words(t):
    return re.sub(r"[!?.,;:'\"()\[\]{}।॥-]", " ", (t or "").lower()).split()


def correct(text, q):
    """Right when the child says (or taps) the drawing's name in any launch language. A word that starts with
    the name counts too: Indian languages join words ("പൂച്ചയാണ്" — it's a cat)."""
    said = _words(text)
    for name in scenes.NAMES.get(q["fun"], ()):
        want = _words(name)
        if want and all(any(w.startswith(x) for w in said) for x in want):
            return True
    return False
