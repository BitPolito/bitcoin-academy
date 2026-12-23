import uuid

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url
from alembic.config import Config
from alembic import command

@pytest.mark.integration
def test_alembic_upgrade_head_on_empty_db(tmp_path, monkeypatch):
    """
    Issue #207: Ensure 'alembic upgrade head' successfully runs from 0001 to head
    on a completely empty database without duplicate table/column OperationalErrors.
    """
    # 1. Setup a fresh, empty SQLite database in a temporary directory
    db_path = tmp_path / "test_migrations.db"
    db_url = f"sqlite:///{db_path}"

    # 2. Mock the app's settings so alembic's env.py targets our empty test DB
    from app.core.config import settings
    if hasattr(settings, "SQLALCHEMY_DATABASE_URI"):
        monkeypatch.setattr(settings, "SQLALCHEMY_DATABASE_URI", db_url)
    if hasattr(settings, "DATABASE_URL"):
        monkeypatch.setattr(settings, "DATABASE_URL", db_url)

    # Also set env variables just in case
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("SQLALCHEMY_DATABASE_URI", db_url)

    # Configure Alembic dynamically
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    # 3. Execute upgrade head
    # This will crash if 0001 uses Base.metadata.create_all()
    # and 0002 tries to create answer_feedback again.
    command.upgrade(alembic_cfg, "head")

    # 4. Verify the schema reached head successfully
    engine = create_engine(db_url)
    inspector = inspect(engine)

    # Assert Baseline (0001)
    assert inspector.has_table("app_user")
    assert inspector.has_table("course")
    assert inspector.has_table("chunk_parent")

    # Assert 0002
    assert inspector.has_table("answer_feedback")

    # Assert 0004
    assert inspector.has_table("generation_run")

    # Assert 0004, 0005, 0008 columns applied to lesson
    lesson_cols = [c["name"] for c in inspector.get_columns("lesson")]
    assert "status" in lesson_cols                # 0004
    assert "source_refs_json" in lesson_cols      # 0004
    assert "content_hash" in lesson_cols          # 0005
    assert "is_human_modified" in lesson_cols     # 0008

    # Assert 0006 columns applied to quiz
    quiz_cols = [c["name"] for c in inspector.get_columns("quiz")]
    assert "course_id" in quiz_cols               # 0006

    # 5. Verify downgrade is clean (Rolls back to base)
    command.downgrade(alembic_cfg, "base")
    inspector = inspect(engine)
    assert not inspector.has_table("app_user")
    assert not inspector.has_table("answer_feedback")

def _describe_schema(url: str) -> dict:
    inspector = inspect(create_engine(url))
    schema = {}
    for table in inspector.get_table_names():
        if table == "alembic_version":
            continue
        schema[table] = {
            "columns": sorted(c["name"] for c in inspector.get_columns(table)),
            "indexes": sorted(
                (tuple(i["column_names"]), bool(i["unique"])) for i in inspector.get_indexes(table)
            ),
            "foreign_keys": sorted(
                (tuple(fk["constrained_columns"]), fk["referred_table"])
                for fk in inspector.get_foreign_keys(table)
            ),
        }
    return schema


@pytest.mark.integration
def test_alembic_head_matches_models(tmp_path, monkeypatch):
    """`alembic upgrade head` builds the same tables, columns, indexes and
    foreign keys as Base.metadata.create_all(), the path init_db() takes."""
    from app.core.config import settings
    from app.db.models import Base

    migrated_url = f"sqlite:///{tmp_path / 'migrated.db'}"
    created_url = f"sqlite:///{tmp_path / 'created.db'}"
    monkeypatch.setattr(settings, "DATABASE_URL", migrated_url)

    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", migrated_url)
    command.upgrade(alembic_cfg, "head")
    Base.metadata.create_all(create_engine(created_url))

    assert _describe_schema(migrated_url) == _describe_schema(created_url)


# Differences between the migrations and the models that need a new migration.
# answer_feedback.created_at has a default, so NULL can only be written on purpose.
_KNOWN_DRIFT = {("modify_nullable", "answer_feedback", "created_at")}


def _migrate(url, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "DATABASE_URL", url)
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    return config, create_engine(url)


@pytest.fixture
def migrated(tmp_path, monkeypatch):
    """A database built by `alembic upgrade head`: (Alembic config, engine)."""
    return _migrate(f"sqlite:///{tmp_path / 'migrated.db'}", monkeypatch)


@pytest.fixture
def migrated_postgres(monkeypatch):
    """The same in a new database of the PostgreSQL server that the tests use."""
    from app.core.config import settings

    server = make_url(settings.DATABASE_URL)
    if server.get_backend_name() != "postgresql":
        pytest.skip("DATABASE_URL is not PostgreSQL")
    name = f"migrations_{uuid.uuid4().hex}"
    admin = create_engine(server, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(f"CREATE DATABASE {name}")
    try:
        config, engine = _migrate(
            server.set(database=name).render_as_string(hide_password=False), monkeypatch)
        yield config, engine
        engine.dispose()
    finally:
        with admin.connect() as connection:
            connection.exec_driver_sql(f"DROP DATABASE {name} WITH (FORCE)")
        admin.dispose()


@pytest.mark.integration
def test_migrated_columns_have_the_type_and_nullability_of_the_models(migrated):
    """The comparison above covers names only."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from app.db.models import Base

    with migrated[1].connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        differences = compare_metadata(context, Base.metadata)

    # Column changes come as [(kind, schema, table, column, ...)], the rest as a flat tuple.
    found = {(d[0][0], *d[0][2:4]) if isinstance(d, list) else d for d in differences}
    assert found - _KNOWN_DRIFT == set()


@pytest.mark.integration
def test_rolling_back_the_latest_migrations_and_upgrading_again_keeps_the_course(migrated):
    config, engine = migrated
    before = _describe_schema(str(engine.url))
    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO section (id, title) VALUES ('s', 'S')")
        connection.exec_driver_sql("INSERT INTO course (id, section_id, title) VALUES ('c', 's', 'Course')")
        connection.exec_driver_sql("INSERT INTO chapter (id, course_id, title) VALUES ('h', 'c', 'Chapter')")
        connection.exec_driver_sql(
            "INSERT INTO lesson (id, chapter_id, title, content) VALUES ('l', 'h', 'Lesson', 'Text')")

    command.downgrade(config, "0006")
    assert "is_stale" not in {c["name"] for c in inspect(engine).get_columns("lesson")}
    command.upgrade(config, "head")

    assert _describe_schema(str(engine.url)) == before
    with engine.connect() as connection:
        row = connection.exec_driver_sql(
            "SELECT content, is_stale, is_human_modified FROM lesson").one()
    assert tuple(row) == ("Text", 0, 0)


@pytest.mark.integration
@pytest.mark.parametrize("database", ["migrated", "migrated_postgres"])
def test_students_who_already_used_a_course_are_enrolled_in_it(database, request):
    config, engine = request.getfixturevalue(database)
    command.downgrade(config, "0011")
    with engine.begin() as connection:
        run = connection.exec_driver_sql
        run("INSERT INTO section (id, title) VALUES ('s', 'S')")
        for user in ("owner", "course", "chapter", "lesson", "certificate", "course-quiz",
                     "lesson-quiz", "chapter-test", "twice", "new"):
            run("INSERT INTO app_user (id, email, role) "
                f"VALUES ('{user}', '{user}@example.com', 'student')")
        run("INSERT INTO app_user (id, email, role) VALUES "
            "('teacher', 'teacher@example.com', 'instructor'), ('boss', 'boss@example.com', 'admin')")
        for course, active, owner in (("c", "TRUE", "'owner'"), ("deleted", "FALSE", "'owner'"),
                                      ("ownerless", "TRUE", "NULL"), ("unused", "TRUE", "'owner'")):
            run("INSERT INTO course (id, section_id, title, is_active, owner_id) "
                f"VALUES ('{course}', 's', 'Course', {active}, {owner})")
        run("INSERT INTO chapter (id, course_id, title) VALUES ('h', 'c', 'Chapter')")
        run("INSERT INTO lesson (id, chapter_id, title, content) "
            "VALUES ('l', 'h', 'Lesson', 'Text')")
        run("INSERT INTO chapter_test (id, chapter_id, title) VALUES ('t', 'h', 'Test')")
        run("INSERT INTO quiz (id, scope, course_id, lesson_id) VALUES "
            "('qc', 'course', 'c', NULL), ('ql', 'lesson', NULL, 'l'), "
            "('qt', 'chapter_test', NULL, NULL)")
        run("INSERT INTO chapter_test_quiz (chapter_test_id, quiz_id) VALUES ('t', 'qt')")

        run("INSERT INTO user_course_progress (user_id, course_id) VALUES ('course', 'c'), "
            "('twice', 'c'), ('owner', 'c'), ('new', 'deleted'), ('course', 'ownerless'), "
            "('teacher', 'c'), ('boss', 'c')")
        run("INSERT INTO user_chapter_progress (user_id, chapter_id) VALUES ('chapter', 'h')")
        run("INSERT INTO user_lesson_progress (user_id, lesson_id) "
            "VALUES ('lesson', 'l'), ('twice', 'l')")
        run("INSERT INTO certificate (id, user_id, course_id, code, verification_hash) "
            "VALUES ('x', 'certificate', 'c', 'CODE', 'hash')")
        run("INSERT INTO quiz_attempt (id, quiz_id, user_id) VALUES ('1', 'qc', 'course-quiz'), "
            "('2', 'ql', 'lesson-quiz'), ('3', 'qt', 'chapter-test')")

    command.upgrade(config, "head")

    with engine.connect() as connection:
        rows = connection.exec_driver_sql(
            "SELECT user_id, course_id, enrolled_at FROM course_enrolment").all()
        assert set(connection.exec_driver_sql("SELECT access, join_code FROM course")) == {
            ("private", None)
        }
    assert sorted((user, course) for user, course, _ in rows) == [
        ("certificate", "c"), ("chapter", "c"), ("chapter-test", "c"), ("course", "c"),
        ("course", "ownerless"), ("course-quiz", "c"), ("lesson", "c"), ("lesson-quiz", "c"),
        ("twice", "c"),
    ]
    assert all(enrolled_at for *_, enrolled_at in rows)
