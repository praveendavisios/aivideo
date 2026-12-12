# Accessibility — teaching children with a disability

Each child can have an **accessibility profile**. A parent (for their own child), a teacher or an admin sets it on
the admin panel: **Students → ♿ Accessibility**. It takes effect from the next lesson. The code is in
`mabixai/backend/teaching/accessibility.py`.

## Needs and what they switch on

Ticking a need switches on the settings that usually help with it. Any setting can then be turned on or off by
hand, and only those hand changes are stored.

| Need | Settings | Teaching style (given to the model with every request) |
|---|---|---|
| Deaf or hard of hearing | captions, visual "your turn", tap answers, voice 0.9× | short plain sentences, teach with things to look at, never depend on sounds or rhymes |
| Blind or low vision | read the choices aloud, no draw/find steps, text XL, high contrast, **say the board aloud** | never "look"; say what a picture shows; things to touch, count or hear |
| Finds speaking hard | tap answers, listen longer, **no "say it after me"** | one-word, yes/no or tap answers; never repeat a sentence; praise the trying |
| Finds tapping or drawing hard | tap answers, no draw/find steps, text large | no drawing or quick pointing; answer by voice; plenty of time |
| Needs more time and smaller steps | smaller steps, listen longer, voice 0.85×, **repeat the key point** | one small idea at a time, worked example first, same words each time, praise every step |
| Colour blind | **colour-safe** (no colour games: the shape game instead) | never colour alone; name things by shape, size, place, number or label |
| Uses sign language only | captions, visual "your turn", tap answers, no "say it after me", listen longer, **answer with fingers and thumbs** (the fingers hint sooner and more often) | never ask to say or read aloud; answers by tapping, fingers, thumbs up / down |
| Dyslexia | dyslexia font, say the board aloud, text large, repeat the key point | few short written words, read out anything written, praise ideas not spelling |
| Dyscalculia | smaller steps, repeat the key point | small numbers, real things to count, dots and number lines, check each step |
| ADHD | smaller steps, repeat the key point | very short lively steps, one instruction at a time, praise often, answer by doing |
| Autism | smaller steps, listen longer, repeat the key point | calm and predictable, say what comes next, literal words, no surprises |
| Intellectual disability | smaller steps, listen longer, voice 0.85×, key point, tap answers, text large | very simple words, tiny ideas, real examples, repeat, celebrate every success |
| Epilepsy / sensitive to flashing | **nothing flashes** (turns off the flashing "your turn") | never suggest flashing or fast-moving things |
| Anxious or very shy | listen longer, no "say it after me" | warm, never rushed, mistakes feel safe, give choices |

The needs can be ticked when the child is added (Students → New student / Add child) or later with ♿ Accessibility,
where every setting can also be changed by hand. The table of students shows each child's needs under the name.
Not done yet: the pictures on the robot and console still use their colours (a colour-blind child is taught by
shape and label, but the drawings are not recoloured), and sign language itself is not recognised yet.

Other settings:

- **dyslexia-friendly font**: set by hand.
- **mastery**: the child's own thresholds for `teaching/mastery.py`.
- **notes for teachers**: free text shown only on the dashboard. The notes are never sent to the model.

## What changes in a lesson

**Text sent to the model.** `personas.system_prompt` adds a "How to teach this child" block, built from the ticked needs. It is used for chat, re-explaining, answer checking and curiosity questions.

**Answer buttons.**
- Every step question gets buttons in `teach_show.check.options`. A "ready" step gets *Yes, I'm ready / Not yet*; other steps get the choices plus *I don't know*.
- Quiz questions get `options`.
- A tap is sent as `student_message` with `input:"touch"`.

**Said aloud.**
- With *read the choices aloud*, she says "Is it A, B or C?".
- With *say the board aloud*, she adds "On the board: …" for any board line she hasn't already said.

**Help ladder.**
- *No "say it after me"*: at the last help level she says "Remember: <sentence>. Good trying!" and moves on. She does not wait for the child to repeat it.
- *Repeat the key point*: every right answer is followed by "Remember: <the step's sentence>".

**Pace.**
- *Smaller steps*: difficulty 1, and a worked example before any hint.
- *Speech rate*: scales the Kokoro and espeak speed.
- *Listen longer*: end-of-turn silence is 1.8× longer, in both the robot's voice pipeline and the speech segmenter.

**Screens.**
- `session_started.accessibility` carries the effective settings. `accessibility_changed` is sent when the profile is saved.
- The console applies captions, text size, contrast, the dyslexia font and the "your turn" flash.
- The robot firmware ignores these fields for now.

## API

```
GET /api/v1/students/{id}/accessibility       → needs, settings, notes, effective, choices (incl. styles)
PUT /api/v1/students/{id}/accessibility       {"needs":["hearing"],"settings":{"tap_answers":false},"notes":"…"}
```

**Who may change it:** the child's parent, a teacher or an admin. Anyone else gets 404 or 403. Bad input gets 422. Every change is audited as `student.accessibility`.

## Tests

`mabixai/tests/test_accessibility.py` covers:
- needs, overrides and validation;
- permissions and audit;
- a deaf child (tap options);
- a blind child (choices said aloud, no drawing, board said aloud);
- a child who finds speaking hard (never asked to repeat);
- a child who needs smaller steps (key point again);
- a child with no profile (lessons unchanged);
- the child's own mastery numbers and voice speed;
- the style text given to the model.

## Next

- Indian Sign Language clips for key words.
- Small-vocabulary sign input in the browser (MediaPipe hand landmarks, on the device).
- Captions and answer buttons on the robot screen.
