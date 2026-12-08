# Lesson status and adaptive teaching (Master spec Phase 5)

Every lesson a child opens has one of six statuses (`teaching/mastery.py`), worked out on the server from the
child's answers and the help Mab Cat gave. The robot, the console and the dashboards all read the same value.

| Status | When |
|---|---|
| `NOT_STARTED` | never opened (no progress row) |
| `IN_PROGRESS` | opened (a lesson or worksheet started), no question of the lesson answered yet |
| `NEEDS_HELP` | wrong **2** times in a row, or **3** helps (hints, explaining again) since the last right answer, or a mastery under **0.4** after **2** answers |
| `PRACTICING` | answering, none of the others yet |
| `UNDERSTOOD` | mastery at least **0.75** after at least **2** answers — the lesson counts as done (`completed`) |
| `MASTERED` | mastery at least **0.9** and **3** right answers in a row, each **without help** — done |

*Mastery* is the moving average of the answer scores that was there before (newest answer weighted 0.4).
A partly right answer scores in between: **from 0.4** up to "correct" it is named *partial* — Mab Cat says
"You're close! You've got part of it." and helps with the rest; it is counted in `partial`, never as wrong.
A step's small check question (Phase 4) is evidence only: it never changes mastery, but a right one ends a run
of help. A right answer after a hint or another try is right, but it is not "without help".

## The numbers can be changed

The bold numbers above are rules. A centre sets its own with `PUT /api/v1/centers/{id}/mastery-rules`
`{"rules": {"mastered_in_a_row": 2}}` (admin, or a teacher of that centre; only known keys, each within limits,
else 422; `{}` goes back to the defaults). The server's defaults can be changed with the environment variable
`MABCAT_MASTERY_RULES` (JSON; a broken value is ignored). `GET /api/v1/mastery/rules[?center_id]` shows the
rules in force, the defaults and the centre's own.

Keys: `understood_score`, `understood_answers`, `mastered_score`, `mastered_in_a_row`,
`needs_help_wrong_in_a_row`, `needs_help_after_help`, `needs_help_below`, `needs_help_answers`, `partial_from`.

## What it changes for the child

- **A lesson begun stuck (`NEEDS_HELP`)**: Mab Cat says "This one was tricky last time, so we'll go slowly, one
  small piece at a time." with the first step (`support: "gentle"`), asks fewer questions (difficulty 1), and a
  wrong answer brings a worked example from the book before any bare hint.
- **A mastered lesson**: "You know this one really well! Let's see if you can do it all without any help." and a
  higher difficulty level.
- **Partly right**: named as partly right, then help with the rest.
- **The next lesson and revision**: a lesson that falls back to `NEEDS_HELP` is no longer done, so it comes back
  as the next lesson; it is in the revision list and in "needs practice".

## Where it shows

- `GET /students/{id}/progress`: each topic's `status`, `label`, `answers`, `correct`, `partial`, `hints`,
  `reteaches`; totals `by_status`, `needs_help`, `hints`, `reteaches`.
- `GET /students/{id}/library` and `GET /curricula/{id}/overview?student_id`: each lesson's `status`.
- WebSocket `answer_evaluation`: `verdict` (`correct` / `partial` / `wrong`) and `mastery_status`.
- Dashboards: the student's progress table (status badge, answers with partly right ones, hints · explained
  again), the curriculum overview badges, the console library icons (🌟 mastered, ✅ understood, 🟡 practising,
  🆘 needs help, 🔵 started, ⚪ not started).

## Storage

New nullable columns on `progress`: `status`, `correct`, `partial`, `hints`, `reteaches`, `streak`,
`wrong_streak`, `help_run`; on `centers`: `settings` (JSON). They are added automatically at start; rows from
before count their evidence as 0 and get a status the next time the child answers.

Tests: `mabixai/tests/test_mastery.py`.
