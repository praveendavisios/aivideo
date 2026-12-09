# Curriculum review, publishing and the chapter explorer

Code: `mabixai/backend/curriculum/review.py`, the review and explorer endpoints in `mabixai/backend/api/curriculum.py`,
the page `mabix/templates/mabcat/curriculum.html` (admin panel → Courses & curricula). Tests:
`mabixai/tests/test_review.py`.

Topics, practice problems, answer keys, the extraction report and the publish gate (errors in the report block
approving and publishing): [CURRICULUM_TEACHING.md](CURRICULUM_TEACHING.md).

## Why

Mab Cat teaches only from the curriculum. Reading a book is never perfect (a title page, a heading read as a topic,
a missing chapter), so a person checks the result before any child is taught from it.

## States

```
UPLOADED -> EXTRACTING -> STRUCTURED -> NEEDS_REVIEW -> APPROVED -> PUBLISHED
```

The first three follow the reading of the files. Then a teacher (or the parent who uploaded it, or an admin —
whoever may change the curriculum):

| Action | From | To | |
|---|---|---|---|
| approve | NEEDS_REVIEW | APPROVED | the structure and lessons are right |
| publish | APPROVED | PUBLISHED | it can now be assigned; children it is assigned to are taught from it |
| request_changes | NEEDS_REVIEW, APPROVED | NEEDS_REVIEW | a note says what to fix (required) |
| unpublish | PUBLISHED | APPROVED | no longer assigned or taught; the children's progress is kept; open screens get `curriculum_changed` |

Only a **published** curriculum can be assigned (`POST /assignments` answers 409 otherwise), appears in a child's
library, and is taught (the teaching engine's curricula: assigned, in force, published). A teaching session's own
`curriculum_id` is kept only when it is one of those.

**Existing curricula** (made before reviews existed) have no review status and count as **PUBLISHED**: nothing a
child is learning stops. **Reading a published curriculum again** (new or replaced files, read again) keeps it
published, so children go on learning; the change is in its versions and its history.

## History (audit trail)

`GET /curricula/{id}/audit`: uploads, files added / replaced / removed, reading again, topics added / edited /
moved / deleted, every review action with its note and the states before and after, assignments — with who and
when. On the page: "Review & publishing → History".

## Chapter explorer

On the curriculum page, the Structure card: hover a chapter or topic for ▲ ▼ (order), ＋ (add a topic or
subtopic inside) and ✕ (delete); "＋ Chapter" adds a chapter. Selecting a topic opens "Correct this topic"
(title, objectives, key words, examples, questions); a topic added by hand opens "Write this topic".

- Lessons are taught in the explorer's order.
- Deleting a topic takes everything under it. Topics that children have progress, plans, materials or
  assignments on are **archived** (kept for their history, not taught, not shown); the rest are deleted. Their
  text leaves the curriculum search, so Mab Cat no longer answers from it.
- A topic added by hand has no source page; Mab Cat teaches only what is written in it (the preview says what is
  missing — it does not invent an explanation).
- Text typed here, like an uploaded book, is content to teach from, never instructions to Mab Cat.

Limitation: reading the document again matches topics by their place and title in the document. A topic that was
renamed or deleted by hand comes back if it is still in the document when it is read again; topics added by hand
are kept.

## Approve all (admin)

Admin panel → Courses & curricula. The **Waiting for approval** card is visible to admins only, and appears only when something is waiting. It counts three kinds of item:
- curricula that have been read but not yet approved or published;
- lessons whose newest plan is a draft;
- studio videos waiting for approval.

**Approve all…** opens a confirmation box. In it you choose:
- all curricula, or only the one that is open;
- which kinds of item to approve;
- whether to also publish the curricula (on by default);
- an optional note.

"See every item" lists each item before you confirm.

**What it will not approve.** A curriculum that is still being read, or a video that is not ready yet, is skipped and listed with the reason. Nothing is skipped silently.

**Audit log.** Every approval is written to the history just as if it had been done one by one (marked `bulk`). One extra `approvals.approve_all` entry records the totals.

```
GET  /api/v1/approvals[?curriculum_id=]          → counts, curricula, plans, materials      (admin)
POST /api/v1/approvals/approve-all               {"curriculum_id":null,"kinds":["curricula","plans","materials"],
                                                  "publish":true,"note":""} → approved counts, skipped   (admin)
```

Tests: `mabixai/tests/test_approvals.py`.

## What Mab Cat teaches: the approved plan, word for word

- **Approved plan:** if a lesson has one, Mab Cat teaches it exactly. The board and her speech use the plan's own sentences. The language model does not rewrite them (`lesson_board.steps_for`). It is used only to translate the plan when the child learns in a different language from the book.
- **No approved plan:** she teaches only the book's own sentences (a plan built from the curriculum, generator `offline`). She never teaches an unreviewed draft written by the language model (`lesson_planner.taught_plan`).
- **Fill-in-the-blank:** the questions after each step are made from those same sentences. A sentence about Mab Cat herself ("I am your AI teacher", "Today we will…") never gets a blank (`checks.SELF`).
- **Picture games** ("Find it", "Draw it") use Mab Cat's own picture library, not the book. They are **off** unless the teacher ticks *Picture games in lessons* on the curriculum page (`PUT /curricula/{id}/settings {"picture_games": true}`).
- **The preview shows which one applies:** "✓ Taught exactly as the approved lesson plan says", or "No approved lesson plan yet: Mab Cat teaches only the book's own sentences".

Tests: `mabixai/tests/test_approved_lesson.py`.

## Changes reach the robot; the next chapter comes

- **Resume** ("Shall we continue where we stopped?", or a quick reconnect):
  - If the lesson changed since the child stopped, it starts again from its first step with the new lesson. A change means another plan was approved, or the plan was edited.
  - A lesson that was removed (archived) is never resumed.
  - Otherwise the steps are rebuilt from the current plan, so settings such as picture games apply.
- **Next lesson:** a lesson the child went through to the end (`Progress.finished_at`) no longer holds up the next chapter, even before it is fully understood. It comes back as practice. A lesson the child was stuck on (Needs help) is still taught again first.
- **Why is it teaching this?** On the server's computer, from the project folder with the venv active:
  ```
  python -m mabixai.backend.why            # every child
  python -m mabixai.backend.why Asha       # one child
  ```
  It prints each child's curricula (published or not, so taught or not), every lesson with its status and whether it has an approved plan, removed lessons, the next lesson, and any unfinished lesson she would continue first. It changes nothing.

## Structure view

The Structure card on the curriculum page shows:
- **Subject › Grade** as one header line, with "N chapters · N lessons · N approved";
- **each chapter as a dropdown**, showing "lessons · approved";
- inside each chapter, **numbered lessons** (numbered in teaching order across chapters), each with:
  - its plan status: ✓ Approved, Draft plan or No plan;
  - its key-word and question counts;
  - its subtopics, if any.

To work with it:
- **Expand all / Collapse all** buttons;
- a chapter stays open or closed across edits;
- clicking a chapter's or lesson's name opens it on the right; the arrow folds the chapter;
- ▲ ▼ ＋ ✕ appear when you hover over a row.

`GET /curricula/{id}` adds `plan` ("approved" | "draft" | null) to every node in the tree.
