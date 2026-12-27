import uuid
from datetime import datetime
from enum import Enum
from typing import List, Optional

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.sql import func


class Base(DeclarativeBase):
    pass


# Enums
class UserRole(str, Enum):
    STUDENT = "student"
    INSTRUCTOR = "instructor"
    ADMIN = "admin"


class QuizScope(str, Enum):
    LESSON = "lesson"
    CHAPTER_TEST = "chapter_test"
    COURSE = "course"


class QuestionType(str, Enum):
    MCQ = "mcq"
    TRUEFALSE = "truefalse"
    SHORT = "short"


class ResourceParentType(str, Enum):
    COURSE = "course"
    CHAPTER = "chapter"
    LESSON = "lesson"


class DocumentProcessingStage(str, Enum):
    QUEUED = "queued"
    UPLOADING = "uploading"
    PARSING = "parsing"
    NORMALIZING = "normalizing"
    CHUNKING = "chunking"
    INDEXING = "indexing"
    DONE = "done"
    ERROR = "error"


class DocumentStatus(str, Enum):
    UPLOADING = "uploading"
    PROCESSING = "processing"
    READY = "ready"
    ERROR = "error"


class GenerationRunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"


class TopicOccurrenceRole(str, Enum):
    """How deeply a lesson treats a topic — set heuristically from outline
    ordering on first population, correctable by hand afterwards."""

    INTRODUCED = "introduced"
    DEVELOPED = "developed"
    APPLIED = "applied"


class TopicRelationType(str, Enum):
    PREREQUISITE = "prerequisite"
    RELATED_TO = "related_to"


class TopicRelationSource(str, Enum):
    """Provenance of a relation edge — kept distinct so seeded edges are
    visibly different from curated ones and can be reviewed independently."""

    OUTLINE_SEED = "outline_seed"
    MANUAL = "manual"


# 1. Users
class User(Base):
    __tablename__ = "app_user"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    email: Mapped[Optional[str]] = mapped_column(String, unique=True)
    password_hash: Mapped[Optional[str]] = mapped_column(String)
    display_name: Mapped[Optional[str]] = mapped_column(String)
    role: Mapped[UserRole] = mapped_column(
        String, default=UserRole.STUDENT
    )  # Storing as String to match SQL CHECK constraint
    created_at: Mapped[datetime] = mapped_column(
        String, default=func.now()
    )  # SQL uses TEXT for ISO datetime

    # Relationships
    quiz_attempts: Mapped[List["QuizAttempt"]
                          ] = relationship(back_populates="user")
    certificates: Mapped[List["Certificate"]
                         ] = relationship(back_populates="user")
    lesson_progress: Mapped[List["UserLessonProgress"]] = relationship(
        back_populates="user"
    )
    chapter_progress: Mapped[List["UserChapterProgress"]] = relationship(
        back_populates="user"
    )
    course_progress: Mapped[List["UserCourseProgress"]] = relationship(
        back_populates="user"
    )
    created_resources: Mapped[List["Resource"]
                              ] = relationship(back_populates="creator")


# 2. Learning Structure
class Section(Base):
    __tablename__ = "section"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    title: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(Text)

    courses: Mapped[List["Course"]] = relationship(back_populates="section")


class Course(Base):
    __tablename__ = "course"
    __table_args__ = (
        Index("ix_course_active_id", "is_active", "id"),
        Index("ix_course_join_code", "join_code", unique=True),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    section_id: Mapped[str] = mapped_column(ForeignKey("section.id"))
    title: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    outline_stale: Mapped[bool] = mapped_column(Boolean, default=False)
    outline_stale_reason: Mapped[Optional[str]] = mapped_column(Text)
    outline_stale_at: Mapped[Optional[str]] = mapped_column(String)
    # NULL for courses created before ownership existed: only reviewers manage those.
    owner_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("app_user.id", name="fk_course_owner_id", ondelete="SET NULL")
    )
    # Who can enrol: "private" nobody, "link" who has the link, "open" every signed-in user.
    access: Mapped[str] = mapped_column(String, default="private", server_default="private")
    join_code: Mapped[Optional[str]] = mapped_column(String)

    section: Mapped["Section"] = relationship(back_populates="courses")
    chapters: Mapped[List["Chapter"]] = relationship(back_populates="course")
    documents: Mapped[List["CourseDocument"]] = relationship(back_populates="course")
    progress: Mapped[List["UserCourseProgress"]
                     ] = relationship(back_populates="course")
    certificates: Mapped[List["Certificate"]
                         ] = relationship(back_populates="course")


class Enrolment(Base):
    """A student who can read a course."""

    __tablename__ = "course_enrolment"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True)
    course_id: Mapped[str] = mapped_column(
        ForeignKey("course.id", ondelete="CASCADE"), primary_key=True)
    enrolled_at: Mapped[str] = mapped_column(String, default=func.now())


class Chapter(Base):
    __tablename__ = "chapter"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    course_id: Mapped[str] = mapped_column(ForeignKey("course.id"))
    title: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(Text)
    order_index: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[Optional[str]] = mapped_column(String, default="published")
    is_human_modified: Mapped[bool] = mapped_column(Boolean, default=False)
    human_modified_at: Mapped[Optional[str]] = mapped_column(String)
    is_stale: Mapped[bool] = mapped_column(Boolean, default=False)
    stale_reason: Mapped[Optional[str]] = mapped_column(Text)
    stale_at: Mapped[Optional[str]] = mapped_column(String)

    course: Mapped["Course"] = relationship(back_populates="chapters")
    lessons: Mapped[List["Lesson"]] = relationship(back_populates="chapter")
    chapter_tests: Mapped[List["ChapterTest"]
                          ] = relationship(back_populates="chapter")
    progress: Mapped[List["UserChapterProgress"]] = relationship(
        back_populates="chapter"
    )


class Lesson(Base):
    __tablename__ = "lesson"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    chapter_id: Mapped[str] = mapped_column(ForeignKey("chapter.id"))
    title: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    order_index: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[Optional[str]] = mapped_column(String, default="published")
    source_refs_json: Mapped[Optional[str]] = mapped_column(Text)
    content_hash: Mapped[Optional[str]] = mapped_column(String)
    is_human_modified: Mapped[bool] = mapped_column(Boolean, default=False)
    human_modified_at: Mapped[Optional[str]] = mapped_column(String)
    is_stale: Mapped[bool] = mapped_column(Boolean, default=False)
    stale_reason: Mapped[Optional[str]] = mapped_column(Text)
    stale_at: Mapped[Optional[str]] = mapped_column(String)
    source_snapshot_json: Mapped[Optional[str]] = mapped_column(Text)

    chapter: Mapped["Chapter"] = relationship(back_populates="lessons")
    quizzes: Mapped[List["Quiz"]] = relationship(back_populates="lesson")
    progress: Mapped[List["UserLessonProgress"]
                     ] = relationship(back_populates="lesson")


# 3. Assessments
class Quiz(Base):
    __tablename__ = "quiz"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    scope: Mapped[QuizScope] = mapped_column(String)
    title: Mapped[Optional[str]] = mapped_column(String)
    passing_score: Mapped[int] = mapped_column(Integer, default=70)
    lesson_id: Mapped[Optional[str]] = mapped_column(ForeignKey("lesson.id"))
    course_id: Mapped[Optional[str]] = mapped_column(ForeignKey("course.id"))
    created_at: Mapped[Optional[str]] = mapped_column(String, default=func.now())

    lesson: Mapped[Optional["Lesson"]] = relationship(back_populates="quizzes")
    questions: Mapped[List["Question"]] = relationship(back_populates="quiz")
    attempts: Mapped[List["QuizAttempt"]] = relationship(back_populates="quiz")

    # Many-to-many relationship with ChapterTest through ChapterTestQuiz
    chapter_tests: Mapped[List["ChapterTest"]] = relationship(
        secondary="chapter_test_quiz", back_populates="quizzes"
    )


class ChapterTest(Base):
    __tablename__ = "chapter_test"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    chapter_id: Mapped[str] = mapped_column(ForeignKey("chapter.id"))
    title: Mapped[str] = mapped_column(String)

    chapter: Mapped["Chapter"] = relationship(back_populates="chapter_tests")
    quizzes: Mapped[List["Quiz"]] = relationship(
        secondary="chapter_test_quiz", back_populates="chapter_tests"
    )


class ChapterTestQuiz(Base):
    __tablename__ = "chapter_test_quiz"

    chapter_test_id: Mapped[str] = mapped_column(
        ForeignKey("chapter_test.id"), primary_key=True
    )
    quiz_id: Mapped[str] = mapped_column(
        ForeignKey("quiz.id"), primary_key=True)
    order_index: Mapped[int] = mapped_column(Integer, default=0)


class Question(Base):
    __tablename__ = "question"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    quiz_id: Mapped[str] = mapped_column(ForeignKey("quiz.id"))
    qtype: Mapped[QuestionType] = mapped_column(String)
    prompt: Mapped[str] = mapped_column(Text)
    order_index: Mapped[int] = mapped_column(Integer, default=0)
    source_ref: Mapped[Optional[str]] = mapped_column(String)
    concept_tag: Mapped[Optional[str]] = mapped_column(String)
    difficulty: Mapped[Optional[str]] = mapped_column(String)

    quiz: Mapped["Quiz"] = relationship(back_populates="questions")
    options: Mapped[List["OptionChoice"]] = relationship(
        back_populates="question")
    answers: Mapped[List["AttemptAnswer"]] = relationship(
        back_populates="question")


class OptionChoice(Base):
    __tablename__ = "option_choice"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    question_id: Mapped[str] = mapped_column(ForeignKey("question.id"))
    label: Mapped[str] = mapped_column(String)
    is_correct: Mapped[bool] = mapped_column(Boolean, default=False)

    question: Mapped["Question"] = relationship(back_populates="options")
    selected_in_answers: Mapped[List["AttemptAnswer"]] = relationship(
        back_populates="selected_option"
    )


class QuizAttempt(Base):
    __tablename__ = "quiz_attempt"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    quiz_id: Mapped[str] = mapped_column(ForeignKey("quiz.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"))
    started_at: Mapped[str] = mapped_column(String, default=func.now())
    finished_at: Mapped[Optional[str]] = mapped_column(String)
    score_pct: Mapped[Optional[int]] = mapped_column(Integer)
    passed: Mapped[Optional[bool]] = mapped_column(Boolean)

    quiz: Mapped["Quiz"] = relationship(back_populates="attempts")
    user: Mapped["User"] = relationship(back_populates="quiz_attempts")
    answers: Mapped[List["AttemptAnswer"]] = relationship(
        back_populates="attempt")


class AttemptAnswer(Base):
    __tablename__ = "attempt_answer"

    attempt_id: Mapped[str] = mapped_column(
        ForeignKey("quiz_attempt.id"), primary_key=True)
    question_id: Mapped[str] = mapped_column(
        ForeignKey("question.id"), primary_key=True)
    selected_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("option_choice.id"))
    free_text: Mapped[Optional[str]] = mapped_column(Text)
    is_correct: Mapped[Optional[bool]] = mapped_column(Boolean)

    attempt: Mapped["QuizAttempt"] = relationship(back_populates="answers")
    question: Mapped["Question"] = relationship(back_populates="answers")
    selected_option: Mapped[Optional["OptionChoice"]] = relationship(
        back_populates="selected_in_answers"
    )


# 4. User Progress
class UserLessonProgress(Base):
    __tablename__ = "user_lesson_progress"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id"), primary_key=True)
    lesson_id: Mapped[str] = mapped_column(
        ForeignKey("lesson.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String, default="not_started")
    last_activity: Mapped[str] = mapped_column(String, default=func.now())
    last_score: Mapped[Optional[int]] = mapped_column(Integer)

    user: Mapped["User"] = relationship(back_populates="lesson_progress")
    lesson: Mapped["Lesson"] = relationship(back_populates="progress")


class UserChapterProgress(Base):
    __tablename__ = "user_chapter_progress"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id"), primary_key=True)
    chapter_id: Mapped[str] = mapped_column(
        ForeignKey("chapter.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String, default="not_started")
    last_activity: Mapped[str] = mapped_column(String, default=func.now())

    user: Mapped["User"] = relationship(back_populates="chapter_progress")
    chapter: Mapped["Chapter"] = relationship(back_populates="progress")


class UserCourseProgress(Base):
    __tablename__ = "user_course_progress"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id"), primary_key=True)
    course_id: Mapped[str] = mapped_column(
        ForeignKey("course.id"), primary_key=True)
    percent: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String, default="not_started")
    updated_at: Mapped[str] = mapped_column(String, default=func.now())

    user: Mapped["User"] = relationship(back_populates="course_progress")
    course: Mapped["Course"] = relationship(back_populates="progress")


# 5. Course Documents (uploaded materials for processing pipeline)
class CourseDocument(Base):
    __tablename__ = "course_document"
    __table_args__ = (
        Index("ix_course_document_course_created_id", "course_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    course_id: Mapped[str] = mapped_column(ForeignKey("course.id"))
    filename: Mapped[str] = mapped_column(String)
    mime_type: Mapped[Optional[str]] = mapped_column(String)
    size: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String, default=DocumentStatus.UPLOADING)
    processing_stage: Mapped[str] = mapped_column(
        String, default=DocumentProcessingStage.QUEUED
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text)

    document_type: Mapped[str] = mapped_column(String, default="lecture")

    parser_used: Mapped[Optional[str]] = mapped_column(String)
    page_count: Mapped[Optional[int]] = mapped_column(Integer)
    chunk_count: Mapped[Optional[int]] = mapped_column(Integer)
    indexing_status: Mapped[Optional[str]] = mapped_column(String)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text)
    extracted_text_preview: Mapped[Optional[str]] = mapped_column(Text)
    sections_json: Mapped[Optional[str]] = mapped_column(Text)
    # Nested heading tree with page spans and parent-chunk anchors
    # (course builder outline source). See pipeline.build_section_tree().
    section_tree_json: Mapped[Optional[str]] = mapped_column(Text)
    sample_chunks_json: Mapped[Optional[str]] = mapped_column(Text)

    created_at: Mapped[str] = mapped_column(String, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        String, default=func.now(), onupdate=func.now()
    )

    course: Mapped["Course"] = relationship(back_populates="documents")


# 6. Course Builder — generation provenance
class GenerationRun(Base):
    """Provenance record for each outline or content generation job."""

    __tablename__ = "generation_run"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    course_id: Mapped[str] = mapped_column(ForeignKey("course.id"))
    doc_ids_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String, default=GenerationRunStatus.QUEUED)
    stage: Mapped[Optional[str]] = mapped_column(String)
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    prompt_version: Mapped[Optional[str]] = mapped_column(String)
    started_at: Mapped[Optional[str]] = mapped_column(String)
    finished_at: Mapped[Optional[str]] = mapped_column(String)
    options_json: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String, default=func.now())

    course: Mapped["Course"] = relationship()


# 8. Supplemental Materials
class Resource(Base):
    __tablename__ = "resource"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    parent_type: Mapped[ResourceParentType] = mapped_column(String)
    parent_id: Mapped[str] = mapped_column(String)  # No FK as it's polymorphic
    title: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(Text)
    url: Mapped[Optional[str]] = mapped_column(String)
    resource_type: Mapped[str] = mapped_column(String, default="other")
    mime_type: Mapped[Optional[str]] = mapped_column(String)
    order_index: Mapped[int] = mapped_column(Integer, default=0)
    is_public: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[Optional[str]] = mapped_column(
        ForeignKey("app_user.id"))
    created_at: Mapped[str] = mapped_column(String, default=func.now())

    creator: Mapped[Optional["User"]] = relationship(
        back_populates="created_resources")


# 9. Badges
class Badge(Base):
    """Badge definition — one row per badge type."""

    __tablename__ = "badge"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    slug: Mapped[str] = mapped_column(String, unique=True)
    name: Mapped[str] = mapped_column(String)
    description: Mapped[str] = mapped_column(Text)
    icon: Mapped[str] = mapped_column(String, default="🏅")

    awards: Mapped[List["UserBadge"]] = relationship(back_populates="badge")


class UserBadge(Base):
    """Badge awarded to a user at a specific moment."""

    __tablename__ = "user_badge"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"))
    badge_id: Mapped[str] = mapped_column(ForeignKey("badge.id"))
    earned_at: Mapped[str] = mapped_column(String, default=func.now())
    # ID of the lesson or course that triggered the award
    context_id: Mapped[Optional[str]] = mapped_column(String)

    user: Mapped["User"] = relationship()
    badge: Mapped["Badge"] = relationship(back_populates="awards")


# 10. RAG parent chunks (parent-child chunking — Sprint 2)
class ChunkParent(Base):
    """Parent chunk: 1200-word context block used by the LLM after child retrieval."""

    __tablename__ = "chunk_parent"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    doc_id: Mapped[str] = mapped_column(String)
    course_id: Mapped[str] = mapped_column(String)
    text: Mapped[str] = mapped_column(Text)
    citation_label: Mapped[str] = mapped_column(String, default="")
    citation_page: Mapped[int] = mapped_column(Integer, default=0)
    citation_section: Mapped[str] = mapped_column(String, default="")


# 11. Answer Feedback (Q8 — student thumbs up/down on RAG answers)
class AnswerFeedback(Base):
    """Student rating of a RAG-generated answer (thumbs up/down + optional comment)."""

    __tablename__ = "answer_feedback"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    session_id: Mapped[str] = mapped_column(String, index=True)
    course_id: Mapped[str] = mapped_column(String, index=True)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    rating: Mapped[int] = mapped_column(Integer)  # 1 = helpful, -1 = not helpful
    comment: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String, default=func.now())


# 12. Certificates
class Certificate(Base):
    __tablename__ = "certificate"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"))
    course_id: Mapped[str] = mapped_column(ForeignKey("course.id"))
    issued_at: Mapped[str] = mapped_column(String, default=func.now())
    code: Mapped[str] = mapped_column(String, unique=True)
    verification_hash: Mapped[str] = mapped_column(String, unique=True)
    grade_pct: Mapped[Optional[int]] = mapped_column(Integer)
    hours: Mapped[Optional[int]] = mapped_column(Integer)
    issuer_name: Mapped[Optional[str]] = mapped_column(String)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    revoked_at: Mapped[Optional[str]] = mapped_column(String)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text)

    user: Mapped["User"] = relationship(back_populates="certificates")
    course: Mapped["Course"] = relationship(back_populates="certificates")


# 13. Cross-course topic taxonomy (#139 — foundational data layer only).
#
# Deliberately NOT course-scoped at the Topic level: the point of this layer
# is that the same concept taught in two different courses is one row here.
# Occurrences and relations carry course_id so per-course views and the
# isolation boundary (see docs/design/topic-taxonomy-isolation.md) stay
# checkable. This layer is read-side only — retrieval and generation never
# query it, and it never queries them.
class Topic(Base):
    """Canonical topic — a normalized concept, independent of any one course."""

    __tablename__ = "topic"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    canonical_name: Mapped[str] = mapped_column(String, unique=True)
    description: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String, default=func.now())
    created_by: Mapped[Optional[str]] = mapped_column(ForeignKey("app_user.id"))

    aliases: Mapped[List["TopicAlias"]] = relationship(
        back_populates="topic", cascade="all, delete-orphan"
    )
    occurrences: Mapped[List["TopicOccurrence"]] = relationship(
        back_populates="topic", cascade="all, delete-orphan"
    )


class TopicAlias(Base):
    """An alternate name that resolves to a canonical topic.

    Added only through an explicit curation action (topic_service.add_alias)
    — see docs/design/topic-taxonomy-isolation.md for why this first pass is
    manual curation rather than embedding/LLM-based merging.
    """

    __tablename__ = "topic_alias"
    __table_args__ = (UniqueConstraint("alias", name="uq_topic_alias_alias"),)

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    topic_id: Mapped[str] = mapped_column(ForeignKey("topic.id"), index=True)
    alias: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String, default=func.now())
    created_by: Mapped[Optional[str]] = mapped_column(ForeignKey("app_user.id"))

    topic: Mapped["Topic"] = relationship(back_populates="aliases")


class TopicOccurrence(Base):
    """A place a topic appears: a lesson, optionally anchored to the specific
    source passage (parent chunk) the match came from.

    Populated from the existing outline pipeline's persisted output (lesson
    title/description and their source_refs_json), not a separate extraction
    pass — see app/services/topic_service.populate_occurrences_for_course.
    """

    __tablename__ = "topic_occurrence"
    __table_args__ = (
        UniqueConstraint(
            "topic_id", "lesson_id", "chunk_id",
            name="uq_topic_occurrence_topic_lesson_chunk",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    topic_id: Mapped[str] = mapped_column(ForeignKey("topic.id"), index=True)
    course_id: Mapped[str] = mapped_column(ForeignKey("course.id"), index=True)
    lesson_id: Mapped[str] = mapped_column(ForeignKey("lesson.id"), index=True)
    chunk_id: Mapped[Optional[str]] = mapped_column(String)
    role: Mapped[str] = mapped_column(String, default=TopicOccurrenceRole.INTRODUCED)
    matched_term: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String, default=func.now())

    topic: Mapped["Topic"] = relationship(back_populates="occurrences")


class TopicRelation(Base):
    """A directed edge between two canonical topics (prerequisite or related-to).

    source distinguishes edges seeded from outline ordering from edges a
    human curated — see TopicRelationSource.
    """

    __tablename__ = "topic_relation"
    __table_args__ = (
        UniqueConstraint(
            "topic_id", "related_topic_id", "relation_type",
            name="uq_topic_relation_edge",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    topic_id: Mapped[str] = mapped_column(ForeignKey("topic.id"), index=True)
    related_topic_id: Mapped[str] = mapped_column(ForeignKey("topic.id"), index=True)
    relation_type: Mapped[str] = mapped_column(String)
    source: Mapped[str] = mapped_column(String, default=TopicRelationSource.MANUAL)
    course_id: Mapped[Optional[str]] = mapped_column(ForeignKey("course.id"))
    created_at: Mapped[str] = mapped_column(String, default=func.now())
    created_by: Mapped[Optional[str]] = mapped_column(ForeignKey("app_user.id"))

    topic: Mapped["Topic"] = relationship(foreign_keys=[topic_id])
    related_topic: Mapped["Topic"] = relationship(foreign_keys=[related_topic_id])
