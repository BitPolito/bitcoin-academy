"""Changing and recovering a password, and deleting an account."""
import pytest

from app.core.config import (
    create_access_token,
    create_password_reset_token,
    get_password_hash,
    settings,
)
from app.core.rate_limit import limiter
from app.core.token_blacklist import token_blacklist
from app.db.models import (
    AttemptAnswer,
    Certificate,
    Course,
    Enrolment,
    Question,
    Quiz,
    QuizAttempt,
    QuizScope,
    Resource,
    StudySession,
    StudyTurn,
    User,
    UserBadge,
    UserLessonProgress,
    UserRole,
)
from app.middleware.security import lockout_manager
from app.services import auth_service, email_service
from tests.conftest import enrol, make_course_with_lessons

EMAIL = "learner@example.com"
OLD, NEW = "SecureP@ss123!", "An0ther-Harbour!"


@pytest.fixture(autouse=True)
def clean_state():
    limiter.enabled = False
    limiter.reset()
    token_blacklist.clear()
    lockout_manager.clear_attempts(EMAIL)
    yield
    token_blacklist.clear()
    lockout_manager.clear_attempts(EMAIL)
    limiter.enabled = True


@pytest.fixture
def outbox(monkeypatch) -> list[tuple[str, str]]:
    """Password recovery is on, and emails end up here as (address, text)."""
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(settings, "SMTP_FROM", "academy@example.com")
    monkeypatch.setattr(email_service, "_send", lambda to, subject, body: sent.append((to, body)))
    return sent


def _bearer(session: dict) -> dict:
    return {"Authorization": f"Bearer {session['tokens']['access_token']}"}


def _register(client) -> dict:
    response = client.post("/api/auth/register", json={"email": EMAIL, "password": OLD})
    assert response.status_code == 201, response.text
    return response.json()


def _login(client, password: str):
    return client.post("/api/auth/login", json={"email": EMAIL, "password": password})


def _is_open(client, session: dict) -> bool:
    """Whether the access token still works, and the refresh token with it."""
    access = client.get("/api/auth/me", headers=_bearer(session)).status_code == 200
    refresh = client.post(
        "/api/auth/refresh", json={"refresh_token": session["tokens"]["refresh_token"]}
    ).status_code == 200
    assert access == refresh
    return access


def _change(client, session: dict, current: str, new: str):
    return client.post(
        "/api/auth/password",
        json={"current_password": current, "password": new},
        headers=_bearer(session),
    )


def _reset(client, token: str, password: str):
    return client.post("/api/auth/password/reset", json={"token": token, "password": password})


def _forgot(client, email: str = EMAIL):
    return client.post("/api/auth/password/forgot", json={"email": email})


class TestChangePassword:
    def test_changes_it_and_ends_the_other_sessions_only(self, client):
        here = _register(client)
        elsewhere = _login(client, OLD).json()

        assert _change(client, here, OLD, NEW).status_code == 200

        assert _is_open(client, here)
        assert not _is_open(client, elsewhere)
        assert _login(client, OLD).status_code == 401
        assert _is_open(client, _login(client, NEW).json())

    def test_a_sign_in_during_the_change_does_not_survive_it(self, client, monkeypatch):
        """Whoever knows the old password could otherwise keep a session by insisting."""
        here = _register(client)
        check = auth_service.verify_password

        def change_then_check(password, stored):
            monkeypatch.setattr(auth_service, "verify_password", check)
            assert _change(client, here, OLD, NEW).status_code == 200
            return check(password, stored)

        monkeypatch.setattr(auth_service, "verify_password", change_then_check)
        opened = _login(client, OLD).json()

        assert not _is_open(client, opened)
        assert _is_open(client, here)

    def test_a_sign_in_just_before_the_commit_does_not_survive_it(self, client, monkeypatch):
        """Until the commit other requests still read the old password."""
        here = _register(client)
        revoke = token_blacklist.revoke_user
        opened: list[str] = []

        def revoke_then_sign_in(*args):
            revoke(*args)
            if not opened:
                opened.append(create_access_token(here["user"]["id"], EMAIL, "student"))

        monkeypatch.setattr(token_blacklist, "revoke_user", revoke_then_sign_in)
        assert _change(client, here, OLD, NEW).status_code == 200
        headers = {"Authorization": f"Bearer {opened[0]}"}
        assert client.get("/api/auth/me", headers=headers).status_code == 401

    def test_a_refresh_during_the_change_does_not_survive_it(self, client, monkeypatch):
        here = _register(client)
        elsewhere = _login(client, OLD).json()
        is_revoked = auth_service.is_token_family_revoked

        def change_then_check(family_id):
            monkeypatch.setattr(auth_service, "is_token_family_revoked", is_revoked)
            get_user = auth_service.UserRepository.get_by_id

            def change_then_read(repo, user_id):
                monkeypatch.setattr(auth_service.UserRepository, "get_by_id", get_user)
                assert _change(client, here, OLD, NEW).status_code == 200
                return get_user(repo, user_id)

            monkeypatch.setattr(auth_service.UserRepository, "get_by_id", change_then_read)
            return is_revoked(family_id)

        monkeypatch.setattr(auth_service, "is_token_family_revoked", change_then_check)
        refresh_token = elsewhere["tokens"]["refresh_token"]
        renewed = client.post("/api/auth/refresh", json={"refresh_token": refresh_token})
        assert not _is_open(client, {"tokens": renewed.json()})

    def test_a_wrong_current_password_counts_for_the_lockout(self, client):
        session = _register(client)
        for _ in range(4):
            assert _change(client, session, "wrong", NEW).status_code == 403
        assert _change(client, session, "wrong", NEW).status_code == 429
        assert _change(client, session, OLD, NEW).status_code == 429

    @pytest.mark.parametrize("weak", ["Short1!", "Learner-Harbour7!"])
    def test_a_weak_password_or_one_with_the_email_is_refused(self, client, weak):
        session = _register(client)
        assert _change(client, session, OLD, weak).status_code == 422
        assert _login(client, OLD).status_code == 200


class TestRecoverPassword:
    def test_the_emailed_link_works_once_and_ends_every_session(self, client, outbox):
        session = _register(client)
        lockout_manager.record_failed_attempt(EMAIL)
        assert _forgot(client).status_code == 200
        [(to, text)] = outbox
        assert to == EMAIL
        token = text.split(f"{settings.WEB_URL}/reset-password#")[1].split()[0]

        assert _reset(client, token, NEW).status_code == 200

        assert not _is_open(client, session)
        assert _login(client, NEW).status_code == 200
        assert lockout_manager.get_attempt_count(EMAIL) == 0
        again = _reset(client, token, OLD)
        assert again.status_code == 400
        assert "Ask for a new one" in again.json()["error"]["message"]

    def test_two_uses_at_the_same_moment_leave_one_password(self, client, db, monkeypatch):
        _register(client)
        user = db.query(User).filter_by(email=EMAIL).one()
        token = create_password_reset_token(user.id, user.password_hash)
        hash_password = auth_service.get_password_hash

        def reset_then_hash(password):
            monkeypatch.setattr(auth_service, "get_password_hash", hash_password)
            assert _reset(client, token, NEW).status_code == 200
            return hash_password(password)

        monkeypatch.setattr(auth_service, "get_password_hash", reset_then_hash)
        assert _reset(client, token, "Th1rd-Lighthouse!").status_code == 409
        assert _login(client, NEW).status_code == 200

    def test_the_answer_does_not_tell_if_the_account_exists(self, client, outbox):
        _register(client)
        known, unknown = _forgot(client), _forgot(client, "nobody@example.com")
        assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
        assert [to for to, _ in outbox] == [EMAIL]

    def test_an_address_gets_a_few_emails(self, client, outbox):
        _register(client)
        assert {_forgot(client).status_code for _ in range(5)} == {200}
        assert len(outbox) == 3

    def test_a_mail_server_error_stays_in_the_log(self, client, outbox, monkeypatch, caplog):
        def fail(*_):
            raise OSError("connection refused")

        _register(client)
        monkeypatch.setattr(email_service, "_send", fail)
        assert _forgot(client).status_code == 200
        assert "Password reset email not sent" in caplog.text

    def test_without_an_email_server_it_is_unavailable(self, client):
        response = _forgot(client)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "PASSWORD_RECOVERY_UNAVAILABLE"

    def test_an_expired_link_or_a_sign_in_token_is_refused(self, client, db, monkeypatch):
        session = _register(client)
        user = db.query(User).filter_by(email=EMAIL).one()
        monkeypatch.setattr(settings, "PASSWORD_RESET_EXPIRE_MINUTES", -1)
        expired = create_password_reset_token(user.id, user.password_hash)
        for token in (expired, session["tokens"]["access_token"], "nonsense"):
            assert _reset(client, token, NEW).status_code == 400

    def test_a_reset_token_does_not_sign_in(self, client, db):
        _register(client)
        user = db.query(User).filter_by(email=EMAIL).one()
        token = create_password_reset_token(user.id, user.password_hash)
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/auth/me", headers=headers).status_code == 401


class TestDeleteAccount:
    def _delete(self, client, session: dict, password: str):
        return client.request(
            "DELETE", "/api/auth/me", json={"password": password}, headers=_bearer(session)
        )

    def test_personal_data_goes_and_courses_stay(self, client, db):
        session = _register(client)
        user_id = session["user"]["id"]
        course, lessons = make_course_with_lessons(db)
        course.owner_id = user_id
        enrol(db, db.get(User, user_id), course)
        quiz = Quiz(scope=QuizScope.LESSON, lesson_id=lessons[0].id)
        db.add(quiz)
        db.flush()
        question = Question(quiz_id=quiz.id, prompt="?", qtype="mcq")
        attempt = QuizAttempt(user_id=user_id, quiz_id=quiz.id)
        db.add_all([question, attempt])
        db.flush()
        db.add_all([
            AttemptAnswer(attempt_id=attempt.id, question_id=question.id),
            Certificate(user_id=user_id, course_id=course.id, code="CODE", verification_hash="h"),
            Resource(title="Notes", parent_type="course", parent_id=course.id, created_by=user_id),
        ])
        db.commit()
        sessions = f"/api/courses/{course.id}/sessions"
        study = client.post(sessions, json={}, headers=_bearer(session)).json()
        turn = {"action": "explain", "query": "What is a block?", "answer": "A block is"}
        client.post(f"{sessions}/{study['id']}/turns", json=turn, headers=_bearer(session))
        assert db.query(StudyTurn).count() == 1
        client.post(
            "/api/progress/update",
            json={"lesson_id": lessons[0].id, "course_id": course.id, "status": "completed"},
            headers=_bearer(session),
        )
        assert db.query(UserBadge).filter_by(user_id=user_id).count() > 0
        course_id = course.id

        assert self._delete(client, session, "wrong").status_code == 403
        assert self._delete(client, session, OLD).status_code == 200

        db.expire_all()
        assert db.query(User).filter_by(id=user_id).count() == 0
        for model in (
            QuizAttempt,
            AttemptAnswer,
            UserLessonProgress,
            UserBadge,
            Certificate,
            Enrolment,
            StudySession,
            StudyTurn,
        ):
            assert db.query(model).count() == 0
        assert db.query(Course).filter_by(id=course_id).one().owner_id is None
        assert db.query(Resource).one().created_by is None
        assert not _is_open(client, session)
        assert _login(client, OLD).status_code == 401

    def test_the_only_administrator_stays(self, client, db):
        db.add(User(email=EMAIL, password_hash=get_password_hash(OLD), role=UserRole.ADMIN))
        db.commit()
        session = _login(client, OLD).json()
        assert self._delete(client, session, OLD).status_code == 409

        db.add(User(email="second@example.com", password_hash="x", role=UserRole.ADMIN))
        db.commit()
        assert self._delete(client, session, OLD).status_code == 200


def test_the_email_goes_out_encrypted(monkeypatch):
    """A plain connection would expose the server password and the link."""
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls.append((host, port))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def starttls(self, context):
            calls.append("starttls")

        def login(self, user, password):
            calls.append("login")

        def send_message(self, message):
            calls.append(message["To"])

    monkeypatch.setattr(email_service.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(settings, "SMTP_USER", "academy")
    email_service._send(EMAIL, "Subject", "Text")
    assert calls == [("smtp.example.com", 587), "starttls", "login", EMAIL]
