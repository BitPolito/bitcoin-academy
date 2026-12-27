"""Shared pytest fixtures for unit and integration tests.

Uses an in-memory SQLite database so tests are fast, isolated, and require
no external services.

SQLite note: StaticPool forces all connections to reuse the same underlying
connection, which makes the in-memory database visible across threads (needed
because FastAPI runs endpoints in a thread pool).
"""
import os
import re
import uuid

# The suite must never reach a real QVAC service. Several tests assert the
# fallback taken when QVAC is unreachable, and a QVAC started locally (start.sh,
# or the URL in services/ai/.env) changed their results (#208). Point every
# module-level client at a closed port before the app is imported; load_dotenv
# does not override variables that are already set.
os.environ["QVAC_SERVICE_URL"] = "http://127.0.0.1:9"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import session as app_session
from app.db.models import (
    Badge,
    Base,
    Chapter,
    Course,
    Enrolment,
    Lesson,
    Section,
    User,
    UserRole,
)
from app.db.session import get_db
from app.main import app

TEST_DB_URL = "sqlite:///:memory:"

_LEADING_SQL_COMMENTS = re.compile(
    r"^(?:\s|--[^\n]*(?:\n|$)|/\*.*?\*/)+",
    re.DOTALL,
)

# A leading WITH clause hides the real verb. The group is optional, so a bare
# INSERT still matches, and a WITH ... SELECT does not.
_WRITE_SQL = re.compile(
    r"^\s*(?:WITH\s+(?:RECURSIVE\s+)?.+?\)\s*)?"
    r"(INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|REPLACE|TRUNCATE)\b",
    re.IGNORECASE | re.DOTALL,
)


@pytest.fixture(autouse=True)
def _application_database_is_untouched():
    """DATABASE_URL may point at a developer's real database: tests must not
    write to it. Auth tests once dropped every table there in teardown (#299).

    The listener raises before cursor.execute, so the statement never reaches
    the database. An assertion at teardown would report the write too late.
    """

    def _block(conn, cursor, statement, parameters, context, executemany):
        if statement and _WRITE_SQL.match(_LEADING_SQL_COMMENTS.sub("", statement)):
            raise AssertionError(
                "Test tried to write to the application database: "
                + statement.strip().splitlines()[0]
            )

    event.listen(app_session.engine, "before_cursor_execute", _block)
    try:
        yield
    finally:
        event.remove(app_session.engine, "before_cursor_execute", _block)


@pytest.fixture(scope="function")
def engine():
    _engine = create_engine(
        TEST_DB_URL,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(_engine)
    yield _engine
    Base.metadata.drop_all(_engine)


@pytest.fixture(scope="function")
def db(engine) -> Session:
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = SessionLocal()
    _seed_badges(session)
    yield session
    session.close()


@pytest.fixture
def enforce_foreign_keys(engine) -> None:
    """Make SQLite reject orphan rows, as Postgres does in production."""
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")


def _seed_badges(session: Session) -> None:
    for data in [
        {
            "id": "badge-lesson",
            "slug": "lesson_complete",
            "name": "Lesson Completed",
            "description": "First lesson done.",
            "icon": "📖",
        },
        {
            "id": "badge-course",
            "slug": "course_complete",
            "name": "Course Completed",
            "description": "All lessons done.",
            "icon": "🎓",
        },
    ]:
        if not session.query(Badge).filter_by(slug=data["slug"]).first():
            session.add(Badge(**data))
    session.commit()


# ---------------------------------------------------------------------------
# Helpers to build test entities
# ---------------------------------------------------------------------------

def make_user(db: Session, role: UserRole = UserRole.STUDENT) -> User:
    user = User(
        id=str(uuid.uuid4()),
        email=f"test-{uuid.uuid4()}@example.com",
        password_hash="hashed",
        display_name="Test User",
        role=role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def make_course_with_lessons(db: Session, n_lessons: int = 2):
    """Create a Section → Course → Chapter → N Lessons tree. Returns (course, lessons)."""
    section = Section(id=str(uuid.uuid4()), title="Test Section")
    db.add(section)

    course = Course(
        id=str(uuid.uuid4()),
        section_id=section.id,
        title="Test Course",
    )
    db.add(course)

    chapter = Chapter(
        id=str(uuid.uuid4()),
        course_id=course.id,
        title="Test Chapter",
        order_index=0,
    )
    db.add(chapter)

    lessons = []
    for i in range(n_lessons):
        lesson = Lesson(
            id=str(uuid.uuid4()),
            chapter_id=chapter.id,
            title=f"Lesson {i + 1}",
            content="Content.",
            order_index=i,
        )
        db.add(lesson)
        lessons.append(lesson)

    db.commit()
    for obj in [section, course, chapter] + lessons:
        db.refresh(obj)
    return course, lessons


def enrol(db: Session, user: User, course: Course) -> None:
    """Let a student read a course."""
    db.add(Enrolment(user_id=user.id, course_id=course.id))
    db.commit()


@pytest.fixture
def documents_exist(monkeypatch):
    """Retrieval drops chunks of documents missing from the database: accept the
    invented document ids of tests that have no database."""
    from app.repositories import document_repo

    monkeypatch.setattr(document_repo, "existing_ids", lambda db, ids: ids)


# ---------------------------------------------------------------------------
# TestClient fixture (overrides get_db with the in-memory session)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="function")
def client(db: Session, monkeypatch) -> TestClient:
    # The override creates a new Session from the same engine per request,
    # so each endpoint call gets a fresh session connected to the same in-memory DB.
    _engine = db.get_bind()
    _SessionLocal = sessionmaker(bind=_engine, autocommit=False, autoflush=False)

    def _override_get_db():
        session = _SessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_get_db

    # get_db_context() (used outside FastAPI's DI — feedback_api, study_api's
    # session persistence, background-task fallbacks) reads app.db.session's
    # module-level SessionLocal directly, which dependency_overrides above does
    # NOT touch. Without this, those code paths silently hit the real
    # DATABASE_URL engine instead of the in-memory test DB.
    monkeypatch.setattr("app.db.session.SessionLocal", _SessionLocal)

    c = TestClient(app)
    yield c
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def memory_cache(monkeypatch):
    """The real answer cache on a dictionary in place of Redis."""
    from app.services import cache_service

    class _Redis(dict):
        def set(self, key, value, ex=None):
            self[key] = value

    store = _Redis()
    monkeypatch.setattr(cache_service, "_ENABLED", True)
    monkeypatch.setattr(cache_service, "_redis_client", lambda *_args: store)
    return store
