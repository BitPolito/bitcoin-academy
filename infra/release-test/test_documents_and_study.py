"""Upload three documents and use the study page on them, with the real model."""
import re
import time
from dataclasses import dataclass

import httpx
import pytest

import documents
from stack import Browser, compose, wait_for


@dataclass
class Course:
    user: Browser
    id: str
    documents: dict[str, str]  # file type -> document id


@pytest.fixture(scope="module")
def course(tmp_path_factory, note) -> Course:
    folder = tmp_path_factory.mktemp("documents")
    files = {
        "pdf": documents.write_pdf(folder / "mining.pdf"),
        "pptx": documents.write_pptx(folder / "wallets.pptx"),
        "docx": documents.write_docx(folder / "lightning.docx"),
    }
    user = Browser.signed_up()
    course_id = user.create_course("Bitcoin basics")
    start = time.monotonic()
    ids = {kind: user.upload(course_id, path) for kind, path in files.items()}
    for kind, document in ids.items():
        user.wait_until_processed(document)
        note(f"{kind} processed after {time.monotonic() - start:.0f} s")
    return Course(user, course_id, ids)


@pytest.mark.parametrize("kind", ["pdf", "pptx", "docx"])
def test_a_document_is_ready_and_searchable(course, kind):
    detail = course.user.get(f"/documents/{course.documents[kind]}")

    assert (detail["status"], detail["error_message"]) == ("ready", None)
    assert detail["indexing_status"] == "indexed"
    assert detail["chunk_count"] > 0


@pytest.mark.parametrize(
    "kind, question, fact",
    [
        ("pdf", "How often is a new block found in the Lanterna network?", r"\b37\b"),
        ("pptx", "Where is the paper backup of the Cardo wallet kept?", r"\b58\b"),
        ("docx", "How many open channels does the Monviso node have?", r"\b83\b"),
    ],
)
def test_an_answer_streams_and_cites_the_right_document(course, note, kind, question, fact):
    answer = course.user.ask(course.id, "explain", question)
    note(f"explain ({kind}): first token {answer.first:.0f} s, end {answer.end:.0f} s")

    assert len(answer.pieces) > 5 and answer.end - answer.first > 1, "the answer came in one piece"
    assert re.search(fact, answer.text), answer.text
    assert answer.citations, f"no citations: {answer.text}"
    assert answer.citations[0]["doc_id"] == course.documents[kind]
    assert re.search(fact, answer.citations[0]["snippet"])


@pytest.mark.parametrize(
    "action, query",
    [
        ("derive", "Why does the time between two blocks stay close to ten minutes?"),
        ("compare", "Compare proof of work and payment channels"),
        ("quiz", "Difficulty adjustment"),
        ("oral", "Keys and addresses of a wallet"),
        ("summarize", "The Lightning Network"),
        ("open_questions", "Block reward"),
    ],
)
def test_a_study_action_ends_with_an_answer(course, note, action, query):
    answer = course.user.ask(course.id, action, query)
    note(f"{action}: first token {answer.first:.0f} s, end {answer.end:.0f} s")

    assert len(answer.pieces) > 5 and len(answer.text) > 100, answer.text
    assert answer.citations, f"no citations: {answer.text}"
    assert {c["doc_id"] for c in answer.citations} <= set(course.documents.values())


def test_the_model_stops_when_the_user_leaves(course, note):
    course.user.ask(course.id, "explain", "What does a miner do?", stop_at_first=True)
    left = time.monotonic()

    def cpu_seconds() -> float:
        usage = compose("exec", "-T", "qvac", "cat", "/sys/fs/cgroup/cpu.stat")
        return int(re.search(r"usage_usec (\d+)", usage)[1]) / 1e6

    def idle() -> bool:
        before = cpu_seconds()
        time.sleep(3)
        return cpu_seconds() - before < 1

    wait_for("the model stops", idle, minutes=0.5, every=0)
    note(f"model idle {time.monotonic() - left:.0f} s after the user left")


def test_the_original_file_opens(course):
    response = course.user.send("GET", f"/documents/{course.documents['pdf']}/file")

    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")


def test_a_visitor_without_a_session_reads_nothing(course):
    visitor = httpx.Client(base_url=str(course.user.http.base_url))

    assert visitor.get(f"/api/courses/{course.id}/documents").status_code == 401
