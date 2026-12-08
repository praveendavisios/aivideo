"""Step-by-step lessons on Mab Cat's whiteboard.

A lesson from an assigned curriculum is taught in small steps. For each step Mab Cat writes a few lines
on the board, draws a picture (pictures.py) and says the step in a friendly way. The screen moves on
after Mab Cat has finished speaking (or when the child says "next" / taps Next); "again" repeats a step
and "back" goes to the one before. After the steps come the curriculum's quiz questions, then stars and
the next lesson.

Steps are made from the lesson plan, which is built from the uploaded curriculum only:
  - with a language model configured, it splits the plan into board steps (cached on the plan, made
    again when a teacher edits the plan), told to use only the plan's facts;
  - otherwise they are built here from the plan's text (offline and deterministic).
Messages: teach_show / teach_close out, teach_next / teach_back / teach_repeat / teach_close in
(docs/mabcat/WEBSOCKET_PROTOCOL.md section 8).
"""
import hashlib
import json
import logging
import re

from .. import languages
from . import llm, pictures, scenes

log = logging.getLogger("mabcat.lesson_board")

MAX_EXPLAIN_STEPS = 5
SRC_KEYS = ("introduction", "explanation", "story", "key_terms", "real_life_examples", "activities", "learning_objectives")
EMOTION = {"title": "excited", "explain": "speaking", "words": "happy", "example": "happy", "activity": "excited",
           "recap": "encouraging"}

PHRASES = {
    "en": {"today": "Today we will learn", "learn": "Let's learn", "know": "Did you know?", "what_is": "What {v} {x}?",
           "words": "Key words", "means": "{term} means {meaning}", "words_say": "Here are some important words.",
           "example": "In real life", "example_say": "Here's an example: {x}", "try": "Try this!",
           "try_say": "Try this with a grown-up: {x}", "remember": "Let's remember",
           "remember_say": "Let's remember what we learned.", "quiz_say": "Quiz time! Let's see what you remember.",
           "done": "Well done!", "score": "You got {right} out of {total}!", "next": "Next lesson: {x}",
           "next_say": "Next, we will learn {x}. Say next when you're ready!",
           "all_done": "You finished all the lessons! Amazing!", "go_on": "Now, let's go on with our lesson.",
           "stopped": "Okay, we'll stop here. We can learn more later!",
           "empty": "I couldn't find an explanation for this topic in your lessons yet, so let's ask your teacher.",
           "hello": "Hi {name}!"},
    "hi": {"today": "आज हम सीखेंगे", "learn": "चलो सीखें", "know": "क्या तुम जानते हो?", "what_is": "{x} क्या है?",
           "words": "खास शब्द", "means": "{term} का मतलब है: {meaning}", "words_say": "ये कुछ ज़रूरी शब्द हैं।",
           "example": "असली ज़िंदगी में", "example_say": "एक उदाहरण देखो: {x}", "try": "यह करके देखो!",
           "try_say": "किसी बड़े के साथ यह करके देखो: {x}", "remember": "चलो याद करें",
           "remember_say": "चलो, जो सीखा उसे याद करें।", "quiz_say": "क्विज़ का समय! देखते हैं तुम्हें क्या याद है।",
           "done": "बहुत बढ़िया!", "score": "तुमने {total} में से {right} सही किए!", "next": "अगला पाठ: {x}",
           "next_say": "अगली बार हम {x} सीखेंगे। तैयार हो तो 'आगे' बोलो!",
           "all_done": "तुमने सारे पाठ पूरे कर लिए! शाबाश!", "go_on": "अब अपना पाठ आगे बढ़ाते हैं।",
           "stopped": "ठीक है, यहीं रुकते हैं। बाद में और सीखेंगे!",
           "empty": "मुझे तुम्हारे पाठ में इसकी व्याख्या अभी नहीं मिली, चलो अपने टीचर से पूछते हैं।",
           "hello": "नमस्ते {name}!"},
    "ml": {"today": "ഇന്ന് നമ്മൾ പഠിക്കുന്നത്", "learn": "നമുക്ക് പഠിക്കാം", "know": "നിനക്കറിയാമോ?",
           "what_is": "{x} എന്താണ്?", "words": "പ്രധാന വാക്കുകൾ", "means": "{term} എന്നാൽ {meaning}",
           "words_say": "ചില പ്രധാന വാക്കുകൾ ഇതാ.", "example": "ജീവിതത്തിൽ", "example_say": "ഒരു ഉദാഹരണം നോക്കാം: {x}",
           "try": "ഇത് ചെയ്തു നോക്കൂ!", "try_say": "ഒരു മുതിർന്നയാളുടെ കൂടെ ഇത് ചെയ്തു നോക്കൂ: {x}",
           "remember": "നമുക്ക് ഓർക്കാം", "remember_say": "നമ്മൾ പഠിച്ചത് ഓർക്കാം.",
           "quiz_say": "ക്വിസ് സമയം! നിനക്ക് എന്തൊക്കെ ഓർമ്മയുണ്ടെന്ന് നോക്കാം.", "done": "വളരെ നന്നായി!",
           "score": "{total}-ൽ {right} ശരി!", "next": "അടുത്ത പാഠം: {x}",
           "next_say": "അടുത്തതായി നമ്മൾ {x} പഠിക്കും. തയ്യാറാകുമ്പോൾ 'അടുത്തത്' എന്ന് പറയൂ!",
           "all_done": "എല്ലാ പാഠങ്ങളും കഴിഞ്ഞു! അടിപൊളി!", "go_on": "ഇനി നമുക്ക് പാഠം തുടരാം.",
           "stopped": "ശരി, ഇവിടെ നിർത്താം. പിന്നീട് കൂടുതൽ പഠിക്കാം!",
           "empty": "ഈ വിഷയത്തിന്റെ വിശദീകരണം നിന്റെ പാഠങ്ങളിൽ ഇതുവരെ കണ്ടില്ല, ടീച്ചറോട് ചോദിക്കാം.",
           "hello": "ഹായ് {name}!"},
    "ta": {"today": "இன்று நாம் கற்பது", "learn": "கற்றுக்கொள்வோம்", "know": "உனக்குத் தெரியுமா?",
           "what_is": "{x} என்றால் என்ன?", "words": "முக்கிய சொற்கள்", "means": "{term} என்றால் {meaning}",
           "words_say": "இதோ சில முக்கிய சொற்கள்.", "example": "வாழ்க்கையில்", "example_say": "ஒரு உதாரணம் பார்ப்போம்: {x}",
           "try": "இதைச் செய்து பார்!", "try_say": "ஒரு பெரியவருடன் இதைச் செய்து பார்: {x}",
           "remember": "நினைவில் கொள்வோம்", "remember_say": "நாம் கற்றதை நினைவுகூர்வோம்.",
           "quiz_say": "வினாடி வினா நேரம்! உனக்கு என்ன நினைவிருக்கிறது என்று பார்ப்போம்.", "done": "மிகவும் நன்று!",
           "score": "{total}-இல் {right} சரி!", "next": "அடுத்த பாடம்: {x}",
           "next_say": "அடுத்து நாம் {x} கற்போம். தயாரானதும் 'அடுத்து' என்று சொல்!",
           "all_done": "எல்லா பாடங்களையும் முடித்துவிட்டாய்! அருமை!", "go_on": "இப்போது நம் பாடத்தைத் தொடர்வோம்.",
           "stopped": "சரி, இங்கே நிறுத்துவோம். பிறகு மேலும் கற்போம்!",
           "empty": "இந்தத் தலைப்புக்கான விளக்கம் உன் பாடங்களில் இன்னும் இல்லை, உன் ஆசிரியரிடம் கேட்போம்.",
           "hello": "வணக்கம் {name}!"},
    "kn": {"today": "ಇಂದು ನಾವು ಕಲಿಯುವುದು", "learn": "ಕಲಿಯೋಣ", "know": "ನಿನಗೆ ಗೊತ್ತಾ?", "what_is": "{x} ಎಂದರೇನು?",
           "words": "ಮುಖ್ಯ ಪದಗಳು", "means": "{term} ಎಂದರೆ {meaning}", "words_say": "ಇಲ್ಲಿ ಕೆಲವು ಮುಖ್ಯ ಪದಗಳಿವೆ.",
           "example": "ನಿಜ ಜೀವನದಲ್ಲಿ", "example_say": "ಒಂದು ಉದಾಹರಣೆ ನೋಡೋಣ: {x}", "try": "ಇದನ್ನು ಮಾಡಿ ನೋಡು!",
           "try_say": "ದೊಡ್ಡವರ ಜೊತೆ ಇದನ್ನು ಮಾಡಿ ನೋಡು: {x}", "remember": "ನೆನಪಿಸಿಕೊಳ್ಳೋಣ",
           "remember_say": "ನಾವು ಕಲಿತದ್ದನ್ನು ನೆನಪಿಸಿಕೊಳ್ಳೋಣ.", "quiz_say": "ರಸಪ್ರಶ್ನೆ ಸಮಯ! ನಿನಗೆ ಏನು ನೆನಪಿದೆ ನೋಡೋಣ.",
           "done": "ತುಂಬಾ ಚೆನ್ನಾಗಿದೆ!", "score": "{total}ರಲ್ಲಿ {right} ಸರಿ!", "next": "ಮುಂದಿನ ಪಾಠ: {x}",
           "next_say": "ಮುಂದೆ ನಾವು {x} ಕಲಿಯುತ್ತೇವೆ. ಸಿದ್ಧವಾದಾಗ 'ಮುಂದೆ' ಎಂದು ಹೇಳು!",
           "all_done": "ಎಲ್ಲಾ ಪಾಠಗಳನ್ನು ಮುಗಿಸಿದೆ! ಅದ್ಭುತ!", "go_on": "ಈಗ ನಮ್ಮ ಪಾಠ ಮುಂದುವರಿಸೋಣ.",
           "stopped": "ಸರಿ, ಇಲ್ಲಿಗೆ ನಿಲ್ಲಿಸೋಣ. ಆಮೇಲೆ ಇನ್ನಷ್ಟು ಕಲಿಯೋಣ!",
           "empty": "ಈ ವಿಷಯದ ವಿವರಣೆ ನಿನ್ನ ಪಾಠಗಳಲ್ಲಿ ಇನ್ನೂ ಸಿಗಲಿಲ್ಲ, ನಿನ್ನ ಶಿಕ್ಷಕರನ್ನು ಕೇಳೋಣ.",
           "hello": "ನಮಸ್ಕಾರ {name}!"},
    "te": {"today": "ఈ రోజు మనం నేర్చుకునేది", "learn": "నేర్చుకుందాం", "know": "నీకు తెలుసా?",
           "what_is": "{x} అంటే ఏమిటి?", "words": "ముఖ్యమైన పదాలు", "means": "{term} అంటే {meaning}",
           "words_say": "ఇవిగో కొన్ని ముఖ్యమైన పదాలు.", "example": "నిజ జీవితంలో", "example_say": "ఒక ఉదాహరణ చూద్దాం: {x}",
           "try": "ఇది చేసి చూడు!", "try_say": "పెద్దవాళ్ళతో కలిసి ఇది చేసి చూడు: {x}",
           "remember": "గుర్తు చేసుకుందాం", "remember_say": "మనం నేర్చుకున్నది గుర్తు చేసుకుందాం.",
           "quiz_say": "క్విజ్ సమయం! నీకు ఏం గుర్తుందో చూద్దాం.", "done": "చాలా బాగుంది!",
           "score": "{total}లో {right} సరైనవి!", "next": "తర్వాతి పాఠం: {x}",
           "next_say": "తర్వాత మనం {x} నేర్చుకుందాం. సిద్ధంగా ఉన్నప్పుడు 'తర్వాత' అని చెప్పు!",
           "all_done": "అన్ని పాఠాలు పూర్తి చేశావు! అద్భుతం!", "go_on": "ఇప్పుడు మన పాఠం కొనసాగిద్దాం.",
           "stopped": "సరే, ఇక్కడ ఆపుదాం. తర్వాత ఇంకా నేర్చుకుందాం!",
           "empty": "ఈ విషయానికి వివరణ నీ పాఠాల్లో ఇంకా దొరకలేదు, మీ టీచర్‌ని అడుగుదాం.",
           "hello": "నమస్తే {name}!"},
}


def phrase(lang, key, **kw):
    table = PHRASES.get(languages.base(lang) or "en") or PHRASES["en"]
    return (table.get(key) or PHRASES["en"][key]).format(**kw)


# ------------------------------------------------------------------ what the child says during a lesson
_INTENTS = [
    ("close", re.compile(r"\b(stop( the)? (lesson|class|teaching)|end (the )?lesson|i'?m tired|no more|that'?s enough)\b"
                         r"|बस करो|रुक जाओ|നിർത്ത്|நிறுத்து|ನಿಲ್ಲಿಸು|ఆపు", re.I)),
    ("back", re.compile(r"\b(go back|back|previous( one)?|before that)\b|पीछे|पिछला|പിന്നോട്ട്|മുമ്പത്തെ|பின்னால்|முந்தைய"
                        r"|ಹಿಂದೆ|ಹಿಂದಿನ|వెనక్కి", re.I)),
    ("repeat", re.compile(r"\b(again|repeat( that| it)?|say (it|that) again|once more|one more time|pardon)\b"
                          r"|फिर से|दोबारा|വീണ്ടും|மீண்டும்|ಮತ್ತೆ|మళ్ళీ|మళ్లీ", re.I)),
    ("next", re.compile(r"\b(next( one| step| lesson)?|ok(ay)?|yes|yeah|yep|sure|go on|continue|carry on|ready|got it|"
                        r"i understand|understood|done|move on|let'?s go|go ahead|i'?m ready)\b"
                        r"|आगे|अगला|ठीक है|हाँ|हां|അടുത്ത|ശരി|ഓക്കെ|അതെ|அடுத்து|சரி|ஆமா|ಮುಂದೆ|ಮುಂದಿನ|ಸರಿ|ಹೌದು"
                        r"|తర్వాత|తరువాత|సరే|అవును", re.I)),
]


def intent(text):
    """'next' / 'repeat' / 'back' / 'close' for a short command ("okay", "say it again"), else None.
    Longer sentences and questions are questions for Mab Cat, not commands."""
    t = (text or "").strip()
    if not t or t.endswith("?") or len(t.split()) > 6:
        return None
    for name, rx in _INTENTS:
        if rx.search(t):
            return name
    return None


LESSON_ASK = re.compile(r"\b(teach me|start (a |the |my |our )?(lesson|class)|next lesson|let'?s (learn|study|start)|"
                        r"i want to (learn|study)|can you teach|lesson (on|about)|learn about)\b|पढ़ाओ|सिखाओ|पाठ शुरू"
                        r"|പഠിപ്പിക്ക|പാഠം തുടങ്ങ|கற்றுக்கொடு|பாடம் தொடங்கு|ಕಲಿಸು|ಪಾಠ ಶುರು|నేర్పించు|పాఠం మొదలు", re.I)


def wants_lesson(text):
    return bool(LESSON_ASK.search(text or ""))


# ------------------------------------------------------------------ text helpers
def _clean(text):
    text = re.sub(r"\s*\[S\d+(?:\s*[,;]\s*S?\d+)*\]", "", str(text or ""))  # [S1] citation marks
    return re.sub(r"\s+", " ", text).strip()


def _meaning(t):
    """A key word's meaning without the word again: "Photosynthesis is the process…" → "the process…"."""
    m = _clean(t.get("meaning", ""))
    rest = re.sub(rf"^{re.escape(_clean(t.get('term', '')))}\s*(?:is|are|means|refers to|[:\-–—])\s+", "", m, flags=re.I)
    return rest or m


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?।])\s+", _clean(text)) if len(s.strip()) > 1]


def shorten(text, n):
    text = _clean(text)
    if len(text) <= n:
        return text
    cut = text[:n]
    for mark in (". ", "; ", ", "):
        i = cut.rfind(mark)
        if i >= n // 2:
            return cut[:i + (1 if mark == ". " else 0)].rstrip(",;")
    return cut[:cut.rfind(" ")].rstrip(",;:") + "…" if " " in cut else cut + "…"


def _chunks(sents, limit=190, per=2):
    out, cur = [], []
    for s in sents:
        if cur and (len(cur) >= per or len(" ".join(cur + [s])) > limit):
            out.append(cur)
            cur = []
        cur.append(s)
    if cur:
        out.append(cur)
    return out


_DEF = re.compile(r"^(?:an?\s+|the\s+)?([A-Za-z][A-Za-z' -]{1,40}?)\s+(is|are|means)\s+\w", re.I)


def _title_for(sent, i, node_title, lang):
    m = _DEF.match(sent)
    if m and len(m.group(1).split()) <= 4:
        verb = "are" if m.group(2).lower() == "are" else "is"
        return phrase(lang, "what_is", x=m.group(1).strip()[:1].upper() + m.group(1).strip()[1:], v=verb)
    if i == 0:
        return node_title
    return phrase(lang, "know" if i % 2 else "learn")


def _marks(lines, terms):
    text = " ".join(lines).lower()
    return [t for t in terms if t and t.lower() in text][:6]


def _step(kind, title, lines, say, picture, highlight=()):
    return {"kind": kind, "title": title, "lines": [x for x in lines if x], "say": say.strip(), "picture": picture,
            "highlight": list(highlight)}


# ------------------------------------------------------------------ offline steps
def offline_steps(node, content, persona="friendly", lang="en"):
    c = content or {}
    terms = [t for t in c.get("key_terms") or [] if isinstance(t, dict) and t.get("term")]
    term_names = [t["term"] for t in terms]
    body = c.get("story") if persona == "storyteller" and c.get("story") else c.get("explanation")
    sents = sentences(body)[:MAX_EXPLAIN_STEPS * 2]
    intro = _clean(c.get("introduction")) or f"Today we are going to learn about {node.title}!"
    lesson_pic = pictures.pick(" ".join([node.title] * 3 + [intro, " ".join(sents)]), "book")
    objectives = [shorten(o, 70) for o in c.get("learning_objectives") or [] if _clean(o)][:3]

    steps = [_step("title", node.title, objectives or [intro], intro, lesson_pic)]
    prev = lesson_pic
    chunks = _chunks(sents)[:MAX_EXPLAIN_STEPS]
    for i, chunk in enumerate(chunks):
        pic = pictures.pick(" ".join(chunk), lesson_pic, avoid=prev if i == 0 else None)
        steps.append(_step("explain", _title_for(chunk[0], i, node.title, lang), chunk, " ".join(chunk), pic,
                           _marks(chunk, term_names)))
        prev = pic
    if terms:
        shown = terms[:3]
        lines = [phrase(lang, "means", term=t["term"], meaning=shorten(_meaning(t), 90)) for t in shown]
        said = " ".join(phrase(lang, "means", term=t["term"], meaning=_meaning(t).rstrip(".")) + "." for t in shown)
        pic = pictures.pick(" ".join(t["term"] + " " + t.get("meaning", "") for t in shown), "book", avoid=prev)
        steps.append(_step("words", phrase(lang, "words"), lines, phrase(lang, "words_say") + " " + said, pic, term_names))
        prev = pic
    examples = [_clean(e) for e in c.get("real_life_examples") or [] if _clean(e)][:2]
    if examples:
        pic = pictures.pick(" ".join(examples), pictures.KIND_DEFAULT["example"], avoid=prev)
        steps.append(_step("example", phrase(lang, "example"), [shorten(e, 120) for e in examples],
                           phrase(lang, "example_say", x=" ".join(examples)), pic, _marks(examples, term_names)))
        prev = pic
    acts = [_clean(a) for a in c.get("activities") or [] if _clean(a)][:1]
    if acts:
        pic = pictures.pick(acts[0], pictures.KIND_DEFAULT["activity"], avoid=prev)
        steps.append(_step("activity", phrase(lang, "try"), [shorten(acts[0], 140)], phrase(lang, "try_say", x=acts[0]), pic))
    if len(chunks) >= 2:
        points = [shorten(ch[0], 70) for ch in chunks][:3]
        steps.append(_step("recap", phrase(lang, "remember"), points,
                           phrase(lang, "remember_say") + " " + " ".join(_clean(ch[0]) for ch in chunks[:3]),
                           pictures.pick(" ".join(points), "star", avoid=prev) if lesson_pic == prev else lesson_pic,
                           _marks(points, term_names)))
    if len(steps) == 1:  # nothing to explain in the uploaded documents
        steps.append(_step("explain", phrase(lang, "learn"), [phrase(lang, "empty")], phrase(lang, "empty"), "book"))
    return steps


# ------------------------------------------------------------------ language-model steps
def llm_steps(node, content, lang="en", grade=""):
    facts = {k: content.get(k) for k in SRC_KEYS if content.get(k)}
    name = (languages.LANGUAGES.get(languages.base(lang) or "en") or {}).get("name", "English")
    prompt = f"""You are Mab Cat, a friendly robot teacher of a grade {grade or '?'} child. Turn this lesson into 4 to 8 small
whiteboard steps, taught one at a time. Use ONLY facts from the lesson below; do not add any other facts.
Lesson "{node.title}": {json.dumps(facts, ensure_ascii=False)}
Write everything in {name}. Each step:
  "title": 2-5 words written big on the board,
  "lines": 1-3 short lines the teacher writes on the board (at most 8 words each),
  "say": 1-3 short, warm sentences Mab Cat says aloud (simple words for a child),
  "picture": the best fitting one of {pictures.names()}.
The first step introduces the topic; the last step sums it up.
Return JSON {{"steps": [{{"title": str, "lines": [str], "say": str, "picture": str}}]}}"""
    data = llm.chat_json([{"role": "user", "content": prompt}])
    steps = []
    for i, s in enumerate((data or {}).get("steps") or []):
        if not isinstance(s, dict) or not str(s.get("say") or "").strip():
            continue
        lines = [shorten(x, 80) for x in (s.get("lines") or []) if isinstance(x, str) and x.strip()][:3]
        text = " ".join([str(s.get("title") or "")] + lines + [str(s["say"])])
        pic = s.get("picture") if s.get("picture") in pictures.PICTURES else pictures.pick(text, "book")
        steps.append(_step("title" if not steps else "explain", shorten(str(s.get("title") or node.title), 48), lines,
                           _clean(s["say"]), pic))
    if len(steps) < 2:
        raise llm.LLMUnavailable("the model returned no usable board steps")
    return steps[:10]


def source_key(content):
    blob = json.dumps([content.get(k) for k in SRC_KEYS], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def steps_for(plan, node, persona="friendly", lang="en", grade="", base_lang=None, use_llm=True):
    """(steps, generator, cache) for a lesson plan in one language. `cache` is the plan content to store when
    the model made new steps (None otherwise). Steps cached before languages were recorded count as
    `base_lang` (the curriculum's language). use_llm=False: the cached steps or the offline ones, never a
    model call (the dashboard's preview)."""
    c = plan.content or {}
    key = source_key(c)
    lang = languages.base(lang) or "en"
    if lang == (languages.base(base_lang) or lang):
        # the plan's own language: the board says exactly what the (approved) plan says, sentence by sentence.
        # The model never rewrites it, so nothing appears that the teacher did not see (no "I am your AI teacher").
        return offline_steps(node, c, persona, lang), "plan", None
    cached = c.get("board_steps") if isinstance(c.get("board_steps"), dict) else None
    if cached and cached.get("key") == key and cached.get("steps") and cached.get("lang", languages.base(base_lang) or lang) == lang:
        return cached["steps"], cached.get("generator", "llm"), None
    other = ((c.get("board_steps_i18n") or {}).get(lang) if isinstance(c.get("board_steps_i18n"), dict) else None)
    if other and other.get("key") == key and other.get("steps"):
        return other["steps"], other.get("generator", "llm"), None
    if use_llm and llm.available():
        try:
            steps = llm_steps(node, c, lang, grade)
            gen = f"llm:{llm.model_name()}"
            entry = {"key": key, "generator": gen, "steps": steps, "lang": lang}
            if cached and cached.get("key") == key and cached.get("lang", languages.base(base_lang) or lang) != lang:  # keep the first language too
                return steps, gen, {**c, "board_steps_i18n": {**(c.get("board_steps_i18n") or {}), lang: entry}}
            return steps, gen, {**c, "board_steps": entry}
        except (llm.LLMUnavailable, ValueError, TypeError) as exc:
            log.warning("board steps from the model failed, building them offline: %s", exc)
    return offline_steps(node, c, persona, lang), "offline", None


# ------------------------------------------------------------------ messages
def show_message(session_id, node, steps, index, lang, image=None):
    st = steps[index]
    lang = languages.base(lang) or "en"
    pic = scenes.for_step(st, lang)  # a moving scene with parts to tap (scenes.py)
    msg = {"type": "teach_show", "session_id": session_id, "node_id": node.id, "lesson_title": node.title,
           "step": index + 1, "total": len(steps), "kind": st["kind"], "title": st["title"], "lines": st["lines"],
           "highlight": st.get("highlight") or [], "picture": pic,
           "image": image if st["kind"] == "title" else None, "auto_next": st["kind"] not in ("find", "draw"),
           "language": lang}
    chk = st.get("check")  # the step's one question (checks.py): the screen waits for the child
    if chk:
        from . import checks
        msg["check"] = checks.public(chk)
        msg["auto_next"] = False
        msg["waiting_for_student"] = True
        msg["lines"] = list(msg["lines"]) + [chk.get("board") or chk["question"]]
    if st.get("find"):
        msg["find"] = {"label": scenes.name(st["find"], lang)}  # which part is right stays on the server
    if st.get("draw"):
        msg["draw"] = {"label": scenes.name(st["draw"], lang), "picture": pictures.get(st["draw"])}
    return msg


def done_message(session_id, node, total_steps, right, total, lang, nxt=None, auto=False):
    lines = [phrase(lang, "score", right=right, total=total)] if total else []
    lines.append(phrase(lang, "next", x=nxt["title"]) if nxt else phrase(lang, "all_done"))
    return {"type": "teach_show", "session_id": session_id, "node_id": node.id, "lesson_title": node.title,
            "step": total_steps, "total": total_steps, "kind": "done", "title": phrase(lang, "done"), "lines": lines,
            "highlight": [], "picture": pictures.get("star"), "image": None, "stars": right, "out_of": total,
            "next_lesson": nxt, "auto_next": bool(auto and nxt), "language": languages.base(lang) or "en"}
