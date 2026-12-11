"""How Mab Cat teaches a child with a disability: a profile set by a parent, teacher or admin (Student.accessibility).

Stored as {"needs": [...], "settings": {...}, "notes": "..."}. Ticking a need switches on the settings that usually
help it; any setting can then be turned on or off by hand. `effective(student)` is what the lesson uses and what
is sent to the robot and the console (session_started.accessibility).

needs       hearing   deaf or hard of hearing
            vision    blind or low vision
            speech    finds speaking hard
            motor     finds tapping, drawing or holding hard
            learning  needs more time and smaller steps (dyslexia, ADHD, autism, slow learner …)

settings    captions          everything Mab Cat says is written on the screen, large       (hearing)
            visual_cues       a flashing "Your turn" when she waits for the child           (hearing)
            tap_answers       every question also has answer buttons; speaking is optional  (hearing, speech, motor)
            read_options      she reads the answer choices aloud ("Is it A, B or C?")       (vision)
            skip_drawing      no "draw it" or "find it" steps                               (vision, motor)
            text_size         normal | large | xl                                           (vision: xl, motor: large)
            high_contrast     dark text on a plain light screen, no faint colours           (vision)
            dyslexia_font     a clear, evenly spaced font                                   (set by hand)
            speech_rate       0.6 - 1.2, her speaking speed                                 (learning: 0.85, hearing: 0.9)
            listen_longer     she waits longer in silence before taking the child's turn as finished (speech, learning)
            small_steps       fewer questions, a worked example before any hint            (learning)
            describe_board    she reads aloud what is written on the board                  (vision)
            key_points        after each right answer she repeats the step's key sentence    (learning)
            no_repeat_after   no "say it after me": a tap or any answer is enough            (speech)

Teaching style: each need also changes HOW she explains (STYLE below). The lines go into every prompt the
model gets about this child (personas.system_prompt), and the offline lesson follows the settings above.
            mastery           this child's own numbers for teaching/mastery.py              (set by hand)
"""
NEEDS = ("hearing", "vision", "speech", "motor", "learning")
NEED_LABELS = {"hearing": "Deaf or hard of hearing", "vision": "Blind or low vision", "speech": "Finds speaking hard",
               "motor": "Finds tapping or drawing hard", "learning": "Needs more time and smaller steps"}
BASE = {"captions": False, "visual_cues": False, "tap_answers": False, "read_options": False, "skip_drawing": False,
        "text_size": "normal", "high_contrast": False, "dyslexia_font": False, "speech_rate": 1.0,
        "listen_longer": False, "small_steps": False, "describe_board": False, "key_points": False,
        "no_repeat_after": False, "sign_language": "none"}
FROM_NEED = {
    "hearing": {"captions": True, "visual_cues": True, "tap_answers": True, "speech_rate": 0.9},
    "vision": {"read_options": True, "skip_drawing": True, "text_size": "xl", "high_contrast": True,
               "describe_board": True},
    "speech": {"tap_answers": True, "listen_longer": True, "no_repeat_after": True},
    "motor": {"tap_answers": True, "skip_drawing": True, "text_size": "large"},
    "learning": {"small_steps": True, "listen_longer": True, "speech_rate": 0.85, "key_points": True},
}
# How Mab Cat teaches, per need: shown to the parent and teacher, and given to the model with every request.
STYLE = {
    "hearing": "This child is deaf or hard of hearing and reads your words on a screen. Use short, plain "
               "sentences, one idea in each. Teach with things to look at: pictures, numbers, objects, colours. "
               "Never depend on sounds, rhymes, tone of voice or 'listen to this'.",
    "vision": "This child is blind or has low vision. Never say 'look' or 'see the picture'. Say in words what a "
              "picture or the board shows. Use things the child can touch, hold, count aloud or hear at home. "
              "Say the answer choices aloud.",
    "speech": "This child finds speaking hard. Ask questions that can be answered with one word, yes or no, or a "
              "tap. Never ask them to repeat a sentence after you. Praise the trying, never the speed.",
    "motor": "This child finds tapping, drawing or holding things hard. Never ask them to draw, write or point "
             "quickly. Let them answer by voice and give plenty of time.",
    "learning": "This child needs more time and smaller steps. Teach one small idea at a time, show a worked "
                "example before asking, use the same words each time, repeat the key point, keep sentences short "
                "and praise every small step.",
}
SIZES = ("normal", "large", "xl")
SIGN_LANGUAGES = ("none", "isl", "asl")  # Indian / American Sign Language; read only with the parent's sign consent


def clean(body):
    """Checked input for PUT /students/{id}/accessibility; raises ValueError naming the first bad field."""
    from . import mastery
    body = body or {}
    needs = body.get("needs") or []
    if not isinstance(needs, list) or any(n not in NEEDS for n in needs):
        raise ValueError(f"needs must be a list of: {', '.join(NEEDS)}")
    settings = {}
    for k, v in (body.get("settings") or {}).items():
        if k == "mastery":
            settings[k] = mastery.clean(v or {})
        elif k not in BASE:
            raise ValueError(f"unknown setting: {k}")
        elif k == "text_size":
            if v not in SIZES:
                raise ValueError(f"text_size must be one of: {', '.join(SIZES)}")
            settings[k] = v
        elif k == "sign_language":
            if v not in SIGN_LANGUAGES:
                raise ValueError(f"sign_language must be one of: {', '.join(SIGN_LANGUAGES)}")
            settings[k] = v
        elif k == "speech_rate":
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise ValueError("speech_rate must be a number") from None
            if not 0.6 <= v <= 1.2:
                raise ValueError("speech_rate must be between 0.6 and 1.2")
            settings[k] = round(v, 2)
        else:
            if not isinstance(v, bool):
                raise ValueError(f"{k} must be true or false")
            settings[k] = v
    return {"needs": list(dict.fromkeys(needs)), "settings": settings, "notes": str(body.get("notes") or "")[:1000]}


def effective(student_or_profile):
    """The settings in force: the base, then what the ticked needs switch on, then the hand-set ones."""
    prof = getattr(student_or_profile, "accessibility", student_or_profile) or {}
    out = dict(BASE)
    for need in prof.get("needs") or []:
        for k, v in FROM_NEED.get(need, {}).items():
            if k == "speech_rate":
                out[k] = min(out[k], v)
            elif k == "text_size":
                out[k] = max(out[k], v, key=SIZES.index)
            else:
                out[k] = out[k] or v
    out.update({k: v for k, v in (prof.get("settings") or {}).items() if k != "mastery"})
    out["needs"] = list(prof.get("needs") or [])
    if (prof.get("settings") or {}).get("mastery"):
        out["mastery"] = prof["settings"]["mastery"]
    out["active"] = bool(out["needs"]) or any(out[k] != BASE[k] for k in BASE)
    return out


def style_prompt(student):
    """The teaching-style lines for the model (empty when the child has no needs ticked). The teacher's own
    notes are not included: they are free text from a person and stay on the dashboard."""
    needs = ((getattr(student, "accessibility", None) or {}).get("needs")) or []
    lines = [STYLE[n] for n in NEEDS if n in needs]
    return ("\nHow to teach this child:\n- " + "\n- ".join(lines)) if lines else ""


def out(student):
    prof = student.accessibility or {}
    return {"student_id": student.id, "needs": prof.get("needs") or [], "settings": prof.get("settings") or {},
            "notes": prof.get("notes") or "", "effective": effective(student),
            "choices": {"needs": [{"need": n, "label": NEED_LABELS[n]} for n in NEEDS], "settings": BASE,
                        "text_sizes": SIZES, "sign_languages": SIGN_LANGUAGES, "from_need": FROM_NEED, "styles": STYLE}}


def options_for(q, others, n=3):
    """Answer buttons for a question: its answer and up to n-1 others (other questions' answers in the lesson, or
    near numbers for a number). Always the same order for the same question, so a repeat looks the same."""
    import hashlib
    import re
    ans = str(q.get("expected_answer") or q.get("answer") or "").strip()
    if not ans:
        return None
    pool = []
    if re.fullmatch(r"-?\d+", ans):
        k = int(ans)
        pool = [str(x) for x in (k + 1, k - 1, k + 2, k + 10) if x >= 0]
    for o in others:
        o = str(o or "").strip()
        if o and o.lower() != ans.lower() and o not in pool:
            pool.append(o)
    picks = [ans] + pool[:n - 1]
    if len(picks) < 2:
        return None
    seed = int(hashlib.md5(ans.encode()).hexdigest(), 16)
    k = seed % len(picks)
    return picks[k:] + picks[:k]
