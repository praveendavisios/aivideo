"""How Mab Cat teaches a child with a disability: a profile set by a parent, teacher or admin (Student.accessibility).

Stored as {"needs": [...], "settings": {...}, "notes": "..."}. Ticking a need switches on the settings that usually
help it; any setting can then be turned on or off by hand. `effective(student)` is what the lesson uses and what
is sent to the robot and the console (session_started.accessibility).

needs       hearing       deaf or hard of hearing
            vision        blind or low vision
            colour_blind  colour blind (red-green or other)
            speech        finds speaking hard
            sign_only     uses sign language only (does not speak)
            motor         finds tapping, drawing or holding hard (cerebral palsy, …)
            learning      needs more time and smaller steps (slow learner)
            dyslexia      dyslexia: reading and spelling are hard
            dyscalculia   dyscalculia: numbers and sums are hard
            adhd          ADHD: attention and sitting still are hard
            autism        autism
            intellectual  intellectual disability (Down syndrome, …)
            seizures      epilepsy / photosensitive: no flashing
            anxiety       anxious or very shy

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
            colour_safe       never colour alone: shapes, labels and places; no colour games  (colour_blind)
            gesture_answers   fingers, thumbs up / down and a raised hand are answers; she says so more often
                              (speech, sign_only, with the camera consent)
            no_flashing       nothing flashes on the screen (overrides visual_cues)          (seizures)

Teaching style: each need also changes HOW she explains (STYLE below). The lines go into every prompt the
model gets about this child (personas.system_prompt), and the offline lesson follows the settings above.
            mastery           this child's own numbers for teaching/mastery.py              (set by hand)
"""
NEEDS = ("hearing", "vision", "colour_blind", "speech", "sign_only", "motor", "learning", "dyslexia", "dyscalculia",
         "adhd", "autism", "intellectual", "seizures", "anxiety")
NEED_LABELS = {"hearing": "Deaf or hard of hearing", "vision": "Blind or low vision", "colour_blind": "Colour blind",
               "speech": "Finds speaking hard", "sign_only": "Uses sign language only",
               "motor": "Finds tapping or drawing hard (cerebral palsy, …)",
               "learning": "Needs more time and smaller steps", "dyslexia": "Dyslexia (reading, spelling)",
               "dyscalculia": "Dyscalculia (numbers, sums)", "adhd": "ADHD (attention)", "autism": "Autism",
               "intellectual": "Intellectual disability (Down syndrome, …)",
               "seizures": "Epilepsy / sensitive to flashing light", "anxiety": "Anxious or very shy"}
BASE = {"captions": False, "visual_cues": False, "tap_answers": False, "read_options": False, "skip_drawing": False,
        "text_size": "normal", "high_contrast": False, "dyslexia_font": False, "speech_rate": 1.0,
        "listen_longer": False, "small_steps": False, "describe_board": False, "key_points": False,
        "no_repeat_after": False, "colour_safe": False, "gesture_answers": False, "no_flashing": False,
        "sign_language": "none"}
FROM_NEED = {
    "hearing": {"captions": True, "visual_cues": True, "tap_answers": True, "speech_rate": 0.9},
    "vision": {"read_options": True, "skip_drawing": True, "text_size": "xl", "high_contrast": True,
               "describe_board": True},
    "speech": {"tap_answers": True, "listen_longer": True, "no_repeat_after": True},
    "motor": {"tap_answers": True, "skip_drawing": True, "text_size": "large"},
    "learning": {"small_steps": True, "listen_longer": True, "speech_rate": 0.85, "key_points": True},
    "colour_blind": {"colour_safe": True},
    "sign_only": {"captions": True, "visual_cues": True, "tap_answers": True, "no_repeat_after": True,
                  "gesture_answers": True, "listen_longer": True},
    "dyslexia": {"dyslexia_font": True, "describe_board": True, "text_size": "large", "key_points": True},
    "dyscalculia": {"small_steps": True, "key_points": True},
    "adhd": {"small_steps": True, "key_points": True},
    "autism": {"small_steps": True, "listen_longer": True, "key_points": True},
    "intellectual": {"small_steps": True, "listen_longer": True, "speech_rate": 0.85, "key_points": True,
                     "tap_answers": True, "text_size": "large"},
    "seizures": {"no_flashing": True},
    "anxiety": {"listen_longer": True, "no_repeat_after": True},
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
    "colour_blind": "This child is colour blind. Never use colour alone to tell things apart (no 'the red one' or "
                    "'colour the green part'). Name things by shape, size, position, number or label instead.",
    "sign_only": "This child uses sign language and does not speak. Never ask them to say, read aloud or repeat "
                 "anything. Ask questions they can answer by tapping, holding up fingers or thumbs up / down, and "
                 "say how ('Show me with your fingers'). Keep sentences short and show things.",
    "dyslexia": "This child has dyslexia. Keep written words few and short, read out anything written, never ask "
                "them to read a long sentence or spell aloud, and praise ideas, not spelling.",
    "dyscalculia": "This child finds numbers hard. Use small numbers and real things to count (fingers, apples, "
                   "coins), draw numbers as dots or a number line, one step at a time, and check each step.",
    "adhd": "This child finds it hard to keep attention. Keep every step very short and lively, give one "
            "instruction at a time, praise often, and let them answer by doing (fingers, tapping, drawing).",
    "autism": "This child is autistic. Be calm and predictable: say what will happen next, use plain literal "
              "words (no idioms or sarcasm), the same words each time, and no sudden surprises or jokes that "
              "depend on tone. Give time to answer.",
    "intellectual": "This child has an intellectual disability. Use very simple words and one tiny idea at a time, "
                    "lots of examples with real things, repeat often, and celebrate every small success.",
    "seizures": "This child has epilepsy or is sensitive to flashing light. Never suggest flashing, blinking or "
                "fast-moving things.",
    "anxiety": "This child is anxious or very shy. Be warm and gentle, never rush, never say 'wrong' sharply, make "
               "mistakes feel safe, and give a choice when you can.",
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
    if out["no_flashing"]:
        out["visual_cues"] = False  # the "your turn" flash is a flash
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
