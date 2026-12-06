"""The conversation layer in front of the AI teacher: which language Mab Cat speaks, what the child meant
(greeting, start a lesson, a question, a hint, pause, change language, ...), and what was interrupted.

The teaching state itself (lesson, step, questions, progress) stays in TeacherEngine and the database;
nothing here, and no language model, overwrites it.
"""
