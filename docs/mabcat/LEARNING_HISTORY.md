# Learning history, audit logs and continuous improvement

Code: `mabixai/backend/history/` (log, misconceptions, learner, privacy, datasets), `api/history.py`,
the dashboard page **MabCat Robotic AI → Learning history & AI quality** (`/learning`). Tests: `mabixai/tests/test_history.py` (23).

## What is recorded

No new copies of existing tables: the history uses the tables teaching already wrote, with extra columns, plus
new tables for events, decisions and retrieval.

| Spec table | Where | What |
|---|---|---|
| student_profiles | `students` (+ `consent_training`, `pseudonym`) | the child; pseudonym for analytics and datasets |
| teaching_sessions | `teaching_sessions` (+ `curriculum_version`, `chapter_id`, `teaching_mode`, `language`, `completion_status`) | one lesson or worksheet |
| conversation_history | `turns` (+ `message_type` voice/text, `topic_id`, `teaching_state`) | every sentence of Mab Cat and the child, as text. No raw audio |
| student_responses | `attempts` (+ `problem_id`, `misconception`, `attempt_number`, `hint_count`) | every answer, right or wrong |
| teaching_events | `teaching_events` | CONCEPT_INTRODUCED, TEACHING_STEP_COMPLETED, QUESTION_ASKED, STUDENT_RESPONDED, ANSWER_CORRECT, ANSWER_INCORRECT, HINT_PROVIDED, RETEACH_TRIGGERED, MISCONCEPTION_DETECTED, TOPIC_COMPLETED, ASSESSMENT_STARTED, ASSESSMENT_COMPLETED, SESSION_PAUSED, SESSION_RESUMED, HISTORY_USED |
| rag_retrieval_logs | `rag_retrieval_logs` | query, filters, curriculum versions, SQL / BM25 / semantic / fused / reranked rankings (ids and scores only), selected chunks, latency, status ok/empty/error |
| teaching_decision_logs | `teaching_decision_logs` | action (start_lesson, help_hint, help_example, help_explain, next_question, revise_first, stop_lesson …), reason, previous and next state, the evidence (right/wrong, tries, hints, misconception) |
| student_topic_mastery | `progress` (+ `last_practiced_at`, `next_review_at`) | status NOT_STARTED … MASTERED; review in 1 / 2 / 5 / 14 days by status |
| misconceptions | `student_misconceptions` | kind, evidence, counter-evidence, confidence, status, last 5 examples |
| feedback_records | `feedback_records` | a teacher's or developer's note on a session, turn or search |
| prompt versions | `prompt_versions` | versioned prompt texts with their evaluation; one active per name |
| training_dataset_records | `training_dataset_records` | anonymised candidate examples |
| dataset / model versions | `dataset_versions`, `model_versions` | frozen datasets with splits and evaluations; models approved by an admin |

Writing a log never stops a lesson: errors are logged and swallowed (`history/log.py`).

## Misconceptions

`teaching/math_eval.misconception(question, answer, expected)` names the likely mistake of a wrong maths answer
from the numbers alone: place_value_reversed, add_no_regroup, sub_no_regroup, wrong_operation,
word_problem_operation, joined_numbers, off_by_one, before_after, off_by_ten, comparison_reversed.
One wrong answer is a suspicion, not a fact:

- confidence 0.3 after one example, 0.6 after two, 0.85 after three or more; **likely** from 0.5;
- each right answer in the topic takes 0.25 off; below 0.15 it is **resolved**;
- the second time the same mistake is seen, a hint becomes the topic's procedure explained again;
- the next time the child starts that topic, Mab Cat says the revise line once ("Let's remember: *after* means one more…"),
  logged as HISTORY_USED and a `revise_first` decision.

## Personalisation never overrides the curriculum

The next lesson is still the first unfinished one in the approved order (`student_engine.next_node`); the history
only adds a short revise line, more help sooner, and the review dates. Mastered topics are not repeated except as
spaced review. Resume after a disconnect continues at the same step (CONVERSATION_CONTROLLER.md).

## Who sees what

| Role | Sees |
|---|---|
| parent | own child: summary, sessions, conversation, answers, misconceptions; export; delete the history |
| teacher | children they teach (class or centre), read only; feedback; approve/reject dataset examples |
| developer | retrieval logs, decisions, quality, prompts, models, anonymised datasets. Never a child or a conversation (404) |
| admin | everything; retention purge; dataset versions; activate prompts; approve models |

Exports, deletions, purges, dataset reviews and versions, prompt activations and model approvals go to the audit log.

## Privacy and retention

- Datasets and analytics use `learner_<hmac>` pseudonyms (HMAC of the id with the server secret).
- `privacy.anonymise` removes the child's and parent's names, e-mail addresses and phone numbers; a record that still
  holds any fails the privacy review and cannot be approved.
- Retention: `MABCAT_HISTORY_RETENTION_DAYS` (default 365). `POST /history/purge` deletes older conversation, events,
  decisions, retrieval logs, answers and ended sessions; mastery stays.
- A parent can export everything (`/export`) and erase the history (`DELETE`), including the child's dataset records.

## Continuous improvement (offline, reviewed)

1. **Consent**: the parent ticks `training` in `PUT /students/{id}/consent`. Without it nothing is collected;
   withdrawing it takes the child's records out of every later dataset.
2. **Collect** (admin): from ended sessions, records by category: correct, incorrect, dont_know, repeat_mistake,
   bilingual (more to come: repeat_request, barge_in, retrieval). The input holds the question and the child's answer,
   never the answer key; the expected behaviour is a description ("one hint, without telling the answer"); the
   answer key goes only into the grading criteria.
3. **Review** (teacher/admin): approve or reject, optionally writing the model answer. A child's answer is never a target.
4. **Version** (admin): a frozen dataset of approved, consented, privacy-passed records; train / validation / test
   split by pseudonym (70/15/15), so one child is never in two splits.
5. **Evaluate**: results per model and prompt version on the validation or test split.
6. **Approve** (admin): a model only with a test-split evaluation; a prompt version only with an evaluation.

Nothing here trains a model automatically.

## Not done yet

- Categories repeat_request, barge_in and retrieval are defined but not yet collected.
- The evaluation runner itself (running a model over the test split and scoring it) is not built: scores are posted
  to `/datasets/versions/{v}/evaluations` by whoever runs the evaluation.
- The developer role exists in the API; the studio sign-in does not offer it yet (an admin sees those tabs).
