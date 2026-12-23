"""The request size limit must hold whether or not the client declares a size.

FastAPI reads the body before it runs the login dependency, so without a limit
here an anonymous client can fill the disk with one upload.
"""
import pytest

from app.db.models import UserRole
from app.middleware.security import MaxBodySizeMiddleware
from tests.conftest import make_user
from tests.integration.test_documents_api import _auth

LIMIT = 200_000
CHUNK = b"x" * 10_000
MULTIPART_HEAD = (
    b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n'
    b"Content-Type: application/pdf\r\n\r\n"
)
UPLOAD_URL = "/api/courses/any/documents"


@pytest.fixture(autouse=True)
def small_limit(monkeypatch):
    monkeypatch.setattr(MaxBodySizeMiddleware, "_MAX_BODY_BYTES", LIMIT)


def _oversized_upload():
    """A multipart body with no declared size, ten times over the limit."""
    yield MULTIPART_HEAD
    for _ in range(10 * LIMIT // len(CHUNK)):
        yield CHUNK
    yield b"\r\n--b--\r\n"


@pytest.mark.parametrize("logged_in", [False, True])
def test_upload_without_a_declared_size_is_cut_at_the_limit(client, db, logged_in):
    headers = {"Content-Type": "multipart/form-data; boundary=b"}
    if logged_in:
        headers |= _auth(make_user(db, UserRole.INSTRUCTOR).id, "instructor")

    response = client.post(UPLOAD_URL, content=_oversized_upload(), headers=headers)

    assert response.status_code == 413
    assert response.headers["x-content-type-options"] == "nosniff"


def test_json_body_without_a_declared_size_is_cut_at_the_limit(client):
    response = client.post(
        "/api/auth/login",
        content=(CHUNK for _ in range(100)),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_declared_oversized_body_is_refused(client):
    response = client.post("/api/auth/login", content=b"x" * (LIMIT + 1))
    assert response.status_code == 413


def test_body_without_a_declared_size_under_the_limit_is_accepted(client):
    """Reaching the login check proves the whole form was read."""
    body = [MULTIPART_HEAD, CHUNK, b"\r\n--b--\r\n"]
    response = client.post(
        UPLOAD_URL, content=iter(body),
        headers={"Content-Type": "multipart/form-data; boundary=b"},
    )
    assert response.status_code == 401
