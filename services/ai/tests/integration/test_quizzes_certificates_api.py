"""Integration tests for quiz and certificate endpoints.

Quizzes are fully DB-backed (course builder + study-page ad-hoc generation
share the same persistence path via quiz_generation.py, see P1 in
docs/next-features-plan.md). LLM calls are mocked.
"""
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import create_access_token
from app.db.models import (
    Certificate,
    Chapter,
    ChapterTest,
    Lesson,
    Quiz,
    QuizAttempt,
    QuizScope,
    UserRole,
)
from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk, EvidencePack
from app.services.quiz_generation import persist_quiz
from app.services.study_service import DispatchResult, SourceChunk
from tests.conftest import enrol, make_course_with_lessons, make_user


def _auth(user_id: str, role: str = "student") -> dict:
    token = create_access_token(user_id, "u@test.com", role)
    return {"Authorization": f"Bearer {token}"}


_QUESTIONS = [
    {
        "prompt": "What is a UTXO?",
        "options": [
            {"key": "A", "text": "An unspent transaction output"},
            {"key": "B", "text": "A mining reward"},
            {"key": "C", "text": "A block header"},
            {"key": "D", "text": "A wallet address"},
        ],
        "correct_key": "A",
        "concept_tag": "utxo-model",
        "difficulty": "beginner",
    }
]

_RETRIEVE_RESULT = DispatchResult(
    answer="",
    citations=[SourceChunk(snippet="A UTXO is an unspent transaction output.", score=0.9, label="p1")],
    retrieval_used=True,
    evidence_pack=EvidencePack(
        query="UTXO model basics",
        action="retrieve",
        chunks=[
            EvidenceChunk(
                chunk_id="chunk-1",
                text="A UTXO is an unspent transaction output.",
                score=0.9,
                anchor=CitationAnchor(
                    doc_id="doc-1", doc_name="p1", chunk_id="chunk-1", chunk_type="text",
                ),
            )
        ],
        total_candidates=1,
        ordering=[0],
        deduped_passages=["The whole section. A UTXO is an unspent transaction output."],
    ),
)


# ===========================================================================
# Quizzes — generation (course-scoped, ad-hoc topic)
# ===========================================================================

class TestGenerateQuiz:
    @pytest.mark.integration
    def test_generate_quiz_requires_auth(self, client, db):
        course, _ = make_course_with_lessons(db)
        resp = client.post(
            f"/api/courses/{course.id}/quizzes/generate", json={"query": "UTXO model basics"}
        )
        assert resp.status_code == 401

    @pytest.mark.integration
    def test_generate_quiz_persists_to_db(self, client, db):
        user = make_user(db)
        course, _ = make_course_with_lessons(db)
        enrol(db, user, course)

        with patch(
            "app.services.study_service.dispatch", new_callable=AsyncMock
        ) as mock_dispatch, patch(
            "app.services.quiz_generation.quiz_harness.run", new_callable=AsyncMock
        ) as mock_gj:
            mock_dispatch.return_value = _RETRIEVE_RESULT
            mock_gj.return_value = {"questions": _QUESTIONS, "trace": {"final_count": 1}}

            resp = client.post(
                f"/api/courses/{course.id}/quizzes/generate",
                json={"query": "UTXO model basics"},
                headers=_auth(user.id),
            )

        assert resp.status_code == 201
        body = resp.json()
        assert "id" in body
        assert body["scope"] == QuizScope.COURSE
        assert len(body["questions"]) == 1
        assert body["trace"] == {"final_count": 1}
        # No is_correct leak to the student-facing generate response
        for opt in body["questions"][0]["options"]:
            assert "is_correct" not in opt

        quiz = db.query(Quiz).filter(Quiz.id == body["id"]).first()
        assert quiz is not None
        assert quiz.course_id == course.id

    @pytest.mark.integration
    def test_generate_quiz_uses_evidence_pack_chunk_id(self, client, db):
        user = make_user(db)
        course, _ = make_course_with_lessons(db)
        enrol(db, user, course)

        with patch(
            "app.services.study_service.dispatch", new_callable=AsyncMock
        ) as mock_dispatch, patch(
            "app.services.quiz_generation.quiz_harness.run", new_callable=AsyncMock
        ) as mock_gj:
            mock_dispatch.return_value = _RETRIEVE_RESULT
            mock_gj.return_value = {"questions": _QUESTIONS, "trace": {"final_count": 1}}

            resp = client.post(
                f"/api/courses/{course.id}/quizzes/generate",
                json={"query": "UTXO model basics"},
                headers=_auth(user.id),
            )

        assert resp.status_code == 201
        args, _ = mock_gj.call_args_list[0]
        context_items = args[1]
        assert context_items == [{
            "chunk_id": "chunk-1",
            "label": "p1",
            "text": "The whole section. A UTXO is an unspent transaction output.",
        }]

    @pytest.mark.integration
    def test_generate_quiz_422_when_no_source_material(self, client, db):
        user = make_user(db)
        course, _ = make_course_with_lessons(db)
        enrol(db, user, course)

        with patch(
            "app.services.study_service.dispatch", new_callable=AsyncMock
        ) as mock_dispatch:
            mock_dispatch.return_value = DispatchResult(answer="", citations=[], retrieval_used=False)

            resp = client.post(
                f"/api/courses/{course.id}/quizzes/generate",
                json={"query": "PoW"},
                headers=_auth(user.id),
            )

        assert resp.status_code == 422
        mock_dispatch.assert_awaited_once()  # the short topic itself is accepted


class TestListQuizzes:
    @pytest.mark.integration
    def test_list_quizzes_requires_auth(self, client, db):
        course, _ = make_course_with_lessons(db)
        resp = client.get(f"/api/courses/{course.id}/quizzes")
        assert resp.status_code == 401

    @pytest.mark.integration
    def test_list_quizzes_returns_empty_list(self, client, db):
        user = make_user(db)
        course, _ = make_course_with_lessons(db)
        enrol(db, user, course)
        resp = client.get(
            f"/api/courses/{course.id}/quizzes",
            headers=_auth(user.id),
        )
        assert resp.status_code == 200
        assert resp.json() == []

    @pytest.mark.integration
    def test_list_quizzes_returns_only_this_course(self, client, db):
        user = make_user(db)
        course, _ = make_course_with_lessons(db)
        enrol(db, user, course)
        other_course, _ = make_course_with_lessons(db)

        persist_quiz(db, _QUESTIONS, scope=QuizScope.COURSE, title="Q1", course_id=course.id)
        persist_quiz(db, _QUESTIONS, scope=QuizScope.COURSE, title="Q2", course_id=other_course.id)

        resp = client.get(
            f"/api/courses/{course.id}/quizzes",
            headers=_auth(user.id),
        )
        body = resp.json()
        assert len(body) == 1
        assert body[0]["title"] == "Q1"


class TestGetQuiz:
    @pytest.mark.integration
    def test_get_quiz_requires_auth(self, client, db):
        resp = client.get("/api/quizzes/some-quiz-id")
        assert resp.status_code == 401

    @pytest.mark.integration
    def test_get_quiz_returns_404(self, client, db):
        user = make_user(db)
        resp = client.get(
            "/api/quizzes/nonexistent-quiz-id",
            headers=_auth(user.id),
        )
        assert resp.status_code == 404

    @pytest.mark.integration
    def test_get_quiz_404_body_has_error(self, client, db):
        user = make_user(db)
        resp = client.get(
            "/api/quizzes/nonexistent-quiz-id",
            headers=_auth(user.id),
        )
        body = resp.json()
        assert "error" in body or "detail" in body

    @pytest.mark.integration
    def test_get_quiz_never_exposes_is_correct(self, client, db):
        user = make_user(db)
        course, _ = make_course_with_lessons(db)
        enrol(db, user, course)
        quiz = persist_quiz(db, _QUESTIONS, scope=QuizScope.COURSE, title="Q", course_id=course.id)

        resp = client.get(f"/api/quizzes/{quiz.id}", headers=_auth(user.id))
        assert resp.status_code == 200
        for question in resp.json()["questions"]:
            for opt in question["options"]:
                assert "is_correct" not in opt


def _lesson_quiz(db, lesson):
    return persist_quiz(
        db, _QUESTIONS, scope=QuizScope.LESSON, title="Lesson quiz", lesson_id=lesson.id
    )


def _hide(db, lesson, level) -> None:
    target = lesson if level == "lesson" else db.get(Chapter, lesson.chapter_id)
    target.status = "draft"
    db.commit()


class TestLessonQuizForStudents:
    @pytest.mark.integration
    def test_requires_auth(self, client, db):
        _, lessons = make_course_with_lessons(db)
        _lesson_quiz(db, lessons[0])
        assert client.get(f"/api/lessons/{lessons[0].id}/quiz").status_code == 401

    @pytest.mark.integration
    def test_student_takes_the_quiz_without_seeing_the_answers(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        quiz = _lesson_quiz(db, lessons[0])

        body = client.get(f"/api/lessons/{lessons[0].id}/quiz", headers=_auth(user.id)).json()

        assert body["id"] == quiz.id
        question = body["questions"][0]
        assert question["prompt"] == "What is a UTXO?"
        assert set(question) == {"id", "prompt", "qtype", "order_index", "options"}
        assert all(set(option) == {"id", "label"} for option in question["options"])

        right = next(o for o in question["options"] if "unspent" in o["label"])
        attempt = client.post(
            f"/api/quizzes/{body['id']}/attempts",
            json={"answers": {question["id"]: right["id"]}},
            headers=_auth(user.id),
        )
        assert attempt.json()["score_pct"] == 100

    @pytest.mark.integration
    def test_newest_quiz_is_served_after_regeneration(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        old = _lesson_quiz(db, lessons[0])
        db.add(QuizAttempt(quiz_id=old.id, user_id=user.id))  # keeps the old version
        db.commit()
        new = _lesson_quiz(db, lessons[0])

        body = client.get(f"/api/lessons/{lessons[0].id}/quiz", headers=_auth(user.id)).json()

        assert body["id"] == new.id

    @pytest.mark.integration
    def test_404_when_the_lesson_has_no_quiz(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        resp = client.get(f"/api/lessons/{lessons[0].id}/quiz", headers=_auth(user.id))
        assert resp.status_code == 404


class TestUnpublishedQuizzes:
    @pytest.mark.integration
    @pytest.mark.parametrize("level", ["lesson", "chapter"])
    def test_lesson_quiz_is_hidden_from_students_only(self, client, db, level):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        quiz = _lesson_quiz(db, lessons[0])
        _hide(db, lessons[0], level)

        for url in (f"/api/lessons/{lessons[0].id}/quiz", f"/api/quizzes/{quiz.id}"):
            assert client.get(url, headers=_auth(user.id)).status_code == 404
            assert client.get(url, headers=_auth(user.id, "instructor")).status_code == 200

    @pytest.mark.integration
    def test_hidden_quiz_cannot_be_attempted_to_read_its_answers(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        quiz = _lesson_quiz(db, lessons[0])
        _hide(db, lessons[0], "lesson")

        resp = client.post(
            f"/api/quizzes/{quiz.id}/attempts",
            json={"answers": {"any": "any"}},
            headers=_auth(user.id),
        )

        assert resp.status_code == 404
        assert "correct_option_id" not in resp.text
        assert db.query(QuizAttempt).count() == 0

    @pytest.mark.integration
    def test_test_of_a_draft_chapter_is_hidden_from_students_only(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        _lesson_quiz(db, lessons[0])
        chapter_id = lessons[0].chapter_id
        built = client.post(
            f"/api/chapters/{chapter_id}/test/generate", headers=_auth(user.id, "instructor")
        ).json()
        _hide(db, lessons[0], "chapter")

        for url in (f"/api/chapters/{chapter_id}/test", f"/api/quizzes/{built['quiz_id']}"):
            assert client.get(url, headers=_auth(user.id)).status_code == 404
            assert client.get(url, headers=_auth(user.id, "instructor")).status_code == 200


    @pytest.mark.integration
    def test_course_owner_sees_the_quizzes_of_drafts(self, client, db):
        owner, other = make_user(db), make_user(db)
        course, lessons = make_course_with_lessons(db)
        other_course, _ = make_course_with_lessons(db)
        course.owner_id, other_course.owner_id = owner.id, other.id
        enrol(db, other, course)
        _lesson_quiz(db, lessons[0])
        chapter_id = lessons[0].chapter_id
        built = client.post(
            f"/api/chapters/{chapter_id}/test/generate", headers=_auth(owner.id)
        ).json()
        _hide(db, lessons[0], "lesson")
        _hide(db, lessons[0], "chapter")

        for path in (f"lessons/{lessons[0].id}/quiz", f"chapters/{chapter_id}/test",
                     f"quizzes/{built['quiz_id']}"):
            assert client.get(f"/api/{path}", headers=_auth(owner.id)).status_code == 200, path
            assert client.get(f"/api/{path}", headers=_auth(other.id)).status_code == 404, path


class TestSubmitQuiz:
    @pytest.mark.integration
    def test_submit_quiz_requires_auth(self, client, db):
        resp = client.post(
            "/api/quizzes/some-quiz-id/attempts",
            json={"answers": {"q1": "a"}},
        )
        assert resp.status_code == 401

    @pytest.mark.integration
    def test_submit_quiz_returns_404_for_unknown_quiz(self, client, db):
        user = make_user(db)
        resp = client.post(
            "/api/quizzes/nonexistent-quiz-id/attempts",
            json={"answers": {"q1": "a"}},
            headers=_auth(user.id),
        )
        assert resp.status_code == 404

    @pytest.mark.integration
    def test_submit_quiz_rejects_missing_answers(self, client, db):
        user = make_user(db)
        course, _ = make_course_with_lessons(db)
        enrol(db, user, course)
        quiz = persist_quiz(db, _QUESTIONS, scope=QuizScope.COURSE, title="Q", course_id=course.id)
        resp = client.post(
            f"/api/quizzes/{quiz.id}/attempts",
            json={},
            headers=_auth(user.id),
        )
        assert resp.status_code == 422

    @pytest.mark.integration
    def test_submit_quiz_persists_attempt_and_scores_correctly(self, client, db):
        from app.db.models import OptionChoice, Question, QuizAttempt

        user = make_user(db)
        course, _ = make_course_with_lessons(db)
        enrol(db, user, course)
        quiz = persist_quiz(db, _QUESTIONS, scope=QuizScope.COURSE, title="Q", course_id=course.id)

        question = db.query(Question).filter(Question.quiz_id == quiz.id).first()
        correct_opt = db.query(OptionChoice).filter(
            OptionChoice.question_id == question.id, OptionChoice.is_correct == True  # noqa: E712
        ).first()

        resp = client.post(
            f"/api/quizzes/{quiz.id}/attempts",
            json={"answers": {question.id: correct_opt.id}},
            headers=_auth(user.id),
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["score_pct"] == 100
        assert body["passed"] is True
        assert body["correct_count"] == 1
        assert body["corrections"][0]["is_correct"] is True

        attempt = db.query(QuizAttempt).filter(QuizAttempt.id == body["attempt_id"]).first()
        assert attempt is not None
        assert attempt.user_id == user.id
        assert attempt.score_pct == 100

    @pytest.mark.integration
    def test_submit_quiz_wrong_answer_scores_zero(self, client, db):
        from app.db.models import OptionChoice, Question

        user = make_user(db)
        course, _ = make_course_with_lessons(db)
        enrol(db, user, course)
        quiz = persist_quiz(db, _QUESTIONS, scope=QuizScope.COURSE, title="Q", course_id=course.id)

        question = db.query(Question).filter(Question.quiz_id == quiz.id).first()
        wrong_opt = db.query(OptionChoice).filter(
            OptionChoice.question_id == question.id, OptionChoice.is_correct == False  # noqa: E712
        ).first()

        resp = client.post(
            f"/api/quizzes/{quiz.id}/attempts",
            json={"answers": {question.id: wrong_opt.id}},
            headers=_auth(user.id),
        )
        body = resp.json()
        assert body["score_pct"] == 0
        assert body["passed"] is False


class TestMyQuizAttempts:
    @pytest.mark.integration
    def test_list_my_attempts_requires_auth(self, client, db):
        resp = client.get("/api/users/me/quiz-attempts")
        assert resp.status_code == 401

    @pytest.mark.integration
    @pytest.mark.parametrize("scope", [QuizScope.LESSON, QuizScope.CHAPTER_TEST, QuizScope.COURSE])
    def test_course_history_includes_each_scope_without_other_courses_or_users(self, client, db, scope):
        from app.db.models import ChapterTest, OptionChoice, Question

        user = make_user(db)
        other_user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        other_course, _ = make_course_with_lessons(db)
        for learner, attended in ((user, course), (other_user, course), (user, other_course)):
            enrol(db, learner, attended)
        kwargs = {"course_id": course.id} if scope == QuizScope.COURSE else {}
        if scope == QuizScope.LESSON:
            kwargs["lesson_id"] = lessons[0].id
        quiz = persist_quiz(db, _QUESTIONS, scope=scope, title="Scoped quiz", **kwargs)
        if scope == QuizScope.CHAPTER_TEST:
            chapter_test = ChapterTest(chapter_id=lessons[0].chapter_id, title="Chapter test")
            chapter_test.quizzes.append(quiz)
            db.add(chapter_test)
            db.commit()

        def submit(quiz, learner):
            question = db.query(Question).filter_by(quiz_id=quiz.id).first()
            option = db.query(OptionChoice).filter_by(question_id=question.id, is_correct=True).first()
            response = client.post(
                f"/api/quizzes/{quiz.id}/attempts",
                json={"answers": {question.id: option.id}}, headers=_auth(learner.id),
            )
            assert response.status_code == 200
            return response.json()["attempt_id"]

        expected_attempt = submit(quiz, user)
        submit(quiz, other_user)
        other_quiz = persist_quiz(db, _QUESTIONS, scope=QuizScope.COURSE, title="Other course", course_id=other_course.id)
        submit(other_quiz, user)
        response = client.get(f"/api/users/me/quiz-attempts?course_id={course.id}", headers=_auth(user.id))
        assert response.status_code == 200
        assert [item["attempt_id"] for item in response.json()] == [expected_attempt]
        assert len(client.get("/api/users/me/quiz-attempts", headers=_auth(user.id)).json()) == 2

    @pytest.mark.integration
    def test_list_my_attempts_returns_persisted_attempt(self, client, db):
        from app.db.models import OptionChoice, Question

        user = make_user(db)
        course, _ = make_course_with_lessons(db)
        enrol(db, user, course)
        quiz = persist_quiz(db, _QUESTIONS, scope=QuizScope.COURSE, title="Q", course_id=course.id)
        question = db.query(Question).filter(Question.quiz_id == quiz.id).first()
        opt = db.query(OptionChoice).filter(OptionChoice.question_id == question.id).first()

        client.post(
            f"/api/quizzes/{quiz.id}/attempts",
            json={"answers": {question.id: opt.id}},
            headers=_auth(user.id),
        )

        resp = client.get(
            f"/api/users/me/quiz-attempts?course_id={course.id}",
            headers=_auth(user.id),
        )
        assert resp.status_code == 200
        body = resp.json()
        assert len(body) == 1
        assert body[0]["quiz_id"] == quiz.id


# ===========================================================================
# Certificates
# ===========================================================================

class TestListCertificates:
    @pytest.mark.integration
    def test_list_certificates_requires_auth(self, client, db):
        resp = client.get("/api/users/me/certificates")
        assert resp.status_code == 401

    @pytest.mark.integration
    def test_list_certificates_returns_empty_list(self, client, db):
        user = make_user(db)
        resp = client.get(
            "/api/users/me/certificates",
            headers=_auth(user.id),
        )
        assert resp.status_code == 200
        assert resp.json() == {"items": []}

    @pytest.mark.integration
    def test_list_certificates_response_has_items_list(self, client, db):
        user = make_user(db)
        resp = client.get(
            "/api/users/me/certificates",
            headers=_auth(user.id),
        )
        assert isinstance(resp.json()["items"], list)


class TestVerifyCertificate:
    @pytest.mark.integration
    def test_verify_certificate_is_public(self, client, db):
        """Verify endpoint does not require auth."""
        resp = client.get("/api/certificates/verify/SOME-CODE-123")
        assert resp.status_code == 200

    @pytest.mark.integration
    def test_verify_certificate_returns_invalid(self, client, db):
        resp = client.get("/api/certificates/verify/FAKE-CODE-000")
        data = resp.json()
        assert data["valid"] is False

    @pytest.mark.integration
    def test_verify_certificate_echoes_code(self, client, db):
        code = "TEST-CERT-CODE-42"
        resp = client.get(f"/api/certificates/verify/{code}")
        assert resp.json()["code"] == code

    @pytest.mark.integration
    def test_verify_certificate_response_schema(self, client, db):
        resp = client.get("/api/certificates/verify/SOME-CODE")
        data = resp.json()
        assert "valid" in data
        assert "code" in data
        assert "course_name" in data
        assert "issued_at" in data
        assert "revoked" in data

    @pytest.mark.integration
    def test_confirms_the_certificate_without_personal_data(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        _complete(client, user, course, lessons)
        cert = _issue(client, user, course).json()

        resp = client.get(f"/api/certificates/verify/{cert['code']}")

        assert resp.json() == {
            "valid": True,
            "code": cert["code"],
            "course_name": course.title,
            "issued_at": cert["issued_at"],
            "revoked": False,
        }

    @pytest.mark.integration
    def test_code_is_accepted_in_lower_case(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        _complete(client, user, course, lessons)
        code = _issue(client, user, course).json()["code"]

        resp = client.get(f"/api/certificates/verify/{code.lower()}")

        assert (resp.json()["valid"], resp.json()["code"]) == (True, code)


def _complete(client, user, course, lessons) -> None:
    for lesson in lessons:
        resp = client.post(
            "/api/progress/update",
            json={"lesson_id": lesson.id, "course_id": course.id, "status": "completed"},
            headers=_auth(user.id),
        )
        assert resp.status_code == 200


def _issue(client, user, course):
    return client.post(
        f"/api/courses/{course.id}/certificates/issue", headers=_auth(user.id)
    )


def _add_lesson(db, chapter_id) -> None:
    db.add(Lesson(chapter_id=chapter_id, title="Added later", content="New"))
    db.commit()


def _add_chapter_test(db, chapter_id) -> str:
    """Add a version of the chapter's test and return the id of its quiz."""
    quiz = Quiz(scope=QuizScope.CHAPTER_TEST)
    db.add(ChapterTest(chapter_id=chapter_id, title="Test", quizzes=[quiz]))
    db.commit()
    return quiz.id


def _add_attempt(db, user, quiz_id, score) -> None:
    db.add(QuizAttempt(user_id=user.id, quiz_id=quiz_id, score_pct=score, passed=score >= 70))
    db.commit()


def _add_chapter(db, course, title, status="published") -> str:
    chapter = Chapter(course_id=course.id, title=title, status=status, order_index=1)
    db.add(chapter)
    db.commit()
    return chapter.id


class TestCertificateAndChapterTests:
    @pytest.mark.integration
    def test_every_existing_test_must_be_passed_and_sets_the_grade(self, client, db):
        user, other = make_user(db), make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        first = _add_chapter_test(db, lessons[0].chapter_id)
        second_chapter = _add_chapter(db, course, "Second")
        second = _add_chapter_test(db, second_chapter)
        _add_chapter(db, course, "Without a test")
        _complete(client, user, course, lessons)
        for score in (80, 90, 60):
            _add_attempt(db, user, first, score)
        _add_attempt(db, user, second, 60)
        _add_attempt(db, other, second, 100)

        refused = _issue(client, user, course)
        assert refused.status_code == 403
        assert refused.json()["error"]["message"].endswith("certificate: Second.")
        progress = client.get(f"/api/progress/{course.id}", headers=_auth(user.id)).json()
        assert progress["chapter_tests"] == [
            {"chapter_id": lessons[0].chapter_id, "title": "Test Chapter", "score": 90},
            {"chapter_id": second_chapter, "title": "Second", "score": None},
        ]

        _add_attempt(db, user, second, 71)
        issued = _issue(client, user, course)
        assert (issued.status_code, issued.json()["grade_pct"]) == (201, 80)

    @pytest.mark.integration
    def test_a_new_version_of_a_test_does_not_take_a_pass_away(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        _add_attempt(db, user, _add_chapter_test(db, lessons[0].chapter_id), 75)
        _add_chapter_test(db, lessons[0].chapter_id)
        _complete(client, user, course, lessons)
        assert _issue(client, user, course).json()["grade_pct"] == 75

    @pytest.mark.integration
    def test_a_course_without_tests_gives_a_certificate_without_a_grade(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        _add_chapter_test(db, _add_chapter(db, course, "Draft", status="draft"))
        _complete(client, user, course, lessons)
        issued = _issue(client, user, course)
        assert (issued.status_code, issued.json()["grade_pct"]) == (201, None)


class TestIssueCertificate:
    @pytest.mark.integration
    def test_requires_auth(self, client, db):
        course, _ = make_course_with_lessons(db)
        assert client.post(f"/api/courses/{course.id}/certificates/issue").status_code == 401

    @pytest.mark.integration
    def test_refused_until_every_lesson_is_completed(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db, n_lessons=2)
        enrol(db, user, course)
        _complete(client, user, course, lessons[:1])

        resp = _issue(client, user, course)

        assert resp.status_code == 403
        assert "not yet completed" in resp.json()["error"]["message"]
        assert db.query(Certificate).count() == 0

    @pytest.mark.integration
    def test_refused_for_a_course_without_lessons(self, client, db):
        user = make_user(db)
        course, _ = make_course_with_lessons(db, n_lessons=0)
        enrol(db, user, course)
        assert _issue(client, user, course).status_code == 403

    @pytest.mark.integration
    def test_issued_certificate_is_listed_for_its_owner_only(self, client, db):
        user, other = make_user(db), make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        _complete(client, user, course, lessons)

        resp = _issue(client, user, course)

        assert resp.status_code == 201
        assert resp.json()["course_name"] == course.title
        mine = client.get("/api/users/me/certificates", headers=_auth(user.id)).json()["items"]
        theirs = client.get("/api/users/me/certificates", headers=_auth(other.id)).json()["items"]
        assert [c["code"] for c in mine] == [resp.json()["code"]]
        assert theirs == []

    @pytest.mark.integration
    def test_refused_when_a_lesson_was_added_after_completion(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db, n_lessons=3)
        enrol(db, user, course)
        _complete(client, user, course, lessons)
        _add_lesson(db, lessons[0].chapter_id)

        assert _issue(client, user, course).status_code == 403

    @pytest.mark.integration
    def test_certificate_stays_valid_when_a_lesson_is_added(self, client, db):
        user = make_user(db)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        _complete(client, user, course, lessons)
        code = _issue(client, user, course).json()["code"]
        _add_lesson(db, lessons[0].chapter_id)

        again = _issue(client, user, course)

        assert (again.status_code, again.json()["code"]) == (201, code)
        assert client.get(f"/api/certificates/verify/{code}").json()["valid"] is True
        assert db.query(Certificate).count() == 1


class TestRevokedCertificate:
    @pytest.mark.integration
    def test_student_cannot_undo_a_revocation(self, client, db):
        user, admin = make_user(db), make_user(db, role=UserRole.ADMIN)
        course, lessons = make_course_with_lessons(db)
        enrol(db, user, course)
        _complete(client, user, course, lessons)
        cert = _issue(client, user, course).json()
        url = f"/api/admin/certificates/{cert['id']}/revoke"

        assert client.post(url, headers=_auth(user.id)).status_code == 403
        assert client.post(url, headers=_auth(admin.id, "admin")).status_code == 200
        resp = _issue(client, user, course)

        assert resp.status_code == 409
        assert resp.json()["error"]["code"] == "CERTIFICATE_REVOKED"
        assert "revoked" in resp.json()["error"]["message"]
        assert db.query(Certificate).count() == 1
        mine = client.get("/api/users/me/certificates", headers=_auth(user.id)).json()["items"]
        assert mine == []
        verified = client.get(f"/api/certificates/verify/{cert['code']}").json()
        assert (verified["valid"], verified["revoked"]) == (False, True)


# ---------------------------------------------------------------------------
# Repeated requests (issue #162)
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_generating_the_same_quiz_twice_works_and_generates_twice(client, db, memory_cache):
    """A cached retrieval has no evidence pack, so the second request used to
    fail with 422. dispatch is deliberately not mocked here."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._route", new_callable=AsyncMock, return_value=_RETRIEVE_RESULT
    ), patch(
        "app.services.quiz_generation.quiz_harness.run", new_callable=AsyncMock,
        return_value={"questions": _QUESTIONS, "trace": {"final_count": 1}},
    ) as harness:
        responses = [
            client.post(
                f"/api/courses/{course.id}/quizzes/generate",
                json={"query": "UTXO model basics"},
                headers=_auth(user.id),
            )
            for _ in range(2)
        ]

    assert [r.status_code for r in responses] == [201, 201]
    assert harness.await_count == 2
