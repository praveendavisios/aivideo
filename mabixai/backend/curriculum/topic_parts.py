"""The parts of one topic: what a curriculum document says under "Learning Objective", "Teaching Procedure",
"Worked Examples", "Practice Problems", "Answer Key", "Topic Assessment" and "Curriculum Standards".

Such headings are parts of the topic above them, never lessons of their own. Documents read since this module
existed keep each part's lines on the topic (CurriculumNode.parts). Documents read before it made each such
heading a node of its own; those nodes are found here by their title and folded into their topic when shown or
taught, without changing the stored records.

Practice and assessment problems keep the document's own wording; each gets an id made from its topic and its
place (p3 = third practice problem, a1 = first assessment problem), the answer from the answer key (or an
"Answer:" line under it) and its page, so it can be traced to the source.
"""
import re

from sqlalchemy import select

PARTS = ("objective", "explanation", "procedure", "examples", "practice", "answers", "assessment", "standards",
         "hints", "misconceptions")
# after the part's name only a number ("Exercise 1.1") or a label ("– Topic 1.1", "(Teacher Only)", ": Set A"),
# never a value: "Answer: 69" is an answer, not a heading
_TAIL = (r"(?:\s*\d+(?:\.\d+)*)?(?:\s*[:\-–—]?\s*\(?\s*(?:for\s+)?(?:topic|chapter|unit|lesson|section|part|set|"
         r"teachers?|teacher's|students?|grade|class|level)\b[^=+?]{0,40}\)?)?")
PART_RE = {
    "objective": r"(?:learning\s+|lesson\s+|topic\s+)?(?:objectives?|outcomes?|goals?)|what (?:you|students|children) will learn",
    "explanation": r"(?:teaching|teacher'?s?|concept|topic)\s+(?:explanation|notes?)|explanation|notes? for (?:the )?teacher",
    "procedure": r"(?:step[\s-]*by[\s-]*step\s+)?(?:teaching\s+)?(?:procedure|steps)|step[\s-]*by[\s-]*step(?:\s+teaching)?"
                 r"|how to teach(?: it)?|teaching (?:method|sequence|strategy|plan)|lesson (?:flow|procedure)",
    "examples": r"(?:worked|solved|guided|model)\s+(?:examples?|problems?)|examples?",
    "practice": r"(?:independent\s+|guided\s+)?(?:practi[cs]e)(?:\s+(?:problems?|questions?|exercises?|set|sheet))?"
                r"|exercises?|problems? to solve|try these|homework",
    "answers": r"answers?(?:\s+key)?|answer\s+sheet|solutions?(?:\s+key)?|key to (?:practice|exercises)",
    "assessment": r"(?:topic|chapter|unit|lesson|end of (?:topic|chapter|unit))\s+(?:assessment|test|quiz|review|check)"
                  r"|assessment|exit ticket|check (?:your|for) understanding|self[\s-]check",
    "hints": r"(?:teaching\s+|teacher\s+)?(?:hints?|tips?)(?:\s+(?:and|&)\s+(?:tips?|hints?|scaffolds?))?(?:\s+for\s+(?:teachers?|students?))?"
             r"|scaffolds?|scaffolding|support (?:ideas|strategies)",
    "misconceptions": r"(?:common\s+)?(?:misconceptions?|mistakes?|errors?|misunderstandings?)(?:\s+(?:to watch for|and fixes))?"
                      r"|watch out(?: for)?|look out for",
    "standards": r"(?:curriculum\s+|learning\s+|content\s+)?standards?(?:\s+(?:codes?|alignment|addressed))?"
                 r"|standard codes?|curriculum alignment|common core(?: standards?)?|ccss",
}
_PART_RX = {k: re.compile(rf"^(?:{v}){_TAIL}$", re.I) for k, v in PART_RE.items()}
_MD = re.compile(r"^(#{1,4})\s+(.+)$")
_NUM = re.compile(r"^\s*(?:\d+(?:\.\d+)+\s+)")  # "1.1.3 Practice problems"
CHAPTER_SCOPE = re.compile(r"^(?:chapter|unit|end of chapter|end of unit)\b", re.I)
ITEM_RE = re.compile(r"^\s*(?:(?:q|question|problem|ex)\.?\s*)?(\d{1,3})\s*[.):]\s+(.+)$", re.I)
BULLET_RE = re.compile(r"^\s*(?:[-•*▪●]|[a-z][.)]|\([a-z0-9]\))\s+")
INLINE_ANSWER_RE = re.compile(r"^(?:answer|ans|a)\s*[:.)\-]\s*(.+)$", re.I)
EXPLAIN_SPLIT = re.compile(r"\s+(?:—|–|-{1,2}|because|since)\s+|\s*\(|\s*;\s+", re.I)
STANDARD_RE = re.compile(r"\b(?:CCSS\.MATH\.CONTENT\.)?(?:K|[1-9]|1[0-2]|HS[A-Z])[.\-][A-Z]{1,4}\.(?:[A-Z]\.)?\d{1,2}[a-z]?\b")
NEW_EXAMPLE_RE = re.compile(r"^\W*(?:worked\s+|solved\s+)?example\s*\d*\b|^\s*\d{1,2}\s*[.)]\s+", re.I)


def heading(line):
    """(part, scope) when the line is the heading of a part of a topic, else None. scope: "chapter" for a
    chapter's own part ("Chapter Assessment"), else "topic"."""
    md = _MD.match(line or "")
    text = (md.group(2) if md else line or "").strip().strip("*_ ").rstrip(":").strip()
    text = _NUM.sub("", text)
    if not text or len(text.split()) > 7 or len(text) > 70 or re.search(r"[=+×÷?]|\.\s*$", text):
        return None
    for key, rx in _PART_RX.items():
        if rx.match(text):
            return key, "chapter" if CHAPTER_SCOPE.match(text) else "topic"
    return None


def md_level(line):
    md = _MD.match(line or "")
    return len(md.group(1)) if md else None


# ------------------------------------------------------------------ problems and answers from a part's lines
def _split_inline(line):
    """'1. 246  2. 300  3. 512' in one line → three lines."""
    marks = list(re.finditer(r"(?:^|\s)(\d{1,3})[.)]\s", line))
    if len(marks) < 2 or marks[0].start() != 0:
        return [line]
    ends = [m.start() for m in marks[1:]] + [len(line)]
    return [line[m.start():e].strip() for m, e in zip(marks, ends)]


def items(lines):
    """Numbered problems (keeping their wording) from a practice or assessment part:
    {"items": [{"n", "text", "page", "answer"}], "instructions": [lines before the first numbered one]}.
    A line under a problem that is not numbered belongs to it; an "Answer: …" line is its answer."""
    out, intro, numbered = [], [], False
    for ln in lines:
        text, page = (ln.get("text") or "").strip(), ln.get("page")
        if not text:
            continue
        m = ITEM_RE.match(text)
        if m:
            numbered = True
            out.append({"n": int(m.group(1)), "text": m.group(2).strip(), "page": page, "answer": ""})
            continue
        a = INLINE_ANSWER_RE.match(text)
        if a and out:
            out[-1]["answer"] = a.group(1).strip()
            continue
        if BULLET_RE.match(text) and not (out and numbered):  # under a numbered problem: its parts (a) b) …)
            out.append({"n": None, "text": BULLET_RE.sub("", text).strip(), "page": page, "answer": ""})
            continue
        if not out and text.endswith(":"):
            intro.append(text)  # "Solve these problems:"
        elif out and numbered:
            out[-1]["text"] += "\n" + text  # the rest of a numbered problem
        else:
            out.append({"n": None, "text": text, "page": page, "answer": ""})
    for i, it in enumerate(out):
        it["n"] = it["n"] or i + 1
    return {"items": out, "instructions": intro}


def answer_key(lines):
    """{"practice": {n: text}, "assessment": {n: text}, "lines": [all lines]} from an answer-key part. Labels
    inside it ("Practice", "Assessment") say which problems the numbers after them answer."""
    key = {"practice": {}, "assessment": {}, "lines": []}
    target, order = "practice", {"practice": 0, "assessment": 0}
    for ln in lines:
        raw = (ln.get("text") or "").strip()
        if not raw:
            continue
        key["lines"].append(raw)
        h = heading(raw)
        if h and h[0] in ("practice", "assessment"):
            target = h[0]
            continue
        for text in _split_inline(raw):
            m = ITEM_RE.match(text)
            if m:
                n = int(m.group(1))
                key[target][n] = m.group(2).strip()
                order[target] = n
            elif order[target] and order[target] in key[target]:
                key[target][order[target]] += "\n" + text
            else:
                order[target] += 1
                key[target][order[target]] = BULLET_RE.sub("", text).strip()
    return key


def split_answer(text):
    """(expected answer, explanation) from an answer-key entry: "77 — 30 + 40 = 70 and 5 + 2 = 7"."""
    text = (text or "").strip()
    if not text:
        return "", ""
    first, _, rest = text.partition("\n")
    parts = EXPLAIN_SPLIT.split(first, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and len(parts[0].split()) <= 12:
        return parts[0].strip(), (parts[1].rstrip(")").strip() + ("\n" + rest if rest else "")).strip()
    return first.strip(), rest.strip()


def standards(lines):
    """Standard codes: CCSS-style codes anywhere, and each short line of a "Curriculum Standards" part."""
    out = []
    for ln in lines:
        for code in STANDARD_RE.findall(ln):
            if code not in out:
                out.append(code)
    return out


def worked_examples(lines):
    """Worked examples as whole examples (an example's steps and solution stay with it)."""
    out = []
    for ln in lines:
        text = (ln.get("text") or "").strip()
        if not text:
            continue
        if not out or NEW_EXAMPLE_RE.match(text):
            out.append({"text": text, "page": ln.get("page")})
        else:
            out[-1]["text"] += "\n" + text
    return out


def questions_from(parts):
    """The problems of a section's parts as question records for CurriculumNode.questions (used at reading)."""
    key = answer_key(parts.get("answers") or [])
    out = []
    for kind in ("practice", "assessment"):
        got = items(parts.get(kind) or [])
        for it in got["items"]:
            ans = it["answer"] or key[kind].get(it["n"], "")
            out.append({"question": it["text"], "answer": ans, "page": it["page"], "part": kind, "n": it["n"]})
    return out


# ------------------------------------------------------------------ old records: part headings stored as nodes
def _lines_of(chunks, title):
    out = []
    for c in chunks:
        text = c.text or ""
        if text.startswith(f"{title}: "):
            text = text[len(title) + 2:]
        out += [{"page": c.page, "text": t} for t in text.split("\n") if t.strip()]
    return out


def part_nodes(nodes):
    """{owner_id: [(part, node)]} and the ids of the part nodes, for one curriculum's nodes (not archived).
    A node is a part when its title is a part heading, it has no topics of its own and it sits under a topic
    (or after a topic in its chapter, or under a chapter for a chapter's own part)."""
    nodes = [n for n in nodes if not n.archived]
    by_id = {n.id: n for n in nodes}
    kids = {}
    for n in nodes:
        kids.setdefault(n.parent_id, []).append(n)
    owned, ids = {}, set()
    for n in nodes:
        h = heading(n.title) if n.level in ("topic", "subtopic") else None
        if not h:
            continue
        part, scope = h
        if any(not heading(c.title) for c in kids.get(n.id, [])):
            continue
        parent = by_id.get(n.parent_id)
        if parent is None or parent.level not in ("chapter", "topic", "subtopic"):
            continue
        owner = parent
        if scope == "chapter":
            while owner is not None and owner.level != "chapter":
                owner = by_id.get(owner.parent_id)
        elif parent.level == "chapter":
            before = [s for s in sorted(kids.get(parent.id, []), key=lambda x: x.position)
                      if s.position < n.position and s.level == "topic" and not heading(s.title)]
            owner = before[-1] if before else parent
        if owner is None:
            continue
        owned.setdefault(owner.id, []).append((part, n))
        ids.add(n.id)
    for v in owned.values():
        v.sort(key=lambda x: x[1].position)
    return owned, ids


def curriculum_parts(db, curriculum_id):
    from ..models import CurriculumNode
    return part_nodes(db.scalars(select(CurriculumNode).where(CurriculumNode.curriculum_id == curriculum_id)).all())


# ------------------------------------------------------------------ one topic, whole
def collect(db, node, owned=None):
    """The topic's parts as lines ({part: [{"page", "text"}]}), from the topic itself and from any old part
    nodes folded into it; plus "body": the topic's own text that is under no part heading."""
    from ..models import Chunk
    if owned is None:
        owned = curriculum_parts(db, node.curriculum_id)[0]
    parts = {k: list(v) for k, v in (getattr(node, "parts", None) or {}).items()}
    mine = owned.get(node.id, [])
    if mine:
        ids = [n.id for _, n in mine]
        chunks = db.scalars(select(Chunk).where(Chunk.node_id.in_(ids)).order_by(Chunk.id)).all()
        for part, pn in mine:
            parts.setdefault(part, []).extend(_lines_of([c for c in chunks if c.node_id == pn.id], pn.title))
    if "body" not in parts and not getattr(node, "parts", None):
        own = db.scalars(select(Chunk).where(Chunk.node_id == node.id).order_by(Chunk.id)).all()
        parts["body"] = _lines_of(own, node.title)
    return parts, mine


def problems(db, node, owned=None, parts=None):
    """The topic's problems in order (practice, then assessment), each traceable to the curriculum:
    {problem_id, curriculum_id, chapter_id, topic_id, kind, n, text, expected_answer, explanation, difficulty,
    source{filename, page}}. Without a practice or assessment part: the questions the document has in the
    topic (kind "book")."""
    from ..models import CurriculumNode
    from .structuring import difficulty
    if parts is None:
        parts, _ = collect(db, node, owned)
    chapter = node
    while chapter is not None and chapter.level != "chapter":
        chapter = db.get(CurriculumNode, chapter.parent_id) if chapter.parent_id else None
    src = (node.sources or [{}])[0] if node.sources else {}
    key = answer_key(parts.get("answers") or [])
    base = {"curriculum_id": node.curriculum_id, "chapter_id": chapter.id if chapter else None, "topic_id": node.id}
    out = []
    for kind, tag in (("practice", "p"), ("assessment", "a")):
        got = items(parts.get(kind) or [])
        for it in got["items"]:
            exp, why = split_answer(it["answer"] or key[kind].get(it["n"], ""))
            out.append(base | {"problem_id": f"{node.id}:{tag}{it['n']}", "kind": kind, "n": it["n"], "text": it["text"],
                               "expected_answer": exp, "explanation": why,
                               "difficulty": difficulty("exercise", it["text"]),
                               "source": {"filename": src.get("filename"), "page": it["page"]}})
    if not out:
        for i, q in enumerate(node.questions or []):
            if not isinstance(q, dict) or not q.get("question"):
                continue
            exp, why = split_answer(q.get("answer") or "")
            out.append(base | {"problem_id": f"{node.id}:q{i + 1}", "kind": "book", "n": i + 1, "text": q["question"],
                               "expected_answer": exp, "explanation": why,
                               "difficulty": difficulty("question", q["question"]),
                               "source": {"filename": q.get("filename"), "page": q.get("page")}})
    return out


def view(db, node, plan=None, owned=None):
    """Everything a teacher sees for one topic, in the curriculum's order (answers included: the API strips
    them for anyone who may not see them)."""
    parts, mine = collect(db, node, owned)
    texts = lambda key: [ln["text"] for ln in parts.get(key) or [] if ln.get("text")]  # noqa: E731
    content = (plan.content or {}) if plan else {}
    objectives = list(dict.fromkeys([o for o in (node.objectives or []) if o]
                                    + [o for _, pn in mine for o in (pn.objectives or []) if o])) or texts("objective")
    explanation, expl_from = texts("explanation"), "document"
    if not explanation:
        explanation = [t for t in texts("body") if not heading(t)][:40]
    if not explanation and content.get("explanation"):
        explanation, expl_from = [content["explanation"]], "plan"
    procedure, proc_from = texts("procedure"), "document"
    if not procedure and content.get("procedure"):
        procedure = [u.get("teach") for u in content["procedure"] if isinstance(u, dict) and u.get("teach")]
        proc_from = "plan"
    examples = worked_examples(parts.get("examples") or [])
    if not examples:
        examples = [{"text": e.get("text") if isinstance(e, dict) else str(e),
                     "page": e.get("page") if isinstance(e, dict) else None}
                    for e in list(node.examples or []) + [e for _, pn in mine for e in (pn.examples or [])]]
    probs = problems(db, node, parts=parts)
    key = answer_key(parts.get("answers") or [])
    all_text = [ln["text"] for v in parts.values() for ln in v if ln.get("text")] + list(node.objectives or [])
    codes = standards(all_text)
    for t in texts("standards"):
        if t not in codes and not STANDARD_RE.search(t) and len(t) <= 120:
            codes.append(t)
    plan_qs = [q for q in content.get("questions") or [] if isinstance(q, dict) and q.get("question")]
    return {
        "objectives": objectives,
        "explanation": {"lines": explanation, "from": expl_from if explanation else None},
        "procedure": {"lines": procedure, "from": proc_from if procedure else None},
        "examples": examples,
        "practice": {"instructions": items(parts.get("practice") or [])["instructions"],
                     "problems": [p for p in probs if p["kind"] in ("practice", "book")]},
        "answer_key": key["lines"],
        "assessment": {"problems": [p for p in probs if p["kind"] == "assessment"],
                       "mab_cat_asks": [{"question": q["question"], "expected_answer": q.get("expected_answer", "")}
                                        for q in plan_qs]},
        "standards": codes,
        "folded": [{"id": pn.id, "title": pn.title, "part": part} for part, pn in mine],
    }


def strip_answers(v):
    """The same view without anything that gives an answer away (for parents and children)."""
    v = dict(v)
    for sec in ("practice", "assessment"):
        s = dict(v[sec])
        s["problems"] = [{k: x for k, x in p.items() if k not in ("expected_answer", "explanation")} for p in s["problems"]]
        if "mab_cat_asks" in s:
            s["mab_cat_asks"] = [{"question": q["question"]} for q in s["mab_cat_asks"]]
        v[sec] = s
    v["answer_key"] = []
    return v


# ------------------------------------------------------------------ chunks for retrieval, one meaning each
STEP_RE = re.compile(r"^\s*(?:step\s*\d+|\d{1,2}\s*[.)]|[-•*▪●])\s*[:.\-–]?\s*", re.I)
CHUNK_TYPES = ("description", "objective", "explanation", "procedure", "step", "example", "hint", "misconception",
               "problem", "assessment", "answer_key", "standard", "instructions")


def _pack(lines, words=160):
    out, cur, n = [], [], 0
    for ln in lines:
        w = len(ln["text"].split())
        if cur and n + w > words:
            out.append(cur)
            cur, n = [], 0
        cur.append(ln)
        n += w
    if cur:
        out.append(cur)
    return out


def chunks(parts, title, topic_id):
    """The retrieval chunks of one topic, by its parts: its description, objectives, the whole procedure and
    each teaching step, every worked example, explanations, hints, misconceptions, each practice and
    assessment problem on its own (WITHOUT its answer: answers stay in SQL, linked by problem_id), the answer
    key (teachers only) and the standards. Each: {page, pages, text, content_type, problem_id}."""
    out = []

    def add(ctype, lines, text=None, problem_id=None):
        lines = [ln for ln in lines if (ln.get("text") or "").strip()]
        body = (text if text is not None else "\n".join(ln["text"].strip() for ln in lines)).strip()
        if not body:
            return
        pages = sorted({ln.get("page") or 1 for ln in lines}) or [1]
        out.append({"page": pages[0], "pages": pages, "text": f"{title}: {body}", "content_type": ctype,
                    "problem_id": problem_id})

    for group in _pack(parts.get("body") or []):
        add("description", group)
    add("objective", parts.get("objective") or [])
    for group in _pack(parts.get("explanation") or []):
        add("explanation", group)
    proc = parts.get("procedure") or []
    for group in _pack(proc):
        add("procedure", group)
    steps = []
    for ln in proc:  # each teaching step on its own: "Step 2: Add the tens." (and the lines under it)
        t = (ln.get("text") or "").strip()
        if STEP_RE.match(t) or not steps:
            steps.append([ln])
        else:
            steps[-1].append(ln)
    if len(steps) > 1:
        for st in steps:
            add("step", st)
    for ex in worked_examples(parts.get("examples") or []):
        add("example", [ex])
    for kind, ctype in (("hints", "hint"), ("misconceptions", "misconception")):
        lines = parts.get(kind) or []
        items_ = []
        for ln in lines:
            t = (ln.get("text") or "").strip()
            if BULLET_RE.match(t) or ITEM_RE.match(t) or not items_:
                items_.append([ln])
            else:
                items_[-1].append(ln)
        for it in items_:
            add(ctype, it)
    for kind, ctype, tag in (("practice", "problem", "p"), ("assessment", "assessment", "a")):
        got = items(parts.get(kind) or [])
        if got["instructions"]:
            add("instructions", [], "\n".join(got["instructions"]))
        label = "Practice problem" if kind == "practice" else "Assessment question"
        for it in got["items"]:  # the problem's own words only: never its "Answer:" line
            add(ctype, [it], f"{label} {it['n']}: {it['text']}", problem_id=f"{topic_id}:{tag}{it['n']}")
    add("answer_key", parts.get("answers") or [])
    codes = standards([ln.get("text") or "" for ln in parts.get("standards") or []])
    if codes or parts.get("standards"):
        add("standard", parts.get("standards") or [], "Standards: " + (", ".join(codes) if codes else
                                                                      " ".join(ln["text"] for ln in parts["standards"])))
    return out
