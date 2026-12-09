# Conversation controller — Mab Cat waits for the child

Code: `mabixai/backend/teaching/stages.py` (the stages and their moves), `mabixai/backend/teaching/checks.py`
(each step's one question, how an answer is judged, the help ladder), `TeacherEngine` in
`mabixai/backend/teaching/teacher.py` (the only code that moves a lesson on). Tests:
`mabixai/tests/test_controller.py` (the specification's interactive tests 1-10, plus the units and the maths board).

## The rule

Each lesson step explains **one** small idea and asks **one** question about it, then waits. The lesson moves
on only when:

- the child answers that question correctly (by voice, or by writing a sum on the maths board),
- the child taps **Next** (`teach_next` without `auto`) or says "next" (a graded question is asked once more
  first — "Before we go on, tell me: …" — then a second "next" goes on), or
- the child, after help, says back the word Mab Cat worked out with them.

It never moves on by a timer. The screen's automatic `teach_next` (`auto: true`) while a question waits is
answered with `teach_held` `reason: "waiting_for_student"`. The language model only writes words; it never
decides the stage.

## Stages

`state["stage"]` in the teaching session (database `teaching_sessions.state`; survives a reconnect and a
server restart). `GET /api/v1/sessions/{id}/state` shows it, with the step, the question waiting (never its
answer), the help level and the last 12 moves.

| Stage | Meaning |
|---|---|
| GREETING | session started, Mab Cat says hello |
| LESSON_SELECTION | an offer is waiting ("a lesson or a worksheet?") |
| LOADING_CURRICULUM | a lesson, worksheet or game is being prepared from the curriculum |
| EXPLAINING_CONCEPT | a step is on the screen and being said |
| ASKING_QUESTION | the step's question (or a quiz question, or an easier one after help) is asked |
| WAITING_FOR_STUDENT | nothing moves until the child talks or taps |
| PROCESSING_STUDENT_INPUT | the child said something: an answer, a question of their own, a command |
| EVALUATING_ANSWER | the answer is judged (correct / partial / wrong) |
| RE_EXPLAINING | "I don't know", a wrong or partial answer: the same idea again |
| GUIDED_PRACTICE | second help or later: a choice of two, then said together |
| CONFIRMING_UNDERSTANDING | reserved for Phase 5 (mastery) |
| ADVANCING_STEP | to the next step, or to the quiz after the last step |
| LESSON_COMPLETED | the lesson ended (stars), or was closed |
| INTERRUPTED / PAUSED | the child talked over Mab Cat / said "wait" |

Allowed moves are in `stages.TRANSITIONS`; LOADING_CURRICULUM, PAUSED, INTERRUPTED, LESSON_COMPLETED and
GREETING can be reached from anywhere. A move that is not allowed is logged (`mabcat.stages`, with both stages)
and counted in `state["stage_errors"]`; with `MABCAT_STRICT_STAGES=1` (set by the tests) it raises
`InvalidTransition`, so the whole test suite runs with every move checked. In particular WAITING_FOR_STUDENT
cannot go straight to EVALUATING_ANSWER, RE_EXPLAINING or GUIDED_PRACTICE: only through the child's input.

After every turn `TeacherEngine.settle_stage()` puts a lesson that asked something into WAITING_FOR_STUDENT.

## The step's question (`checks.make`)

| Step kind | Question | Judged |
|---|---|---|
| title, recap, activity, worksheet, fun | `ready`: "Are you ready? Say yes when you are!" | yes (or anything but "no / wait") goes on; "I don't know" shows the step again |
| explain, example (with a key word) | `cloze`: the step's sentence with its key word left out | the word (any form: stem match) |
| words ("X means Y") | `term`: "What does X mean?" | enough of the meaning's words; some = partial |
| a sum in the step | `sum`: the sum, or — when the step shows its answer ("3 + 4 = 7") — one just like it ("Now you try one! What is 3 plus 5?"); opens the maths board | the number, spoken or written |
| anything else | `recall`: "Tell me one thing you learned" | any real reply |
| find, draw | none: they wait for a tap or a drawing (as before) | |

The answer stays on the server (`checks.public` sends kind, question and the board line with `____`).
Questions are made in the lesson's language and made again when the child switches language (the step, its
question and the help so far stay).

## Help ladder (`checks.help_ladder`)

1. The idea again with a clue (the first letter, or the start of the meaning; for a sum, counting on).
2. A choice of two (the answer and another word from the same lesson, in an order that gives nothing away).
3. Mab Cat says it, and the child says it back; then the lesson goes on.

Every answer to a step's question is saved as an `Attempt` (`evaluator` `check`, or `check-board` for a sum
written on the board) but does **not** change mastery: the lesson's quiz does (Phase 5 adds the mastery
statuses and uses the help and re-teach counts kept in `state["check_help"]` / `state["reteach"]`).

## A question of their own

The child may ask anything at any time: it is answered from the lesson (as before), then Mab Cat goes back to
the same step's question ("Now, let's go back to our question: …"). The step does not change. An interruption
(barge-in) is cleared as soon as the child is answered.

## The screens

- `teach_show` with `check` has `auto_next: false` and `waiting_for_student: true`; the question is the last line.
- Console (`web-console/lesson.js`): the hint line reads "🎤 Your turn — answer Mab Cat"; `teach_held` with
  `waiting_for_student` reads "Mab Cat is waiting for your answer".
- Robot (`firmware/main/mc_app.c`): status "Your turn - answer Mab Cat"; its step timer only runs when
  `auto_next` is true, and `teach_held` stops it.
- The done screen never starts the next lesson by itself (also when teaching every lesson in order).

## A little friendly talk before learning

When a session starts (and the child is not coming back to an unfinished step), Mab Cat talks a little first
(`conversation/orchestrator.py`, offer `{"kind": "chat"}`, phrases in all six languages):

1. **The very first time** (no earlier session for this child) she introduces herself: "Hello Asha! I'm Mab Cat,
   your learning friend. I love pictures, stories and puzzles, and I'm so happy to meet you! What do you like to
   do for fun?" — then a kind word about their answer and "How are you today?"
2. **Every later time**: "Hi Asha! Good morning! How are you today?"
3. Their answer gets a kind word that fits: glad ("That's wonderful, Asha!"), gentle when they are tired, sad or
   unwell ("Oh, I'm sorry, Asha. Let's take it easy…"), or a thank-you. "How are you?" back gets an answer too.
4. Then the usual "Shall we start a lesson, or do a worksheet? Today's lesson is …" (or "continue where we
   stopped?").

The child can skip it at any moment ("let's start the lesson", "a worksheet", a subject, "let's play"). Each
reply is a `teacher_response` with `offer: "chat"` and `small_talk: true` until the lesson offer. The friendly
talk happens once per session. `MABCAT_SMALL_TALK=0` turns it off (straight to the lesson offer, as before).
Tests: `mabixai/tests/test_small_talk.py`.

## "I don't know" by meaning, and smaller pieces at once

- **Recognised by meaning, not exact words.** All of these mean "I don't know" (`teacher.means_dont_know`):
  - the usual ways in all six languages;
  - asking for help ("can you help me", "I need help", "I'm stuck", "too hard");
  - not understanding ("I didn't understand", "I don't have any idea", "മനസ്സിലായില്ല", "मदद करो");
  - a non-answer: "hmm", "no", "nothing" (unless that is the answer wanted);
  - with a language model: anything the model reads as "I don't know / help" when the answer was not right.

  The child never has to say a special word.
- **No hint first.** On a step's question, the first "I don't know" or "help" gets `smaller_steps` at once:
  1. The step's own sentences are cut into small pieces of a few words (`checks.pieces`). Only the lesson's words; nothing is made up.
  2. The pieces are written on the board numbered 1, 2, 3 (`teach_show` with `support:"smaller"`) and said one at a time.
  3. Then an easier question: a choice of two when there is one.

  After that comes the rest of the ladder: the choice, then Mab Cat says it. The first-letter clue is only for a wrong answer.
- In a quiz question, "I don't know" (by meaning) goes straight to a small worked example. "Give me a hint" still gives a hint.

Tests: `test_controller.py::test_help_me_or_no_idea_in_any_words_gets_smaller_pieces_at_once` and `test_with_a_model_a_reply_that_means_i_dont_know_is_not_a_wrong_answer`.
