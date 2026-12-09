"""Turn extracted pages into a curriculum outline.

Heuristic, source-grounded structuring (works without an LLM):
  chapter  ← "Chapter/Unit/Lesson/Module N", "# Heading"
  topic    ← "N.N Title", "## Heading", short ALL-CAPS lines
  subtopic ← "N.N.N Title", "### Heading"
Within each section it collects learning objectives, definitions, examples,
activities and question/answer pairs — only from text that is actually in
the document, each with its page reference.
"""
import re

from . import topic_parts

CHAPTER_RE = re.compile(r"^(chapter|unit|lesson|module|part)\s+([\dIVXivx]+|[a-z]+)\b[\s:.\-–]*(.*)$", re.I)
TOPIC_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\s+([^\d].{1,90})$")
TOPIC_WORD_RE = re.compile(r"^topic\s+\d{1,2}(?:\.\d{1,2}){0,2}\s*[:.\-–]?\s+\S.{0,100}$", re.I)  # "Topic 1.1: Count within 1,000"
SUBTOPIC_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{1,2})\s+(.{2,90})$")
MD_RE = re.compile(r"^(#{1,4})\s+(.+)$")
GRADE_RE = re.compile(r"\b(?:grade|class|std\.?|standard|year)\s*[-:]?\s*(\d{1,2}|[ivx]{1,4})\b", re.I)
SUBJECTS = ["mathematics", "maths", "math", "science", "physics", "chemistry", "biology", "english", "malayalam",
            "hindi", "tamil", "kannada", "telugu", "social science", "social studies", "history", "geography", "civics",
            "computer science", "coding", "environmental studies", "evs", "economics", "art", "music"]

SECTION_KEYS = {
    "objectives": re.compile(r"^(learning\s+)?(objectives?|outcomes?|goals?)\b|^students\s+will\b|^by the end of", re.I),
    "activities": re.compile(r"^(activity|activities|try this|do it yourself|experiment|project)\b", re.I),
    "questions": re.compile(r"^(exercises?|questions?|review questions?|check your (understanding|progress)|let us (answer|recall)|quiz|assessment)\b", re.I),
    "definitions": re.compile(r"^(key (words|terms|concepts)|glossary|definitions?|vocabulary|new words)\b", re.I),
    "examples": re.compile(r"^(examples?|for example|e\.g\.)\b", re.I),
}
DEF_RE = re.compile(r"^(?:the\s+|an?\s+)?([A-Za-z][A-Za-z\- ]{1,40}?)\s+(?:is|are|means|refers to|is called|is defined as)\s+(.{8,300}?[.!])", re.I)
COLON_DEF_RE = re.compile(r"^([A-Za-z][A-Za-z\- ]{1,40})\s*[:–\-]\s+(.{8,300})$")
ANSWER_RE = re.compile(r"^(answer|ans|a)\s*[:.)\-]\s*(.+)$", re.I)
BULLET_RE = re.compile(r"^\s*(?:[-•*▪●]|\d{1,2}[.)]|[a-z][.)]|\([a-z0-9]\))\s+")
STOP_TERMS = {"this", "it", "that", "there", "these", "they", "he", "she", "we", "you", "i", "which", "what"}


def clean_line(line):
    return re.sub(r"\s+", " ", line).strip()


def _strip_bullet(line):
    return BULLET_RE.sub("", line).strip()


def detect_meta(pages, filename=""):
    head = " ".join(p["text"][:1500] for p in pages[:2]) + " " + filename.replace("_", " ")
    grade = ""
    m = GRADE_RE.search(head)
    if m:
        grade = m.group(1).upper() if not m.group(1).isdigit() else m.group(1)
    low = head.lower()
    subject = next((s for s in SUBJECTS if re.search(rf"\b{re.escape(s)}\b", low)), "")
    subject = {"maths": "mathematics", "math": "mathematics", "evs": "environmental studies"}.get(subject, subject)
    return {"grade": grade, "subject": subject.title()}


def heading_level(line):
    """Return (level, title) or None. level: chapter | topic | subtopic."""
    m = MD_RE.match(line)
    if m:
        n = len(m.group(1))
        title = m.group(2).strip()
        if any(k.match(title) for k in SECTION_KEYS.values()) and len(title.split()) <= 5:
            return None  # "Exercises", "Learning Objectives"… are sections, not topics
        cm = CHAPTER_RE.match(title)
        if n == 1 or cm:
            return "chapter", title
        return ("topic" if n == 2 else "subtopic"), re.sub(r"^\d+(\.\d+)+\s+", "", title)
    if TOPIC_WORD_RE.match(line) and not line.endswith("."):
        return "topic", line
    m = CHAPTER_RE.match(line)
    if m and len(line) < 120:
        return "chapter", line
    m = SUBTOPIC_RE.match(line)
    if m and not line.endswith("."):
        return "subtopic", m.group(4).strip()
    m = TOPIC_RE.match(line)
    if m and not line.endswith(".") and len(line.split()) <= 12:
        return "topic", m.group(3).strip()
    letters = [c for c in line if c.isalpha()]
    if 2 <= len(line.split()) <= 8 and len(line) < 70 and letters and all(c.isupper() for c in letters if c.isascii()) \
            and sum(c.isascii() for c in letters) > len(letters) * 0.8 and not any(k.match(line) for k in SECTION_KEYS.values()):
        return "topic", line.title()
    return None


def merge_wrapped(text):
    """Join lines that a PDF wrapped mid-sentence, so sentences can be parsed."""
    out = []
    for raw in text.splitlines():
        line = clean_line(raw)
        if (out and out[-1] and line and len(out[-1]) >= 60 and not re.search(r"[.?!:;]$", out[-1])
                and not BULLET_RE.match(line) and not MD_RE.match(line) and not heading_level(line)
                and not topic_parts.heading(line)
                and not ANSWER_RE.match(line)):
            out[-1] = out[-1] + " " + line
        else:
            out.append(line)
    return out


def _new_section(level, title, page):
    return {"level": level, "title": title[:290], "page": page, "lines": [], "units": [], "objectives": [],
            "definitions": [], "examples": [], "activities": [], "questions": [], "children": [], "parts": {}}


# a part of a topic (topic_parts.py) and how its lines are read: objectives and examples as before; problems,
# answers and standards are kept whole and made into questions once the section is read
PART_MODE = {"objective": "objectives", "examples": "examples", "practice": "practice", "assessment": "assessment",
             "answers": "answers", "standards": "standards", "hints": "hints", "misconceptions": "misconceptions"}


def structure(pages, title_hint=""):
    """Return {"meta": {...}, "chapters": [section…]} — sections nest chapter → topic → subtopic."""
    meta = detect_meta(pages, title_hint)
    chapters, chapter, topic, current = [], None, None, None
    mode, last_q, part = None, None, None

    def ensure_chapter(page):
        nonlocal chapter
        if chapter is None:
            chapter = _new_section("chapter", title_hint or "Chapter 1", page)
            chapter["auto"] = True  # made for text before the first heading
            chapters.append(chapter)
        return chapter

    for p in pages:
        page = p["page"]
        for line in merge_wrapped(p["text"]):
            if not line:
                continue
            ph = topic_parts.heading(line)
            if ph:  # "Practice Problems", "Answer Key"…: a part of the topic above, not a lesson of its own
                part, scope = ph
                if scope == "chapter":
                    current = chapter or ensure_chapter(page)
                else:
                    current = current or ensure_chapter(page)
                    lvl = topic_parts.md_level(line)
                    if current["level"] == "subtopic" and topic is not None and lvl and lvl <= 3:
                        current = topic  # a "### Practice" heading ends the subtopic before it
                mode, last_q = PART_MODE.get(part), None
                continue
            h = heading_level(line)
            if h:
                level, title = h
                mode, part = None, None
                if level == "chapter":
                    chapter = _new_section("chapter", title, page)
                    chapters.append(chapter)
                    topic = None
                    current = chapter
                elif level == "topic":
                    topic = _new_section("topic", title, page)
                    ensure_chapter(page)["children"].append(topic)
                    current = topic
                else:
                    sub = _new_section("subtopic", title, page)
                    (topic or ensure_chapter(page))["children"].append(sub)
                    current = sub
                continue
            sec = current or ensure_chapter(page)
            text = _strip_bullet(line.lstrip("#").strip())
            key = next((k for k, rx in SECTION_KEYS.items() if rx.match(text)), None)
            if key and len(text.split()) <= 8 and not text.endswith("?"):
                mode = key
                if key == "examples":  # "Example 1: Find 23 + 45." is the example itself, not only a label
                    keep = re.sub(r"^(examples?\s*\d*|for example|e\.g\.)\s*[:.\-–]?\s*", "", text, flags=re.I)
                    text = text if keep and not re.fullmatch(r"\d+[:.]?", keep) else ""
                else:
                    rest = re.split(r"[:\-–]", text, maxsplit=1)
                    text = rest[1].strip() if len(rest) > 1 else ""
                if not text:
                    continue
            src = {"page": page}
            sec["lines"].append((page, line))
            unit = {"page": page, "text": line, "kind": "text", "mode": mode}  # for the semantic chunker
            sec["units"].append(unit)
            sec["parts"].setdefault(part or "body", []).append({"page": page, "text": line})
            if mode in ("practice", "assessment"):
                # a numbered problem starts a question chunk; its other lines stay with it
                prev = sec["units"][-2] if len(sec["units"]) > 1 else None
                starts = topic_parts.ITEM_RE.match(line) or BULLET_RE.match(line) or not prev \
                    or prev.get("mode") != "questions"
                unit["kind"], unit["mode"] = ("question" if starts else "answer"), "questions"
                continue
            if mode == "answers":
                unit["kind"] = "answer_key"
                continue
            if mode in ("standards", "hints", "misconceptions"):
                continue
            am = ANSWER_RE.match(text)
            if am and last_q is not None:
                last_q["answer"] = am.group(2).strip()
                unit["kind"] = "answer"
                continue
            if text.endswith("?") and len(text) > 8:
                last_q = {"question": text, "answer": "", **src}
                sec["questions"].append(last_q)
                unit["kind"] = "question"
                continue
            if mode == "objectives":
                sec["objectives"].append(text)
                unit["kind"] = "objective"
            elif mode == "activities":
                sec["activities"].append({"text": text, **src})
                unit["kind"] = "activity"
            elif mode == "examples" or re.match(r"^(for example|example|e\.g\.)", text, re.I):
                sec["examples"].append({"text": re.sub(r"^(for example|example\s*\d*|e\.g\.)\s*[:,.\-]?\s*", "", text, flags=re.I) or text, **src})
                unit["kind"] = "example"
            elif mode == "definitions":
                m = COLON_DEF_RE.match(text) or DEF_RE.match(text)
                unit["kind"] = "definition"
                if m:
                    sec["definitions"].append({"term": m.group(1).strip(), "meaning": m.group(2).strip(), **src})
            else:
                for sent in re.split(r"(?<=[.!])\s+", text):
                    m = DEF_RE.match(sent)
                    if m and m.group(1).split()[0].lower() not in STOP_TERMS and len(m.group(1).split()) <= 4:
                        term = m.group(1).strip()
                        if not any(d["term"].lower() == term.lower() for d in sec["definitions"]):
                            sec["definitions"].append({"term": term, "meaning": sent.strip(), **src})
    def finish(sec):  # the problems of its practice and assessment parts, with the answer key's answers
        sec["questions"] += topic_parts.questions_from(sec["parts"])
        for c in sec["children"]:
            finish(c)
    for ch in chapters:
        finish(ch)
    # a title page before the first chapter ("Mathematics", "Grade 2") is not a lesson of its own
    if len(chapters) > 1 and chapters[0].get("auto") and _front_matter(chapters[0]):
        chapters.pop(0)
    return {"meta": meta, "chapters": chapters}


def _front_matter(sec):
    """Only a few title-page words: no topics, questions, examples, activities, objectives or definitions."""
    if sec["children"] or any(sec[k] for k in ("questions", "examples", "activities", "objectives", "definitions")):
        return False
    return sum(len(l.split()) for _, l in sec["lines"]) <= 30


def section_text(sec):
    return "\n".join(l for _, l in sec["lines"])


def chunk_section(sec, words=120, overlap=30):
    """Split a section into overlapping chunks, keeping the page of each chunk's first line."""
    out, buf, buf_page = [], [], None
    for page, line in sec["lines"]:
        if buf_page is None:
            buf_page = page
        buf.extend(line.split())
        while len(buf) >= words:
            out.append({"page": buf_page, "text": " ".join(buf[:words])})
            buf = buf[words - overlap:]
            buf_page = page
    if buf:
        out.append({"page": buf_page or sec["page"], "text": " ".join(buf)})
    if out:
        out[0]["text"] = f"{sec['title']}: {out[0]['text']}"
    return out


# ---------------------------------------------------------------- semantic chunks
CHUNK_WORDS = 160          # explanation text is packed up to about this many words, at line/sentence ends
EXAMPLE_MAX_WORDS = 480    # a worked example longer than this starts a new chunk at its next line
CONTENT_TYPES = ("explanation", "definition", "example", "exercise", "question", "activity", "objective", "answer_key",
                 "description", "procedure", "step", "hint", "misconception", "problem", "assessment", "standard",
                 "instructions")
FORMULA_RE = re.compile(r"[=±×÷√∑∫≤≥≠^]|\d\s*[-+*/]\s*\d|\b(?:sin|cos|tan|log)\b")
NEW_EXAMPLE_RE = re.compile(r"^\W*(for example|example\b|e\.g\.|illustration\b|solved example)", re.I)
HARD_Q_RE = re.compile(r"\b(prove|justify|analy[sz]e|evaluate|compare|differentiate|derive|calculate|solve)\b", re.I)
MID_Q_RE = re.compile(r"\b(why|how|explain|describe|difference|find|give reasons?|what happens)\b", re.I)


def script_language(text, default="en"):
    """The language of a chunk by its letters (Malayalam, Hindi, Tamil, Kannada, Telugu script, else Latin)."""
    from ..speech.language.code_switching import char_lang
    counts = {}
    for ch in text or "":
        lang = char_lang(ch)
        if lang:
            counts[lang] = counts.get(lang, 0) + 1
    if not counts:
        return default
    indic = max((l for l in counts if l != "en"), key=counts.get, default=None)
    if indic and counts[indic] >= 0.25 * sum(counts.values()):  # an English term in a Malayalam book is still Malayalam
        return indic
    return max(counts, key=counts.get)


def difficulty(content_type, text):
    """1 easy · 2 medium · 3 hard — a rough guide for picking practice, not a grade."""
    if content_type in ("objective", "definition"):
        return 1
    if content_type in ("question", "exercise"):
        return 3 if HARD_Q_RE.search(text) else 2 if MID_Q_RE.search(text) else 1
    if content_type in ("example", "activity"):
        return 2
    sents = [x for x in re.split(r"(?<=[.!?])\s+", text) if x.strip()]
    avg = sum(len(x.split()) for x in sents) / max(len(sents), 1)
    return 3 if avg > 22 else 2 if avg > 14 else 1


def _split_long_line(line, limit):
    """A very long line split only between sentences; a line with a formula is never split."""
    if len(line.split()) <= limit or FORMULA_RE.search(line):
        return [line]
    out, cur = [], []
    for sent in re.split(r"(?<=[.!?])\s+", line):
        if cur and len(" ".join(cur + [sent]).split()) > limit:
            out.append(" ".join(cur))
            cur = []
        cur.append(sent)
    if cur:
        out.append(" ".join(cur))
    return out


def semantic_chunks(sec, words=CHUNK_WORDS):
    """Chunks that keep meaning together: a question with its answer, a worked example with its steps and
    solution, a formula line whole, the objectives together, definitions and explanation text packed at line
    or sentence ends. Each: {"page", "pages", "text", "content_type", "difficulty"}; the text starts with the
    section title (so a chunk found on its own still says what it is about)."""
    groups = []  # [kind, mode, [units]]

    def add(kind, unit, mode=None):
        groups.append([kind, mode, [unit]])

    for u in sec.get("units") or [{"page": p, "text": l, "kind": "text", "mode": None} for p, l in sec["lines"]]:
        kind = u["kind"]
        last = groups[-1] if groups else None
        n_last = sum(len(x["text"].split()) for x in last[2]) if last else 0
        if kind == "answer" and last and last[0] == "question":
            last[2].append(u)
        elif kind == "question":
            add("question", u, u.get("mode"))
        elif kind == "example":
            if last and last[0] == "example" and not NEW_EXAMPLE_RE.match(_strip_bullet(u["text"])) \
                    and n_last < EXAMPLE_MAX_WORDS:
                last[2].append(u)
            else:
                add("example", u)
        elif kind == "objective" and last and last[0] == "objective":
            last[2].append(u)
        elif kind == "answer_key":
            if last and last[0] == "answer_key":
                last[2].append(u)
            else:
                add("answer_key", u)
        elif kind in ("definition", "activity", "text", "answer"):
            kind = "text" if kind == "answer" else kind
            n_u = len(u["text"].split())
            if last and last[0] == kind and n_last + n_u <= words:
                last[2].append(u)
            elif n_u > words:
                for part in _split_long_line(u["text"], words):
                    add(kind, {**u, "text": part})
            else:
                add(kind, u)
        else:
            add(kind, u)
    out = []
    title = sec["title"]
    for kind, mode, units in groups:
        body = "\n".join(x["text"] for x in units).strip()
        if not body:
            continue
        ctype = {"text": "explanation", "question": "exercise" if mode == "questions" else "question"}.get(kind, kind)
        pages = sorted({x["page"] for x in units})
        out.append({"page": units[0]["page"], "pages": pages, "text": f"{title}: {body}", "content_type": ctype,
                    "difficulty": difficulty(ctype, body)})
    return out
