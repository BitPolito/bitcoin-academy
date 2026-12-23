"""Redis stops while people work, then every container restarts."""
import time

import httpx
import pytest

import documents
from stack import SITE, Browser, compose, health, wait_for

QUESTION = "How often is a new block found in the Lanterna network?"


@pytest.fixture(scope="module")
def user() -> Browser:
    return Browser.signed_up()


def _message(response: httpx.Response) -> str:
    """The text that the page shows for a failed request."""
    body = response.json()
    return body.get("detail") or body["error"]["message"]


def test_redis_stops_while_a_document_is_processed(user, tmp_path, note):
    course = user.create_course("Redis outage")
    long_pdf = documents.write_pdf(tmp_path / "long.pdf", copies=40)
    document = user.upload(course, long_pdf)
    # The status is "processing" from the upload on, also while the job waits in the queue.
    wait_for(
        "the start of the processing",
        lambda: user.get(f"/documents/{document}")["processing_stage"] == "parsing",
        minutes=2,
        every=0.2,
    )
    note(f"Redis stops at the stage {user.get(f'/documents/{document}')['processing_stage']}")
    compose("stop", "redis")
    try:
        assert health()["cache"] == "unreachable"
        assert httpx.get(f"{SITE}/login").status_code == 200

        start = time.monotonic()
        refused = user.send("GET", "/courses")
        assert refused.status_code == 503
        assert "temporarily unavailable" in _message(refused)

        other = Browser()
        other.email = user.email
        login = other.sign_in()
        note(f"without Redis: sign-in answers {login.status_code} {login.json()}")
        assert login.status_code in (200, 401)
        assert "CredentialsSignin" not in login.json()["url"], "the page blames the password"
        assert time.monotonic() - start < 20
        time.sleep(30)
    finally:
        compose("start", "redis")

    back = time.monotonic()
    wait_for("Redis is back", lambda: health().get("cache") == "redis", minutes=2)
    wait_for("the API is back", lambda: user.send("GET", "/courses").status_code == 200, minutes=2)
    note(f"API back {time.monotonic() - back:.0f} s after Redis")

    detail = user.wait_until_processed(document, minutes=30)
    note(f"document {detail['status']} {time.monotonic() - back:.0f} s after Redis: {detail['error_message']}")
    if detail["status"] == "error":
        assert detail["error_message"]
        user.post(f"/documents/{document}/retry")
        detail = user.wait_until_processed(document, minutes=30)
    assert (detail["status"], detail["indexing_status"]) == ("ready", "indexed")


def test_accounts_documents_and_answers_survive_a_restart(user, tmp_path, note):
    # Not the course of the outage: its document may be processed once more, which drops the answers.
    course = user.create_course("Restart")
    pdf = documents.write_pdf(tmp_path / "mining.pdf")
    document = user.upload(course, pdf)
    assert user.wait_until_processed(document)["status"] == "ready"
    before = user.ask(course, "explain", QUESTION)

    start = time.monotonic()
    compose("restart")
    wait_for("the stack", lambda: health().get("status") == "healthy", minutes=20)
    note(f"stack healthy {time.monotonic() - start:.0f} s after the restart")

    # The open page still works, and the user can sign in again.
    assert user.get("/auth/me")["email"] == user.email
    assert user.sign_in().status_code == 200
    assert user.get(f"/documents/{document}")["status"] == "ready"
    assert user.send("GET", f"/documents/{document}/file").content == pdf.read_bytes()
    after = user.ask(course, "explain", QUESTION)
    assert (after.text, after.citations) == (before.text, before.citations)
    assert after.end < 10, "the stored answer was lost and written again"

    # The search still finds the old documents, and the worker takes new ones.
    found = user.ask(course, "retrieve", "What happens to the difficulty every 2016 blocks?")
    assert found.citations
    new = user.upload(course, documents.write_docx(tmp_path / "lightning.docx"))
    assert user.wait_until_processed(new)["status"] == "ready"
