"""A teacher builds a course with the real model, a student completes it and gets a certificate."""
import time
from typing import Any

import httpx
import pytest

import documents
from stack import SITE, Browser, wait_for


@pytest.fixture(scope="module")
def teacher() -> Browser:
    return Browser.signed_up()


@pytest.fixture(scope="module")
def student() -> Browser:
    return Browser.signed_up()


@pytest.fixture(scope="module")
def course(teacher, tmp_path_factory) -> str:
    course_id = teacher.create_course("Bitcoin mining")
    pdf = documents.write_pdf(tmp_path_factory.mktemp("documents") / "mining.pdf")
    assert teacher.wait_until_processed(teacher.upload(course_id, pdf))["status"] == "ready"
    return course_id


def _wait_for_run(teacher: Browser, run_id: str, minutes: float) -> float:
    """Follow a generation as the review page does. Returns how many seconds it took."""
    start = time.monotonic()

    def ended() -> dict[str, Any] | None:
        run = teacher.get(f"/generation-runs/{run_id}")
        return run if run["status"] in ("done", "error") else None

    run = wait_for("the generation", ended, minutes, every=10)
    assert run["status"] == "done", run
    return time.monotonic() - start


@pytest.fixture(scope="module")
def outline(teacher, course, note) -> list[dict[str, Any]]:
    run = teacher.post(f"/courses/{course}/outline/generate", {"confirm_human_overwrite": False})
    note(f"outline: {_wait_for_run(teacher, run['run_id'], 60):.0f} s")
    return teacher.get(f"/courses/{course}/outline")["chapters"]


@pytest.fixture(scope="module")
def lesson(teacher, course, outline, note) -> dict[str, Any]:
    """The first lesson, written by the model. The teacher deletes the others, or it takes hours."""
    first_chapter, *other_chapters = outline
    first_lesson, *other_lessons = first_chapter["lessons"]
    for chapter in other_chapters:
        body = {"action": "delete_chapter", "chapter_id": chapter["id"], "delete_lessons": True}
        teacher.post(f"/courses/{course}/outline/actions", body)
    for other in other_lessons:
        body = {"action": "delete_lesson", "lesson_id": other["id"]}
        teacher.post(f"/courses/{course}/outline/actions", body)

    run = teacher.post(f"/courses/{course}/content/generate", {})
    assert run["draft_lessons"] == 1
    note(f"one lesson with its quiz: {_wait_for_run(teacher, run['run_id'], 240):.0f} s")
    return teacher.get(f"/lessons/{first_lesson['id']}/content")


@pytest.fixture(scope="module")
def published(teacher, course, lesson, note) -> str:
    note(f"lesson status {lesson['status']}, review issues: {lesson['review_issues']}")
    if lesson["status"] == "needs_review":
        teacher.post(f"/lessons/{lesson['id']}/approve")
    result = teacher.post(f"/courses/{course}/publish")
    assert (result["published_chapters"], result["published_lessons"]) == (1, 1)
    return lesson["id"]


def test_the_outline_has_titled_chapters_and_lessons(outline):
    assert outline
    for chapter in outline:
        assert chapter["title"].strip() and chapter["lessons"]
        assert all(ls["title"].strip() and ls["source_refs"] for ls in chapter["lessons"])


def test_the_lesson_has_text(lesson):
    assert len(lesson["content"]) > 300


def test_the_quiz_is_valid(lesson):
    questions = lesson["quiz"]["questions"]

    assert questions
    for question in questions:
        labels = [option["label"].strip() for option in question["options"]]
        assert question["prompt"].strip()
        assert len(labels) >= 2 and all(labels) and len(set(labels)) == len(labels)


def test_a_student_reads_the_course_only_after_joining_with_its_link(
    teacher, student, course, published
):
    assert student.send("GET", f"/courses/{course}/lessons").status_code == 404
    link = teacher.send("PATCH", f"/courses/{course}/enrolment", json={"access": "link"}).json()

    student.post(f"/join/{link['join_code']}")

    assert published in [lesson["id"] for lesson in student.get(f"/courses/{course}/lessons")]


def test_a_student_passes_the_quiz_at_the_second_attempt(student, published):
    quiz = student.get(f"/lessons/{published}/quiz")
    first_options = {q["id"]: q["options"][0]["id"] for q in quiz["questions"]}

    corrections = student.post(f"/quizzes/{quiz['id']}/attempts", {"answers": first_options})
    right = {c["question_id"]: c["correct_option_id"] for c in corrections["corrections"]}
    result = student.post(f"/quizzes/{quiz['id']}/attempts", {"answers": right})

    assert result["passed"] and result["score_pct"] == 100
    assert len(student.get("/users/me/quiz-attempts")) == 2


def test_a_student_completes_the_course_and_gets_a_certificate(student, course, published):
    lessons = student.get(f"/courses/{course}/lessons")
    assert [str(ls["id"]) for ls in lessons] == [published] and lessons[0]["content"]
    assert student.send("POST", f"/courses/{course}/certificates/issue").status_code == 403

    update = {"lesson_id": published, "course_id": course, "status": "completed"}
    assert student.post("/progress/update", update)["course_progress"]["percent"] == 100
    certificate = student.post(f"/courses/{course}/certificates/issue")

    # Anyone can verify it, without an account.
    answer = httpx.get(SITE + certificate["verify_url"]).json()
    assert answer["valid"] and answer["course_name"] == "Bitcoin mining"
    assert not httpx.get(f"{SITE}/api/certificates/verify/0000000000000000").json()["valid"]
