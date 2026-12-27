"""Integration tests for /api/courses/{course_id}/sessions — issue #136.

Covers CRUD, authorization (no auth, wrong user), and course isolation (a
session created under one course must not be reachable or deletable from
another course's path, even for the same user).
"""
import pytest

from app.api import study_api
from app.core.config import create_access_token
from app.repositories import study_session_repo
from app.services.study_service import SourceChunk
from tests.conftest import enrol, make_course_with_lessons, make_user


def _auth(user_id: str) -> dict:
    token = create_access_token(user_id, "u@test.com", "student")
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Auth guard
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_sessions_require_auth(client, db):
    course, _ = make_course_with_lessons(db)
    resp = client.get(f"/api/courses/{course.id}/sessions")
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_create_list_get_delete_round_trip(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    headers = _auth(user.id)

    created = client.post(
        f"/api/courses/{course.id}/sessions", json={"title": "UTXO model"}, headers=headers
    )
    assert created.status_code == 200
    session_id = created.json()["id"]
    assert created.json()["title"] == "UTXO model"
    assert created.json()["turn_count"] == 0

    listed = client.get(f"/api/courses/{course.id}/sessions", headers=headers)
    assert listed.status_code == 200
    assert [s["id"] for s in listed.json()] == [session_id]

    detail = client.get(f"/api/courses/{course.id}/sessions/{session_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["turns"] == []

    deleted = client.delete(f"/api/courses/{course.id}/sessions/{session_id}", headers=headers)
    assert deleted.status_code == 200

    gone = client.get(f"/api/courses/{course.id}/sessions/{session_id}", headers=headers)
    assert gone.status_code == 404


@pytest.mark.integration
def test_get_unknown_session_returns_404(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    resp = client.get(f"/api/courses/{course.id}/sessions/does-not-exist", headers=_auth(user.id))
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Cross-user isolation
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_session_not_visible_to_another_user(client, db):
    owner = make_user(db)
    intruder = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, owner, course)
    enrol(db, intruder, course)

    created = client.post(
        f"/api/courses/{course.id}/sessions", json={}, headers=_auth(owner.id)
    )
    session_id = created.json()["id"]

    resp = client.get(
        f"/api/courses/{course.id}/sessions/{session_id}", headers=_auth(intruder.id)
    )
    assert resp.status_code == 404

    listed = client.get(f"/api/courses/{course.id}/sessions", headers=_auth(intruder.id))
    assert listed.json() == []


@pytest.mark.integration
def test_another_user_cannot_delete_session(client, db):
    owner = make_user(db)
    intruder = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, owner, course)
    enrol(db, intruder, course)

    created = client.post(
        f"/api/courses/{course.id}/sessions", json={}, headers=_auth(owner.id)
    )
    session_id = created.json()["id"]

    resp = client.delete(
        f"/api/courses/{course.id}/sessions/{session_id}", headers=_auth(intruder.id)
    )
    assert resp.status_code == 404

    still_there = client.get(
        f"/api/courses/{course.id}/sessions/{session_id}", headers=_auth(owner.id)
    )
    assert still_there.status_code == 200


# ---------------------------------------------------------------------------
# Course isolation
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_session_not_reachable_from_a_different_course_path(client, db):
    user = make_user(db)
    course_a, _ = make_course_with_lessons(db)
    course_b, _ = make_course_with_lessons(db)
    enrol(db, user, course_a)
    enrol(db, user, course_b)

    created = client.post(
        f"/api/courses/{course_a.id}/sessions", json={}, headers=_auth(user.id)
    )
    session_id = created.json()["id"]

    resp = client.get(
        f"/api/courses/{course_b.id}/sessions/{session_id}", headers=_auth(user.id)
    )
    assert resp.status_code == 404

    deleted = client.delete(
        f"/api/courses/{course_b.id}/sessions/{session_id}", headers=_auth(user.id)
    )
    assert deleted.status_code == 404

    still_there = client.get(
        f"/api/courses/{course_a.id}/sessions/{session_id}", headers=_auth(user.id)
    )
    assert still_there.status_code == 200


# ---------------------------------------------------------------------------
# Historical turn import (localStorage migration)
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_import_turn_appends_to_own_session(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    headers = _auth(user.id)

    session_id = client.post(
        f"/api/courses/{course.id}/sessions", json={}, headers=headers
    ).json()["id"]

    resp = client.post(
        f"/api/courses/{course.id}/sessions/{session_id}/turns",
        json={
            "action": "explain",
            "query": "What is a UTXO?",
            "answer": "A UTXO is an unspent transaction output.",
            "citations": [{"doc_id": "d1", "doc_name": "intro.pdf", "snippet": "..."}],
        },
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json()["query"] == "What is a UTXO?"

    detail = client.get(f"/api/courses/{course.id}/sessions/{session_id}", headers=headers)
    assert len(detail.json()["turns"]) == 1


@pytest.mark.integration
def test_import_turn_rejects_foreign_session(client, db):
    owner = make_user(db)
    intruder = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, owner, course)
    enrol(db, intruder, course)

    session_id = client.post(
        f"/api/courses/{course.id}/sessions", json={}, headers=_auth(owner.id)
    ).json()["id"]

    resp = client.post(
        f"/api/courses/{course.id}/sessions/{session_id}/turns",
        json={"action": "explain", "query": "q", "answer": "a", "citations": []},
        headers=_auth(intruder.id),
    )
    assert resp.status_code == 404


@pytest.mark.integration
def test_create_session_for_unknown_course_is_not_found(client, db):
    user = make_user(db)
    resp = client.post("/api/courses/nope/sessions", json={}, headers=_auth(user.id))
    assert resp.status_code == 404


@pytest.mark.integration
def test_turn_with_a_parent_sized_snippet_is_persisted(client, db):
    """Parent chunks are about 1200 words, well above 4000 characters."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    session = study_session_repo.create_session(db, user.id, course.id)
    source = SourceChunk(snippet="word " * 1200, score=1.0, label="deck", doc_id="d1")
    turn_id = study_api._persist_turn(
        user.id, course.id, session.id, "explain", "q", "a", [source]
    )
    assert turn_id is not None


@pytest.mark.integration
def test_only_who_reads_the_course_reaches_its_sessions(client, db):
    student, stranger = make_user(db), make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, student, course)
    url = f"/api/courses/{course.id}/sessions"

    assert client.post(url, json={}, headers=_auth(student.id)).status_code == 200
    assert client.post(url, json={}, headers=_auth(stranger.id)).status_code == 404
    assert client.get(url, headers=_auth(stranger.id)).status_code == 404
