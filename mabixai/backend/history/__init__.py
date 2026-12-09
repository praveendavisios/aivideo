"""Learning history, audit logs and the controlled improvement pipeline.

  log.py             teaching events, teaching decisions, retrieval logs (what happened, why, from which sources)
  misconceptions.py  suspected misconceptions per child and topic, with evidence and confidence
  learner.py         a child's history: summary for teachers, context for the next session (personalisation)
  datasets.py        anonymised, educator-approved, versioned evaluation/training records (never automatic)
  privacy.py         pseudonyms, retention, export and deletion

The existing tables carry most of the history: teaching_sessions (sessions), turns (conversation),
attempts (answers), progress (mastery). This package adds what they lacked and reads them together.
"""
