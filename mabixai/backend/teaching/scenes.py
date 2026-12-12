"""Interactive pictures for lesson steps: scenes, motion, tap to explore, "find it" and "draw it".

A step about a maths problem ("3 + 4", "share 12 sweets among 3") gets that problem worked out as an animation
(mathscene.py); a question gets the problem without its answer. Every other step gets a picture, even when the
curriculum has none: a scene made of one to three drawings from
pictures.py that the step's own words name (sun + leaf + water for "leaves use sunlight and water"), with
arrows between them when the words describe something turning into something else. Each drawing in the
scene is a part:

  picture = {"name", "emoji", "shapes": [... each shape has "g": its part's index; arrows have none],
             "parts": [{"name": "sun", "label": "sun", "box": [x, y, w, h], "anim": "pulse"}]}

The robot and the console draw the shapes one by one as before (older robots ignore "g" and "parts"),
then keep each part moving gently ("bob" up and down, "sway" side to side, "pulse" bigger and smaller).
Tapping a part sends teach_tap; Mab Cat names it and reads the step's own sentence about it, so what she
says still comes from the curriculum.

Two activity steps are added to each lesson of three steps or more, before the recap:
  * find: "Tap the sun!" on a scene of the lesson's drawing and one or two others; marked with a tick
    or a cross (teach_mark), shown after two wrong taps;
  * draw: "Your turn! Draw a leaf" on a blank card; the child's strokes come back as teach_drawing and
    are kept with the session's turns for parents and teachers.
"""
import hashlib
import re

from . import mathscene, pictures

BUDGET = 64          # most shapes in one scene (the robot draws up to 96)
ARROW = "#475569"

# what each drawing does once it is drawn
ANIM = {
    "sun": "pulse", "star": "pulse", "heart": "pulse", "lightbulb": "pulse", "fire": "pulse", "flower": "sway",
    "plant": "sway", "tree": "sway", "leaf": "sway", "seed": "bob", "cloud": "sway", "rain": "bob",
    "weather": "sway", "water": "bob", "moon": "bob", "earth": "bob", "fish": "sway", "boat": "bob",
    "bird": "bob", "butterfly": "bob", "cat": "bob", "person": "bob", "apple": "bob", "ball": "bob",
    "car": "sway", "wind": "sway", "music": "bob", "coin": "pulse", "magnet": "pulse", "eye": "pulse",
}

# names of the drawings a child can find or draw, in the launch languages
NAMES = {
    "sun": ("sun", "सूरज", "സൂര്യൻ", "சூரியன்", "ಸೂರ್ಯ", "సూర్యుడు"),
    "cloud": ("cloud", "बादल", "മേഘം", "மேகம்", "ಮೋಡ", "మేఘం"),
    "rain": ("rain", "बारिश", "മഴ", "மழை", "ಮಳೆ", "వర్షం"),
    "rainbow": ("rainbow", "इंद्रधनुष", "മഴവില്ല്", "வானவில்", "ಕಾಮನಬಿಲ್ಲು", "ఇంద్రధనుస్సు"),
    "plant": ("plant", "पौधा", "ചെടി", "செடி", "ಗಿಡ", "మొక్క"),
    "tree": ("tree", "पेड़", "മരം", "மரம்", "ಮರ", "చెట్టు"),
    "leaf": ("leaf", "पत्ता", "ഇല", "இலை", "ಎಲೆ", "ఆకు"),
    "flower": ("flower", "फूल", "പൂവ്", "பூ", "ಹೂವು", "పువ్వు"),
    "seed": ("seed", "बीज", "വിത്ത്", "விதை", "ಬೀಜ", "విత్తనం"),
    "water": ("water drop", "पानी की बूँद", "വെള്ളത്തുള്ളി", "நீர்த்துளி", "ನೀರಿನ ಹನಿ", "నీటి బిందువు"),
    "earth": ("Earth", "पृथ्वी", "ഭൂമി", "பூமி", "ಭೂಮಿ", "భూమి"),
    "moon": ("moon", "चाँद", "ചന്ദ്രൻ", "நிலா", "ಚಂದ್ರ", "చంద్రుడు"),
    "star": ("star", "तारा", "നക്ഷത്രം", "நட்சத்திரம்", "ನಕ್ಷತ್ರ", "నక్షత్రం"),
    "fish": ("fish", "मछली", "മീൻ", "மீன்", "ಮೀನು", "చేప"),
    "bird": ("bird", "चिड़िया", "പക്ഷി", "பறவை", "ಹಕ್ಕಿ", "పక్షి"),
    "cat": ("cat", "बिल्ली", "പൂച്ച", "பூனை", "ಬೆಕ್ಕು", "పిల్లి"),
    "butterfly": ("butterfly", "तितली", "പൂമ്പാറ്റ", "வண்ணத்துப்பூச்சி", "ಚಿಟ್ಟೆ", "సీతాకోకచిలుక"),
    "apple": ("apple", "सेब", "ആപ്പിൾ", "ஆப்பிள்", "ಸೇಬು", "ఆపిల్"),
    "heart": ("heart", "दिल", "ഹൃദയം", "இதயம்", "ಹೃದಯ", "గుండె"),
    "eye": ("eye", "आँख", "കണ്ണ്", "கண்", "ಕಣ್ಣು", "కన్ను"),
    "book": ("book", "किताब", "പുസ്തകം", "புத்தகம்", "ಪುಸ್ತಕ", "పుస్తకం"),
    "pencil": ("pencil", "पेंसिल", "പെൻസിൽ", "பென்சில்", "ಪೆನ್ಸಿಲ್", "పెన్సిల్"),
    "lightbulb": ("bulb", "बल्ब", "ബൾബ്", "பல்ப்", "ಬಲ್ಬ್", "బల్బు"),
    "magnet": ("magnet", "चुंबक", "കാന്തം", "காந்தம்", "ಆಯಸ್ಕಾಂತ", "అయస్కాంతం"),
    "clock": ("clock", "घड़ी", "ഘടികാരം", "கடிகாரம்", "ಗಡಿಯಾರ", "గడియారం"),
    "house": ("house", "घर", "വീട്", "வீடு", "ಮನೆ", "ఇల్లు"),
    "car": ("car", "कार", "കാർ", "கார்", "ಕಾರು", "కారు"),
    "boat": ("boat", "नाव", "വള്ളം", "படகு", "ದೋಣಿ", "పడవ"),
    "fire": ("fire", "आग", "തീ", "நெருப்பு", "ಬೆಂಕಿ", "నిప్పు"),
    "ball": ("ball", "गेंद", "പന്ത്", "பந்து", "ಚೆಂಡು", "బంతి"),
    "coin": ("coin", "सिक्का", "നാണയം", "நாணயம்", "ನಾಣ್ಯ", "నాణెం"),
}
_LANGS = ("en", "hi", "ml", "ta", "kn", "te")

PHRASES = {
    "en": {"find": "Find it!", "find_line": "Tap the {x}", "find_say": "Can you find the {x}? Tap it!",
           "find_yes": "Yes! That's the {x}!", "find_no": "That's the {y}. Try again!",
           "find_show": "Here it is: the {x}!", "draw": "Your turn!", "draw_line": "Draw a {x}",
           "draw_say": "Your turn! Draw a {x} with your finger, then tap Done.",
           "draw_yes": "What a lovely drawing! Thank you!", "draw_empty": "Draw with your finger on the card, then tap Done."},
    "hi": {"find": "ढूँढो!", "find_line": "{x} को छूओ", "find_say": "क्या तुम {x} ढूँढ सकते हो? उसे छूओ!",
           "find_yes": "हाँ! यह {x} है!", "find_no": "यह {y} है। फिर से कोशिश करो!",
           "find_show": "यह रहा {x}!", "draw": "तुम्हारी बारी!", "draw_line": "{x} बनाओ",
           "draw_say": "तुम्हारी बारी! उंगली से {x} बनाओ, फिर 'हो गया' छूओ।",
           "draw_yes": "कितना सुंदर चित्र! धन्यवाद!", "draw_empty": "कार्ड पर उंगली से बनाओ, फिर 'हो गया' छूओ।"},
    "ml": {"find": "കണ്ടുപിടിക്കൂ!", "find_line": "{x} തൊടൂ", "find_say": "{x} എവിടെയാണ്? അതിൽ തൊടൂ!",
           "find_yes": "അതെ! ഇതാണ് {x}!", "find_no": "ഇത് {y} ആണ്. ഒന്നുകൂടി നോക്കൂ!",
           "find_show": "ഇതാ {x}!", "draw": "നിന്റെ ഊഴം!", "draw_line": "{x} വരയ്ക്കൂ",
           "draw_say": "നിന്റെ ഊഴം! വിരൽ കൊണ്ട് {x} വരയ്ക്കൂ, എന്നിട്ട് 'കഴിഞ്ഞു' തൊടൂ.",
           "draw_yes": "എത്ര നല്ല ചിത്രം! നന്ദി!", "draw_empty": "കാർഡിൽ വിരൽ കൊണ്ട് വരയ്ക്കൂ, എന്നിട്ട് 'കഴിഞ്ഞു' തൊടൂ."},
    "ta": {"find": "கண்டுபிடி!", "find_line": "{x}-ஐத் தொடு", "find_say": "{x} எங்கே இருக்கிறது? அதைத் தொடு!",
           "find_yes": "ஆமாம்! இது {x}!", "find_no": "இது {y}. மீண்டும் முயற்சி செய்!",
           "find_show": "இதோ {x}!", "draw": "உன் முறை!", "draw_line": "{x} வரை",
           "draw_say": "உன் முறை! விரலால் {x} வரை, பிறகு 'முடிந்தது' தொடு.",
           "draw_yes": "எவ்வளவு அழகான ஓவியம்! நன்றி!", "draw_empty": "அட்டையில் விரலால் வரை, பிறகு 'முடிந்தது' தொடு."},
    "kn": {"find": "ಹುಡುಕು!", "find_line": "{x} ಮುಟ್ಟು", "find_say": "{x} ಎಲ್ಲಿದೆ? ಅದನ್ನು ಮುಟ್ಟು!",
           "find_yes": "ಹೌದು! ಇದು {x}!", "find_no": "ಇದು {y}. ಮತ್ತೆ ಪ್ರಯತ್ನಿಸು!",
           "find_show": "ಇಲ್ಲಿದೆ {x}!", "draw": "ನಿನ್ನ ಸರದಿ!", "draw_line": "{x} ಚಿತ್ರಿಸು",
           "draw_say": "ನಿನ್ನ ಸರದಿ! ಬೆರಳಿನಿಂದ {x} ಚಿತ್ರಿಸು, ನಂತರ 'ಮುಗಿಯಿತು' ಮುಟ್ಟು.",
           "draw_yes": "ಎಷ್ಟು ಸುಂದರ ಚಿತ್ರ! ಧನ್ಯವಾದ!", "draw_empty": "ಕಾರ್ಡ್ ಮೇಲೆ ಬೆರಳಿನಿಂದ ಚಿತ್ರಿಸು, ನಂತರ 'ಮುಗಿಯಿತು' ಮುಟ್ಟು."},
    "te": {"find": "కనిపెట్టు!", "find_line": "{x}ని తాకు", "find_say": "{x} ఎక్కడ ఉంది? దాన్ని తాకు!",
           "find_yes": "అవును! ఇది {x}!", "find_no": "ఇది {y}. మళ్ళీ ప్రయత్నించు!",
           "find_show": "ఇదిగో {x}!", "draw": "నీ వంతు!", "draw_line": "{x} గీయి",
           "draw_say": "నీ వంతు! వేలితో {x} గీయి, తర్వాత 'అయిపోయింది' తాకు.",
           "draw_yes": "ఎంత అందమైన బొమ్మ! ధన్యవాదాలు!", "draw_empty": "కార్డు మీద వేలితో గీయి, తర్వాత 'అయిపోయింది' తాకు."},
}

# words that say one thing becomes or makes another: the scene gets arrows
_FLOW = re.compile(r"\b(?:make|makes|made|making|turn|turns|turned|become|becomes|became|gives?|gave|produces?|"
                   r"changes?|into|forms?|grows? into|helps?)\b|→|से बन|बनत|ആയി മാറ|ഉണ്ടാക്കുന|மாறு|உருவா|ಆಗುತ್ತ|"
                   r"ತಯಾರಿಸ|మారు|తయారు", re.I)


def phrase(lang, key, **kw):
    table = PHRASES.get(lang) or PHRASES["en"]
    return (table.get(key) or PHRASES["en"][key]).format(**kw)


def name(pic, lang="en"):
    """The drawing's name in the lesson's language (None if it has none)."""
    names = NAMES.get(pic)
    if not names:
        return None
    return names[_LANGS.index(lang)] if lang in _LANGS else names[0]


# ------------------------------------------------------------------ scenes
def _move(shape, s, ox, oy, g):
    out = dict(shape)
    for k in ("x", "y"):
        if k in out:
            out[k] = round(out[k] * s + (ox if k == "x" else oy), 1)
    for k in ("r", "rx", "ry", "w", "h"):
        if k in out:
            out[k] = round(out[k] * s, 1)
    if "pts" in out:
        out["pts"] = [round(v * s + (ox if i % 2 == 0 else oy), 1) for i, v in enumerate(out["pts"])]
    if out.get("lw"):
        out["lw"] = round(max(1.0, out["lw"] * max(s, 0.6)), 1)
    if g is not None:
        out["g"] = g
    return out


def _arrow(x0, y0, x1, y1):
    import math
    a = math.atan2(y1 - y0, x1 - x0)
    hx, hy = x1 - 6 * math.cos(a), y1 - 6 * math.sin(a)
    px, py = -math.sin(a) * 4, math.cos(a) * 4
    return [pictures.L([x0, y0, hx, hy], ARROW, 2.5),
            pictures.P([x1, y1, hx + px, hy + py, hx - px, hy - py], ARROW)]


# where the parts go in the 100 x 100 box: (x, y, scale) for each, and the arrows between them
_LAYOUT = {
    1: ([(0, 0, 1.0)], []),
    2: ([(0, 24, 0.48), (52, 24, 0.48)], [((44, 48), (56, 48))]),
    3: ([(1, 2, 0.46), (53, 2, 0.46), (27, 52, 0.46)], [((44, 25), (56, 25)), ((70, 46), (60, 56))]),
}


def compose(names, lang="en", words=None, flow=False):
    """A picture from one to three drawings. `words`: the word in the step that named each drawing (the
    label when the drawing has no name in this language)."""
    names = [n for n in dict.fromkeys(names) if n in pictures.PICTURES][:3]
    while len(names) > 1 and sum(len(pictures.PICTURES[n][1]) for n in names) + 2 * (len(names) - 1) > BUDGET:
        names.pop()
    if not names:
        names = ["book"]
    spots, arrows = _LAYOUT[len(names)]
    shapes, parts = [], []
    for g, (n, (ox, oy, s)) in enumerate(zip(names, spots)):
        shapes += [_move(sh, s, ox, oy, g if len(names) > 1 or n in ANIM else None) for sh in pictures.PICTURES[n][1]]
        parts.append({"name": n, "label": name(n, lang) or (words or {}).get(n) or n,
                      "box": [ox, oy, round(100 * s, 1), round(100 * s, 1)], "anim": ANIM.get(n, "")})
    if flow:
        for (x0, y0), (x1, y1) in arrows:
            shapes += _arrow(x0, y0, x1, y1)
    if len(names) == 1 and not ANIM.get(names[0]):
        for sh in shapes:
            sh.pop("g", None)
    return {"name": "+".join(names), "emoji": "".join(pictures.PICTURES[n][0] for n in names),
            "shapes": shapes, "parts": parts}


def _named(text):
    """{picture: the first word in the text that names it}, most often named first."""
    found = {}
    for n, m in pictures._MATCH.items():
        hits = m.findall(text or "")
        if hits:
            found[n] = (len(hits), hits[0])
    order = list(pictures.PICTURES)
    return {n: w for n, (c, w) in sorted(found.items(), key=lambda kv: (-kv[1][0], order.index(kv[0])))}


def step_text(st):
    return " ".join([st.get("title") or ""] + list(st.get("lines") or []) + [st.get("say") or ""])


def for_step(st, lang="en"):
    """The picture for a step: its own drawing, and up to two more that its words name."""
    if st.get("scene"):  # a find step: the drawings to choose from
        return compose(st["scene"], lang)
    if st.get("draw"):
        return {"name": "blank", "emoji": "", "shapes": [], "parts": []}
    text = step_text(st)
    # a maths problem in the words: draw that problem being worked out (mathscene.py), not the abacus.
    # Questions and "your turn" steps get the problem without its answer.
    if st.get("kind") not in ("title", "done"):
        sc = mathscene.scene(text, reveal=st.get("kind") not in ("quiz", "activity", "check"))
        if sc:
            return sc
    named = _named(text)
    main = st.get("picture") or next(iter(named), "book")
    extra = [n for n in named if n != main][:2] if st.get("kind") not in ("title", "done") else []
    return compose([main] + extra, lang, named, flow=bool(extra and _FLOW.search(text)))


# ------------------------------------------------------------------ find and draw steps
def _seed(*parts):
    return int(hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:8], 16)


def for_curriculum(steps, cur, lang="en", key=""):
    """The lesson's steps, with the "find it" / "draw it" picture games only when the curriculum's teacher turned
    them on (Curriculum.picture_games). They are not from the book, so by default a lesson is only the book."""
    return activities(steps, lang, key) if cur is not None and getattr(cur, "picture_games", None) else steps


def activities(steps, lang="en", key=""):
    """The steps with a "find it" and a "draw it" step before the last one (lessons of 3 steps or more,
    about something that can be drawn). Deterministic: the same lesson always gets the same activities."""
    if len(steps) < 3 or any(s.get("kind") in ("find", "draw") for s in steps):
        return steps
    counts = {}
    for st in steps:
        for n in [st.get("picture")] + list(_named(step_text(st))):
            if n in NAMES:
                counts[n] = counts.get(n, 0) + 1
    if not counts:
        return steps
    target = max(counts, key=lambda n: (counts[n], -list(NAMES).index(n)))
    seed = _seed(key, target)
    # two other drawings, different from each other, that fit the shape budget with the right one (else
    # compose() would leave one out, and it could be the right one)
    size = lambda n: len(pictures.PICTURES[n][1])  # noqa: E731
    others = [n for n in NAMES if n not in counts]
    ring = others[seed % len(others):] + others[:seed % len(others)]
    pick = []
    for n in ring[::3] + ring:  # spread out, then anything that fits
        if len(pick) < 2 and n not in pick and size(target) + sum(map(size, pick)) + size(n) + 2 * (len(pick) + 1) <= BUDGET:
            pick.append(n)
    scene = [target] + pick
    k = seed % len(scene)
    scene = scene[k:] + scene[:k]  # the right answer is not always first
    x = name(target, lang)
    find = {"kind": "find", "title": phrase(lang, "find"), "lines": [phrase(lang, "find_line", x=x)],
            "say": phrase(lang, "find_say", x=x), "picture": target, "scene": scene, "find": target, "highlight": [x]}
    draw = {"kind": "draw", "title": phrase(lang, "draw"), "lines": [phrase(lang, "draw_line", x=x)],
            "say": phrase(lang, "draw_say", x=x), "picture": target, "draw": target, "highlight": [x]}
    return steps[:-1] + [find, draw] + steps[-1:]


def tap_reply(st, part, lang="en"):
    """What Mab Cat says when a part of the picture is tapped: its name, and the step's own sentence about
    it (from the curriculum) when there is one."""
    label = name(part, lang)
    word = _named(step_text(st)).get(part)
    sentence = ""
    if word:
        for s in list(st.get("lines") or []) + re.split(r"(?<=[.!?।])\s+", st.get("say") or ""):
            if word.lower() in s.lower():
                sentence = s.strip()
                break
    head = label or word or part
    return f"{head[:1].upper() + head[1:]}! {sentence}".strip()
