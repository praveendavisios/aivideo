"""Database schema.

Curriculum tree:  Curriculum → CurriculumNode (subject → grade → chapter → topic → subtopic)
                  + Document → Chunk (RAG, with page/source references and teaching metadata)
                  + CurriculumVersion (every ingest / re-index / replace / delete, with its retrieval check)
Teaching:         LessonPlan (per node), Question, TeachingSession, Turn
Learning:         Student, Progress (mastery per node), Attempt
Platform:         User (admin/teacher/parent), Device, ClassGroup, Assignment, AuditLog, ApiToken, UsageCost
"""
import secrets

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Integer, String, Text, DateTime, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, utcnow


def uid(prefix):
    return f"{prefix}_{secrets.token_hex(6)}"


class TimestampMixin:
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[object] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Center(TimestampMixin, Base):
    """A school / learning centre. Users, students, classes and curricula can belong to one."""
    __tablename__ = "centers"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("ctr"))
    name: Mapped[str] = mapped_column(String(200))
    location: Mapped[str] = mapped_column(String(200), default="")
    contact: Mapped[str] = mapped_column(String(200), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    settings: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # {"mastery": {...}}: teaching/mastery.py


class User(TimestampMixin, Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("usr"))
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[str] = mapped_column(String(20))  # admin | teacher | parent
    password_hash: Mapped[str] = mapped_column(String(300))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    center_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)


class ApiToken(Base):
    __tablename__ = "api_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[object] = mapped_column(DateTime)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow)


class Student(TimestampMixin, Base):
    __tablename__ = "students"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("stu"))
    parent_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    display_name: Mapped[str] = mapped_column(String(100))  # first name / nickname only (data minimisation)
    grade: Mapped[str] = mapped_column(String(20), default="")
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    preferred_language: Mapped[str] = mapped_column(String(10), default="en")
    subjects: Mapped[list] = mapped_column(JSON, default=list)
    persona: Mapped[str] = mapped_column(String(30), default="friendly")
    consent_learning: Mapped[bool] = mapped_column(Boolean, default=False)  # parent consent to AI tutoring
    consent_audio: Mapped[bool] = mapped_column(Boolean, default=False)     # parent consent to voice processing
    consent_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)
    consent_training: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # parent allows anonymised examples for AI evaluation/training
    consent_camera: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # parent allows the camera during lessons (no pictures kept)
    consent_affect: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # ... and reading attention/expression cues from it
    consent_sign: Mapped[bool | None] = mapped_column(Boolean, nullable=True)    # ... and reading sign language (ISL/ASL) from it
    pseudonym: Mapped[str | None] = mapped_column(String(40), nullable=True)  # used in analytics and datasets, never the name
    daily_limit_minutes: Mapped[int] = mapped_column(Integer, default=60)
    level: Mapped[str] = mapped_column(String(20), default="beginner")
    center_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    # Curiosity mode: questions outside the assigned curricula get a short general answer, announced as
    # such. Off unless a parent or teacher switches it on (PUT /students/{id}/curiosity, audited).
    curiosity_mode: Mapped[bool | None] = mapped_column(Boolean, default=False, nullable=True)
    # how Mab Cat teaches a child with a disability (teaching/accessibility.py): {"needs", "settings", "notes"}
    accessibility: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class ClassGroup(TimestampMixin, Base):
    __tablename__ = "classes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("cls"))
    teacher_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    join_code: Mapped[str] = mapped_column(String(12), unique=True, default=lambda: secrets.token_hex(4).upper())
    center_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)


class ClassMember(Base):
    __tablename__ = "class_members"
    __table_args__ = (UniqueConstraint("class_id", "student_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    class_id: Mapped[str] = mapped_column(ForeignKey("classes.id", ondelete="CASCADE"))
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"))


class Device(TimestampMixin, Base):
    __tablename__ = "devices"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # e.g. mabcat-001
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100), default="Mab Cat")
    token_hash: Mapped[str] = mapped_column(String(64))
    student_id: Mapped[str | None] = mapped_column(ForeignKey("students.id", ondelete="SET NULL"), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen: Mapped[object | None] = mapped_column(DateTime, nullable=True)
    firmware: Mapped[str] = mapped_column(String(40), default="")
    kind: Mapped[str | None] = mapped_column(String(10), nullable=True, default="robot")  # robot | camera
    paired_device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # a camera: the robot it sees for


class Curriculum(TimestampMixin, Base):
    __tablename__ = "curricula"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("cur"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    subject: Mapped[str] = mapped_column(String(100), default="")
    grade: Mapped[str] = mapped_column(String(20), default="")
    language: Mapped[str] = mapped_column(String(10), default="en")
    status: Mapped[str] = mapped_column(String(20), default="processing")  # processing|ready|failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    center_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    board: Mapped[str | None] = mapped_column(String(60), nullable=True)      # CBSE, Kerala SCERT, ICSE…
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)       # the latest finished version
    # curriculum/review.py: UPLOADED|EXTRACTING|STRUCTURED|NEEDS_REVIEW|APPROVED|PUBLISHED; none = made before
    # reviews existed, counted as PUBLISHED
    review_status: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reviewed_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)
    published_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)
    # "find it" / "draw it" picture games added to its lessons (teaching/scenes.py); off unless a teacher turns them on
    picture_games: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # what the document should hold, set by its teacher ({"chapters", "topics", "practice_per_topic"}): the
    # extraction report (api/topics.py) compares what was read with it, and a shortfall blocks publishing
    expected_counts: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    documents = relationship("Document", cascade="all, delete-orphan", back_populates="curriculum")


class Document(TimestampMixin, Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("doc"))
    curriculum_id: Mapped[str] = mapped_column(ForeignKey("curricula.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(10))
    path: Mapped[str] = mapped_column(String(500))
    pages: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    method: Mapped[str] = mapped_column(String(40), default="")  # text | ocr | mixed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)   # sha256 of the file
    stage: Mapped[str | None] = mapped_column(String(20), nullable=True)      # queued|extracting|ocr|structuring|chunking|embedding|validating|done
    progress: Mapped[int | None] = mapped_column(Integer, nullable=True)      # 0-100 while it is read
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)       # the curriculum version that read it last
    curriculum = relationship("Curriculum", back_populates="documents")


class CurriculumNode(TimestampMixin, Base):
    __tablename__ = "curriculum_nodes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("nod"))
    curriculum_id: Mapped[str] = mapped_column(ForeignKey("curricula.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("curriculum_nodes.id", ondelete="CASCADE"), nullable=True)
    level: Mapped[str] = mapped_column(String(20))  # subject|grade|chapter|topic|subtopic
    title: Mapped[str] = mapped_column(String(300))
    position: Mapped[int] = mapped_column(Integer, default=0)
    objectives: Mapped[list] = mapped_column(JSON, default=list)
    definitions: Mapped[list] = mapped_column(JSON, default=list)    # [{term, meaning, source}]
    examples: Mapped[list] = mapped_column(JSON, default=list)
    activities: Mapped[list] = mapped_column(JSON, default=list)
    questions: Mapped[list] = mapped_column(JSON, default=list)      # [{question, answer, source}]
    prerequisites: Mapped[list] = mapped_column(JSON, default=list)  # node ids or free text
    sources: Mapped[list] = mapped_column(JSON, default=list)        # [{document_id, filename, page}]
    # gone from the document after a re-index or delete, but kept because students have progress, plans or
    # assignments on it: not taught, not shown in the tree
    archived: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # curriculum/topic_parts.py: the document's lines under each part heading of this topic ("procedure",
    # "practice", "answers", "assessment", "standards"… and "body" for the rest); NULL in nodes read before
    parts: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class Chunk(Base):
    __tablename__ = "chunks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    curriculum_id: Mapped[str] = mapped_column(ForeignKey("curricula.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    node_id: Mapped[str | None] = mapped_column(ForeignKey("curriculum_nodes.id", ondelete="SET NULL"), nullable=True)
    page: Mapped[int] = mapped_column(Integer, default=1)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # metadata for filtered retrieval (filled at ingest; empty on chunks made before it existed until re-index)
    tenant_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)  # the center, else "owner:<user>"
    grade: Mapped[str | None] = mapped_column(String(20), nullable=True)
    board: Mapped[str | None] = mapped_column(String(60), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(100), nullable=True)
    chapter_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    chapter_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    topic_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    topic_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    learning_objective: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str | None] = mapped_column(String(10), nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(20), nullable=True)  # explanation|definition|example|exercise|question|activity|objective
    difficulty_level: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 1 easy … 3 hard
    pages: Mapped[list | None] = mapped_column(JSON, nullable=True)               # every page the chunk spans
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(100), nullable=True)  # what made `embedding` (MABCAT_EMBEDDINGS)
    problem_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)  # {topic}:p{n} for a problem chunk
    approval_status: Mapped[str | None] = mapped_column(String(20), nullable=True)  # the curriculum's review state


class CurriculumVersion(Base):
    """One run of reading a curriculum's files: the first upload, more files, a re-index, a replaced or a
    deleted file. Keeps what was read, the files as they were, and how well retrieval found each lesson."""
    __tablename__ = "curriculum_versions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    curriculum_id: Mapped[str] = mapped_column(ForeignKey("curricula.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(30))   # upload|add_documents|reindex|retry|replace|delete_document
    status: Mapped[str] = mapped_column(String(20), default="building")  # building|ready|failed
    created_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    documents: Mapped[list] = mapped_column(JSON, default=list)   # [{id, filename, path, checksum}] as they were
    stats: Mapped[dict] = mapped_column(JSON, default=dict)       # nodes added/kept/archived/deleted, chunks
    validation: Mapped[dict] = mapped_column(JSON, default=dict)  # retrieval check: lessons checked, found, hit rate
    log: Mapped[list | None] = mapped_column(JSON, nullable=True)  # the processing log: [{at, stage, n, status, message, counts}]
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)


class LessonPlan(TimestampMixin, Base):
    __tablename__ = "lesson_plans"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("pln"))
    node_id: Mapped[str] = mapped_column(ForeignKey("curriculum_nodes.id", ondelete="CASCADE"), index=True)
    persona: Mapped[str] = mapped_column(String(30), default="friendly")
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft | approved
    generator: Mapped[str] = mapped_column(String(40), default="")    # llm:<model> | offline
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    edited_by: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Material(TimestampMixin, Base):
    __tablename__ = "materials"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("mat"))
    node_id: Mapped[str] = mapped_column(ForeignKey("curriculum_nodes.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # illustration|diagram|flashcards|worksheet|quiz|video|audio
    status: Mapped[str] = mapped_column(String(20), default="pending")
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    studio_video_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # children see a material only once a teacher approved it (NULL: made before approvals = approved)
    approval: Mapped[str | None] = mapped_column(String(12), nullable=True)  # pending | approved | rejected
    approval_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    approved_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)


class Assignment(TimestampMixin, Base):
    __tablename__ = "assignments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True)
    curriculum_id: Mapped[str] = mapped_column(ForeignKey("curricula.id", ondelete="CASCADE"))
    node_id: Mapped[str | None] = mapped_column(ForeignKey("curriculum_nodes.id", ondelete="CASCADE"), nullable=True)
    assigned_by: Mapped[str] = mapped_column(String(32))
    expires_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)  # none: until taken away


class TeachingSession(TimestampMixin, Base):
    __tablename__ = "teaching_sessions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: uid("ses"))
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    curriculum_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    node_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | ended
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    started_at: Mapped[object] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)
    active_seconds: Mapped[int] = mapped_column(Integer, default=0)
    # learning history (history/): what was taught, in which version, how it ended
    curriculum_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chapter_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    teaching_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)  # lesson|worksheet|chat|fun
    language: Mapped[str | None] = mapped_column(String(20), nullable=True)
    completion_status: Mapped[str | None] = mapped_column(String(20), nullable=True)  # completed|stopped|interrupted


class Turn(Base):
    __tablename__ = "turns"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("teaching_sessions.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(10))  # student | teacher
    text: Mapped[str] = mapped_column(Text)
    language: Mapped[str] = mapped_column(String(20), default="")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)  # stt provider, sources, emotion…
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow)
    message_type: Mapped[str | None] = mapped_column(String(20), nullable=True)  # voice|text|touch|system
    topic_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    teaching_state: Mapped[str | None] = mapped_column(String(40), nullable=True)  # stages.py stage at the time


class Attempt(Base):
    __tablename__ = "attempts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("teaching_sessions.id", ondelete="CASCADE"), index=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True)
    node_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    expected: Mapped[str] = mapped_column(Text, default="")
    score: Mapped[float] = mapped_column(Float, default=0.0)
    correct: Mapped[bool] = mapped_column(Boolean, default=False)
    evaluator: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow)
    problem_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    misconception: Mapped[str | None] = mapped_column(String(40), nullable=True)
    attempt_number: Mapped[int | None] = mapped_column(Integer, nullable=True)  # this child's try at this question
    hint_count: Mapped[int | None] = mapped_column(Integer, nullable=True)       # hints before this answer


class Progress(TimestampMixin, Base):
    __tablename__ = "progress"
    __table_args__ = (UniqueConstraint("student_id", "node_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True)
    node_id: Mapped[str] = mapped_column(ForeignKey("curriculum_nodes.id", ondelete="CASCADE"))
    mastery: Mapped[float] = mapped_column(Float, default=0.0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    # teaching/mastery.py: the status and the evidence it comes from (NULL in rows from before: counted as 0)
    status: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    correct: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    partial: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    hints: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    reteaches: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    streak: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)  # right in a row, no help
    wrong_streak: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    help_run: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)  # help since the last right answer
    finished_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)  # went through the whole lesson once
    last_practiced_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)
    next_review_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(80))  # user id / device id / system
    action: Mapped[str] = mapped_column(String(80))
    target: Mapped[str] = mapped_column(String(120), default="")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow, index=True)


class UsageCost(Base):
    __tablename__ = "usage_costs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(40))
    kind: Mapped[str] = mapped_column(String(20))  # stt | llm | tts
    units: Mapped[float] = mapped_column(Float)    # seconds of audio / tokens
    usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow)


# --- institute operations (Admin Panel spec §5) ------------------------------------------------
class AttendanceRecord(TimestampMixin, Base):
    __tablename__ = "attendance"
    __table_args__ = (UniqueConstraint("class_id", "student_id", "day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    class_id: Mapped[str] = mapped_column(ForeignKey("classes.id", ondelete="CASCADE"), index=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True)
    day: Mapped[str] = mapped_column(String(10), index=True)  # YYYY-MM-DD
    status: Mapped[str] = mapped_column(String(10))  # present | absent | late | excused
    note: Mapped[str] = mapped_column(String(200), default="")
    marked_by: Mapped[str] = mapped_column(String(32))


class Exam(TimestampMixin, Base):
    __tablename__ = "exams"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("exm"))
    class_id: Mapped[str] = mapped_column(ForeignKey("classes.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20), default="homework")  # homework | exam | quiz
    description: Mapped[str] = mapped_column(Text, default="")
    due_date: Mapped[str] = mapped_column(String(10), default="")
    max_marks: Mapped[float] = mapped_column(Float, default=100.0)
    created_by: Mapped[str] = mapped_column(String(32))


class ExamResult(TimestampMixin, Base):
    __tablename__ = "exam_results"
    __table_args__ = (UniqueConstraint("exam_id", "student_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    exam_id: Mapped[str] = mapped_column(ForeignKey("exams.id", ondelete="CASCADE"), index=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True)
    submission: Mapped[str] = mapped_column(Text, default="")
    submitted_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)
    marks: Mapped[float | None] = mapped_column(Float, nullable=True)
    remarks: Mapped[str] = mapped_column(String(500), default="")
    graded_by: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Invoice(TimestampMixin, Base):
    __tablename__ = "invoices"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("inv"))
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    amount: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    due_date: Mapped[str] = mapped_column(String(10), default="")
    status: Mapped[str] = mapped_column(String(12), default="due")  # due | paid | cancelled
    paid_amount: Mapped[float] = mapped_column(Float, default=0.0)
    paid_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)
    method: Mapped[str] = mapped_column(String(30), default="")  # cash | upi | bank | card | online
    reference: Mapped[str] = mapped_column(String(100), default="")
    created_by: Mapped[str] = mapped_column(String(32))


class Enquiry(TimestampMixin, Base):
    __tablename__ = "enquiries"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("enq"))
    center_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(40), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    child_name: Mapped[str] = mapped_column(String(100), default="")
    interest: Mapped[str] = mapped_column(String(200), default="")  # class / course asked about
    source: Mapped[str] = mapped_column(String(40), default="walk-in")  # walk-in | phone | website | chatbot | referral
    status: Mapped[str] = mapped_column(String(20), default="new")  # new | contacted | demo | converted | lost
    assigned_to: Mapped[str | None] = mapped_column(String(32), nullable=True)
    followups: Mapped[list] = mapped_column(JSON, default=list)  # [{at, by, note, next_date}]
    student_id: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Circular(TimestampMixin, Base):
    __tablename__ = "circulars"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("cir"))
    center_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    class_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    audience: Mapped[str] = mapped_column(String(20), default="all")  # all | parents | teachers | class
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(32))


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sender_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    recipient_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    body: Mapped[str] = mapped_column(Text)
    read_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow, index=True)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(String(500), default="")
    link: Mapped[str] = mapped_column(String(200), default="")
    read_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow, index=True)


class Tutorial(TimestampMixin, Base):
    __tablename__ = "tutorials"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("tut"))
    title: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(40), default="Getting Started")
    description: Mapped[str] = mapped_column(Text, default="")
    url: Mapped[str] = mapped_column(String(500))  # YouTube / video URL or /media/... from the video library
    roles: Mapped[list] = mapped_column(JSON, default=list)  # empty = everyone
    page: Mapped[str] = mapped_column(String(80), default="")  # page tag for the "?" help button
    published: Mapped[bool] = mapped_column(Boolean, default=True)


class TutorialView(Base):
    __tablename__ = "tutorial_views"
    __table_args__ = (UniqueConstraint("tutorial_id", "user_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tutorial_id: Mapped[str] = mapped_column(ForeignKey("tutorials.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow)


# --- developer platform (spec §11) -----------------------------------------------------------
class ApiKey(TimestampMixin, Base):
    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("key"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    mode: Mapped[str] = mapped_column(String(4), default="test")  # test (read-only sandbox) | live
    prefix: Mapped[str] = mapped_column(String(20))  # shown masked, e.g. mbx_test_ab12
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    last_used_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)


class ApiRequestLog(Base):
    __tablename__ = "api_request_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key_id: Mapped[str] = mapped_column(String(32), index=True)
    method: Mapped[str] = mapped_column(String(8))
    path: Mapped[str] = mapped_column(String(300))
    status: Mapped[int] = mapped_column(Integer)
    ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow, index=True)


class Webhook(TimestampMixin, Base):
    __tablename__ = "webhooks"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uid("whk"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(String(500))
    events: Mapped[list] = mapped_column(JSON, default=list)
    secret: Mapped[str] = mapped_column(String(80))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    webhook_id: Mapped[str] = mapped_column(ForeignKey("webhooks.id", ondelete="CASCADE"), index=True)
    event: Mapped[str] = mapped_column(String(60))
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str] = mapped_column(String(300), default="")
    ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow, index=True)


# ------------------------------------------------------------------ learning history and audit (history/)
class TeachingEvent(Base):
    """What happened in a lesson: CONCEPT_INTRODUCED, QUESTION_ASKED, ANSWER_CORRECT, HINT_PROVIDED, …"""
    __tablename__ = "teaching_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    student_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    event_type: Mapped[str] = mapped_column(String(40), index=True)
    topic_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    problem_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow, index=True)


class RetrievalLog(Base):
    """One curriculum search: the query, filters, each ranking (BM25, vectors, SQL, fused, reranked), what was
    used, how long it took. Never shown to children."""
    __tablename__ = "rag_retrieval_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    purpose: Mapped[str] = mapped_column(String(30), default="")  # chat|reteach|teacher_search|eval|validation
    query_text: Mapped[str] = mapped_column(Text, default="")
    curriculum_ids: Mapped[list] = mapped_column(JSON, default=list)
    curriculum_versions: Mapped[dict] = mapped_column(JSON, default=dict)
    topic_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    filters: Mapped[dict] = mapped_column(JSON, default=dict)
    bm25_results: Mapped[list] = mapped_column(JSON, default=list)
    semantic_results: Mapped[list] = mapped_column(JSON, default=list)
    sql_results: Mapped[list] = mapped_column(JSON, default=list)
    fused_results: Mapped[list] = mapped_column(JSON, default=list)
    reranked_results: Mapped[list | None] = mapped_column(JSON, nullable=True)
    selected_ids: Mapped[list] = mapped_column(JSON, default=list)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="ok")  # ok|empty|error
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow, index=True)


class TeachingDecision(Base):
    """Why Mab Cat did what it did next: from which state, which action, the reason and the evidence."""
    __tablename__ = "teaching_decision_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    topic_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    previous_state: Mapped[str | None] = mapped_column(String(40), nullable=True)
    action: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(Text, default="")
    context: Mapped[dict] = mapped_column(JSON, default=dict)  # the child's performance that led to it
    retrieved_ids: Mapped[list] = mapped_column(JSON, default=list)
    next_state: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[object] = mapped_column(DateTime, default=utcnow, index=True)


class StudentMisconception(TimestampMixin, Base):
    """A suspected misconception of one child in one topic, with its evidence. One wrong answer is a suspicion,
    not a fact: confidence grows with repeated evidence and falls when the child gets such problems right."""
    __tablename__ = "student_misconceptions"
    __table_args__ = (UniqueConstraint("student_id", "topic_id", "kind"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True)
    topic_id: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(40))
    evidence: Mapped[int] = mapped_column(Integer, default=0)      # wrong answers showing it
    counter: Mapped[int] = mapped_column(Integer, default=0)       # right answers to the same kind of problem since
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(20), default="suspected")  # suspected|likely|resolved
    examples: Mapped[list] = mapped_column(JSON, default=list)     # [{problem_id, question, answer, at}] (last 5)
    last_seen_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)


class FeedbackRecord(TimestampMixin, Base):
    """A teacher's or admin's note about a session: a wrong explanation, poor retrieval, a curriculum mismatch."""
    __tablename__ = "feedback_records"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    student_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    turn_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    retrieval_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    feedback_type: Mapped[str] = mapped_column(String(30))  # wrong_explanation|poor_retrieval|curriculum_mismatch|good_example|other
    content: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    review_status: Mapped[str] = mapped_column(String(20), default="open")  # open|accepted|rejected|fixed


class PromptVersion(TimestampMixin, Base):
    """A version of a teaching prompt or strategy, with its evaluation results; one is active per name."""
    __tablename__ = "prompt_versions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(60), index=True)
    version: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    notes: Mapped[str] = mapped_column(Text, default="")
    evaluation: Mapped[dict] = mapped_column(JSON, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str | None] = mapped_column(String(32), nullable=True)


class DatasetRecord(TimestampMixin, Base):
    """A candidate example for evaluating or training a model, made from a real session but anonymised: the
    child is a pseudonym, names are removed. Enters a dataset only when its privacy review passed, an educator
    approved it, and the child's guardian allowed it (Student.consent_training)."""
    __tablename__ = "training_dataset_records"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_session_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    source_turn_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pseudonym: Mapped[str | None] = mapped_column(String(40), nullable=True)
    curriculum_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    curriculum_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    topic_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    category: Mapped[str] = mapped_column(String(30), default="")  # correct|incorrect|dont_know|repeat_mistake|repeat_request|bilingual|barge_in|retrieval
    input_context: Mapped[dict] = mapped_column(JSON, default=dict)
    expected_behavior: Mapped[str] = mapped_column(Text, default="")
    approved_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    criteria: Mapped[list] = mapped_column(JSON, default=list)
    quality_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    privacy_review_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|passed|failed
    annotation_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|approved|rejected
    reviewed_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    split: Mapped[str | None] = mapped_column(String(10), nullable=True)  # train|validation|test (by pseudonym)
    dataset_version: Mapped[int | None] = mapped_column(Integer, nullable=True)


class DatasetVersion(TimestampMixin, Base):
    """A frozen, versioned dataset: which records are in it, by split, and evaluations run on it."""
    __tablename__ = "dataset_versions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version: Mapped[int] = mapped_column(Integer, unique=True)
    purpose: Mapped[str] = mapped_column(String(20), default="evaluation")  # evaluation|training
    record_ids: Mapped[dict] = mapped_column(JSON, default=dict)  # {train: [...], validation: [...], test: [...]}
    created_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    evaluations: Mapped[list] = mapped_column(JSON, default=list)  # [{model, prompt_version, scores, at, by}]


class ModelVersion(TimestampMixin, Base):
    """A model that may answer children: only one approved by an admin, after comparison on a test split, is used."""
    __tablename__ = "model_versions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    provider: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(20), default="candidate")  # candidate|approved|retired
    evaluation: Mapped[dict] = mapped_column(JSON, default=dict)
    dataset_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
