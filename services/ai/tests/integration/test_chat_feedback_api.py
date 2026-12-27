"""Integration tests for the answer feedback endpoint."""
import pytest
from sqlalchemy.orm import sessionmaker

from app.core.config import create_access_token
from app.db.models import AnswerFeedback, Course
from tests.conftest import enrol, make_user

URL = "/api/courses/course-1/chat/feedback"
BODY = {"session_id": "s1", "question": "What is a UTXO?", "answer": "An output.", "rating": -1}


@pytest.fixture(autouse=True)
def _feedback_uses_the_test_database(db, monkeypatch):
    # The endpoint opens its own session instead of using get_db.
    monkeypatch.setattr("app.db.session.SessionLocal", sessionmaker(bind=db.get_bind()))


@pytest.fixture()
def headers(db):
    user, course = make_user(db), Course(id="course-1", section_id="s1", title="Course")
    db.add(course)
    enrol(db, user, course)
    token = create_access_token(user.id, "u@test.com", "student")
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.integration
def test_rating_is_stored_with_the_answer_it_is_about(client, db, headers):
    resp = client.post(URL, json={**BODY, "comment": "Too short"}, headers=headers)

    assert resp.status_code == 200
    record = db.get(AnswerFeedback, resp.json()["id"])
    stored = {field: getattr(record, field) for field in BODY}
    assert stored == BODY
    assert (record.course_id, record.comment) == ("course-1", "Too short")


@pytest.mark.integration
def test_requires_auth(client, db):
    assert client.post(URL, json=BODY).status_code == 401
    assert db.query(AnswerFeedback).count() == 0


@pytest.mark.integration
@pytest.mark.parametrize(
    "change", [{"rating": 0}, {"rating": 5}, {"question": "x" * 2001}, {"answer": "x" * 10001}]
)
def test_invalid_feedback_is_rejected_and_not_stored(client, db, headers, change):
    resp = client.post(URL, json={**BODY, **change}, headers=headers)

    assert resp.status_code == 422
    assert db.query(AnswerFeedback).count() == 0
