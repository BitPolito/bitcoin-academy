"""Integration tests for the documents upload and management API.

POST /api/courses/{course_id}/documents — upload a file, trigger pipeline
GET  /api/courses/{course_id}/documents — list documents
GET  /api/documents/{id}/status         — polling status
GET  /api/documents/{id}                — detail
GET  /api/documents/{id}/preview        — preview
DELETE /api/documents/{id}              — soft-delete

The pipeline background task is patched so tests remain fast and deterministic.
Real file bytes from docs/src/ are used for the upload payload.
"""
import io
import json
import zipfile
import zlib
from pathlib import Path
from unittest.mock import patch

import pytest

from app.api import documents_api
from app.core.config import create_access_token
from app.db.models import ChunkParent, CourseDocument, DocumentStatus, UserRole
from app.workers import pipeline
from tests.conftest import make_course_with_lessons, make_user

_REPO_ROOT = Path(__file__).resolve().parents[4]
_DOCS = _REPO_ROOT / "docs" / "src"
PDF_PATH = _DOCS / "bitcoin_technical_document.pdf"
PPTX_PATH = _DOCS / "bitcoin_creative_commons_en.pptx"


def _auth(user_id: str, role: str = "student") -> dict:
    token = create_access_token(user_id, "u@test.com", role)
    return {"Authorization": f"Bearer {token}"}


def _skip_if_missing(path: Path):
    if not path.exists():
        pytest.skip(f"Fixture not found: {path}")


@pytest.fixture
def auth_headers(db) -> dict:
    """Document writes are instructor/admin only; reads accept any authenticated user."""
    return _auth(make_user(db, UserRole.INSTRUCTOR).id, "instructor")


@pytest.fixture
def uploads(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "uploads"
    folder.mkdir()
    monkeypatch.setattr(documents_api, "UPLOADS_DIR", folder)
    return folder


def _upload(client, headers, course_id: str, filename: str = "a.pdf", content_type="application/pdf"):
    """Send the file name byte for byte: a test client would escape it."""
    body = (
        f'--b\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n%PDF-1.4 content\r\n--b--\r\n"
    ).encode()
    with patch("app.workers.pipeline.run"):
        return client.post(
            f"/api/courses/{course_id}/documents",
            content=body,
            headers={**headers, "Content-Type": "multipart/form-data; boundary=b"},
        )


def _office_file(folder: str) -> bytes:
    """The least that makes a file a Word ("word") or PowerPoint ("ppt") document."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{folder}/main.xml", "<x/>")
    return buffer.getvalue()


_CONTENT = {
    "pdf": b"%PDF-1.4 content",
    "docx": _office_file("word"),
    "pptx": _office_file("ppt"),
    "md": b"# Title\n\nBody text.",
    "txt": b"Body text.",
}


# ---------------------------------------------------------------------------
# List documents — no auth required per router definition
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_list_documents_empty_course(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    resp = client.get(f"/api/courses/{course.id}/documents", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json() == {"items": [], "next_cursor": None, "has_more": False}


@pytest.mark.integration
def test_list_documents_unknown_course_returns_empty(client, db, auth_headers):
    resp = client.get("/api/courses/nonexistent-course-id/documents", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json() == {"items": [], "next_cursor": None, "has_more": False}


# ---------------------------------------------------------------------------
# Upload — POST /api/courses/{course_id}/documents
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_upload_pdf_returns_201(client, db, auth_headers):
    _skip_if_missing(PDF_PATH)
    course, _ = make_course_with_lessons(db)

    with patch("app.workers.pipeline.run") as mock_run:
        mock_run.return_value = None
        resp = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": ("bitcoin_technical_document.pdf", PDF_PATH.read_bytes(), "application/pdf")},
        )

    assert resp.status_code == 201
    data = resp.json()
    assert data["filename"] == "bitcoin_technical_document.pdf"
    assert "id" in data


@pytest.mark.integration
def test_upload_pptx_returns_201(client, db, auth_headers):
    _skip_if_missing(PPTX_PATH)
    course, _ = make_course_with_lessons(db)

    with patch("app.workers.pipeline.run") as mock_run:
        mock_run.return_value = None
        resp = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": (
                "bitcoin_creative_commons_en.pptx",
                PPTX_PATH.read_bytes(),
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            )},
        )

    assert resp.status_code == 201
    data = resp.json()
    assert data["filename"] == "bitcoin_creative_commons_en.pptx"


@pytest.mark.integration
def test_upload_creates_document_record(client, db, auth_headers):
    _skip_if_missing(PDF_PATH)
    course, _ = make_course_with_lessons(db)

    with patch("app.workers.pipeline.run"):
        resp = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": ("test.pdf", PDF_PATH.read_bytes(), "application/pdf")},
        )

    doc_id = resp.json()["id"]

    list_resp = client.get(f"/api/courses/{course.id}/documents", headers=auth_headers)
    assert list_resp.status_code == 200
    ids = [d["id"] for d in list_resp.json()["items"]]
    assert doc_id in ids


@pytest.mark.integration
def test_upload_triggers_pipeline_background_task(client, db, auth_headers):
    _skip_if_missing(PDF_PATH)
    course, _ = make_course_with_lessons(db)

    with patch("app.workers.pipeline.run") as mock_run:
        mock_run.return_value = None
        resp = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": ("test.pdf", PDF_PATH.read_bytes(), "application/pdf")},
        )

    assert resp.status_code == 201
    # TestClient runs background tasks synchronously
    assert mock_run.called
    call_kwargs = mock_run.call_args[1] if mock_run.call_args[1] else {}
    call_args = mock_run.call_args[0] if mock_run.call_args[0] else ()
    # Either positional or keyword — just verify doc_id and course_id are present
    all_args = {**{str(i): v for i, v in enumerate(call_args)}, **call_kwargs}
    assert course.id in str(all_args)


@pytest.mark.integration
def test_upload_tiny_file(client, db, auth_headers):
    """Upload a minimal valid payload (in-memory bytes, not a real file)."""
    course, _ = make_course_with_lessons(db)
    fake_content = b"%PDF-1.4 fake pdf content"

    with patch("app.workers.pipeline.run"):
        resp = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": ("tiny.pdf", io.BytesIO(fake_content), "application/pdf")},
        )

    assert resp.status_code == 201
    assert resp.json()["filename"] == "tiny.pdf"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("filename", "content_type", "stored_mime"),
    [
        ("notes.md", "text/markdown", "text/markdown"),
        ("notes.md", "application/octet-stream", "text/markdown"),
        ("notes.txt", "text/plain", "text/plain"),
        ("notes.txt", "application/octet-stream", "text/plain"),
        # The extension picks the parser, so it also decides the served type.
        ("notes.md", "application/pdf", "text/markdown"),
        ("slides.pdf", "text/plain", "application/pdf"),
        (
            "notes.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
    ],
)
def test_upload_accepts_text_and_docx(client, db, auth_headers, filename, content_type, stored_mime):
    course, _ = make_course_with_lessons(db)

    with patch("app.workers.pipeline.run"):
        resp = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": (filename, _CONTENT[filename.rsplit(".")[-1]], content_type)},
        )

    assert resp.status_code == 201
    assert resp.json()["mime_type"] == stored_mime


@pytest.mark.integration
@pytest.mark.parametrize(
    ("filename", "content_type"),
    [
        ("image.png", "image/png"),
        ("slides.pdf", "application/octet-stream"),
        ("notes.pdf.exe", "application/pdf"),
        ("notes.md", "image/png"),
    ],
)
def test_upload_rejects_unsupported_formats_with_415(client, db, auth_headers, filename, content_type):
    course, _ = make_course_with_lessons(db)

    with patch("app.workers.pipeline.run") as mock_run:
        resp = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": (filename, b"data", content_type)},
        )

    assert resp.status_code == 415
    assert "MD, TXT" in resp.json()["error"]["message"]
    mock_run.assert_not_called()


@pytest.mark.integration
@pytest.mark.parametrize("extension", list(_CONTENT))
@pytest.mark.parametrize("content", [
    *(pytest.param(content, id=f"content of {name}") for name, content in _CONTENT.items()),
    pytest.param(b"\r\n%PDF-1.4 content", id="pdf after a blank line"),
    pytest.param("caff\u00e8".encode(), id="accented text"),
    pytest.param("caff\u00e8".encode("utf-16"), id="utf-16 text"),
    pytest.param(_CONTENT["docx"][:20], id="cut docx"),
    pytest.param(b"\x89PNG\r\n\x1a\n\0\0", id="image"),
])
def test_upload_accepts_only_content_that_fits_the_extension(
    client, db, auth_headers, uploads, request, extension, content
):
    """The parser would fail on it later, after the upload looked fine."""
    course, _ = make_course_with_lessons(db)
    case = request.node.callspec.id
    fits = {
        "pdf": ("content of pdf", "pdf after a blank line"),
        "docx": ("content of docx",),
        "pptx": ("content of pptx",),
    }.get(extension, ("content of md", "content of txt", "accented text"))

    with patch("app.workers.pipeline.run") as run:
        response = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": (f"a.{extension}", content, documents_api._MIME_BY_EXT[f".{extension}"])},
        )

    accepted = case.startswith(tuple(fits))
    assert response.status_code == (201 if accepted else 415)
    assert run.called is accepted
    assert db.query(CourseDocument).count() == accepted
    if not accepted:
        assert extension.upper() in response.json()["error"]["message"]


@pytest.mark.integration
@pytest.mark.parametrize("extension", list(_CONTENT))
@pytest.mark.parametrize("content", [b"", b" \r\n\t"])
def test_upload_refuses_an_empty_file(client, db, auth_headers, uploads, extension, content):
    course, _ = make_course_with_lessons(db)

    response = client.post(
        f"/api/courses/{course.id}/documents",
        headers=auth_headers,
        files={"file": (f"a.{extension}", content, documents_api._MIME_BY_EXT[f".{extension}"])},
    )

    assert response.status_code == 422
    assert "empty" in response.json()["error"]["message"]
    assert db.query(CourseDocument).count() == 0


@pytest.mark.integration
@pytest.mark.parametrize("course_id", ["%2e%2e", "no-such-course"])
def test_upload_to_an_unknown_course_stores_nothing(client, db, auth_headers, uploads, course_id):
    """The id is a folder name: ".." would write outside the uploads folder."""
    resp = _upload(client, auth_headers, course_id)

    assert resp.status_code == 404
    assert db.query(CourseDocument).count() == 0
    assert [p for p in uploads.parent.rglob("*") if p.is_file()] == []


@pytest.mark.integration
def test_upload_over_the_size_limit_is_refused(client, db, auth_headers, uploads, monkeypatch):
    monkeypatch.setattr(documents_api, "_MAX_UPLOAD_BYTES", 6)
    course, _ = make_course_with_lessons(db)

    assert _upload(client, auth_headers, course.id).status_code == 413
    assert db.query(CourseDocument).count() == 0


@pytest.mark.integration
def test_upload_leaves_no_record_when_the_file_cannot_be_saved(client, db, auth_headers, uploads):
    """A record without its file would stay "processing" forever."""
    course, _ = make_course_with_lessons(db)
    with patch.object(Path, "write_bytes", side_effect=OSError("disk full")):
        resp = _upload(client, auth_headers, course.id)

    assert resp.status_code == 500
    assert db.query(CourseDocument).count() == 0

@pytest.mark.integration
@pytest.mark.parametrize("sent,stored", [
    ("../../../evil.pdf", "evil.pdf"),
    ("..\\..\\evil.pdf", "evil.pdf"),
    ("/etc/evil.pdf", "evil.pdf"),
    ("nul\x00byte.pdf", "nulbyte.pdf"),
    ("perche\u0301.pdf", "perche\u0301.pdf"),  # an accent as macOS writes it
    ("lezione – 1.pdf", "lezione – 1.pdf"),
])
def test_uploaded_file_name_is_made_safe_and_can_be_downloaded(
    client, db, auth_headers, uploads, sent, stored
):
    course, _ = make_course_with_lessons(db)

    resp = _upload(client, auth_headers, course.id, sent)

    assert resp.status_code == 201, resp.text
    doc = resp.json()
    assert doc["filename"] == stored
    files = [p for p in uploads.parent.rglob("*") if p.is_file()]
    assert files == [uploads / course.id / f"{doc['id']}_{stored}"]
    download = client.get(f"/api/documents/{doc['id']}/file", headers=auth_headers)
    assert download.status_code == 200
    assert download.content == b"%PDF-1.4 content"
    assert download.headers["content-disposition"].startswith("inline;")


@pytest.mark.integration
def test_upload_with_a_name_too_long_to_store_is_refused(client, db, auth_headers, uploads):
    course, _ = make_course_with_lessons(db)
    resp = _upload(client, auth_headers, course.id, "è" * 110 + ".pdf")
    assert resp.status_code == 422
    assert "name" in resp.json()["error"]["message"]

# ---------------------------------------------------------------------------
# Status endpoint
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_get_document_status_after_upload(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)

    with patch("app.workers.pipeline.run"):
        upload_resp = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": ("test.pdf", b"%PDF fake", "application/pdf")},
        )

    doc_id = upload_resp.json()["id"]
    status_resp = client.get(f"/api/documents/{doc_id}/status", headers=auth_headers)
    assert status_resp.status_code == 200
    data = status_resp.json()
    assert "status" in data
    assert "id" in data


@pytest.mark.integration
def test_get_document_status_unknown_id_returns_404(client, db, auth_headers):
    resp = client.get("/api/documents/nonexistent-doc-id/status", headers=auth_headers)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Document detail
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_get_document_detail_after_upload(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)

    with patch("app.workers.pipeline.run"):
        upload_resp = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": ("test.pdf", b"%PDF fake", "application/pdf")},
        )

    doc_id = upload_resp.json()["id"]
    detail_resp = client.get(f"/api/documents/{doc_id}", headers=auth_headers)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["id"] == doc_id


@pytest.mark.integration
def test_get_document_detail_unknown_returns_404(client, db, auth_headers):
    resp = client.get("/api/documents/does-not-exist", headers=auth_headers)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_delete_document(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)

    with patch("app.workers.pipeline.run"):
        upload_resp = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": ("test.pdf", b"%PDF fake", "application/pdf")},
        )

    doc_id = upload_resp.json()["id"]
    del_resp = client.delete(f"/api/documents/{doc_id}", headers=auth_headers)
    assert del_resp.status_code == 200

    # Should now be absent from list
    list_resp = client.get(f"/api/courses/{course.id}/documents", headers=auth_headers)
    ids = [d["id"] for d in list_resp.json()["items"]]
    assert doc_id not in ids


@pytest.mark.integration
def test_delete_nonexistent_returns_404(client, db, auth_headers):
    resp = client.delete("/api/documents/nonexistent-id", headers=auth_headers)
    assert resp.status_code == 404


@pytest.mark.integration
def test_pdf_preview_shows_the_cited_page(client, db, auth_headers):
    """A citation can point past the sample, which holds only the first five chunks."""
    course, _ = make_course_with_lessons(db)
    sample = [{"text": "Introduction", "label": "p. 1", "section": ""}]
    db.add(CourseDocument(
        id="book", course_id=course.id, filename="Book.PDF", size=1,
        status=DocumentStatus.READY, extracted_text_preview="Introduction",
        sample_chunks_json=json.dumps(sample),
    ))
    for page, text in [(1, "Introduction"), (40, "Mining rewards")]:
        db.add(ChunkParent(
            id=f"book_{page}", doc_id="book", course_id=course.id, text=text,
            citation_label=f"p. {page}", citation_page=page, citation_section="",
        ))
    db.commit()

    def preview(query: str) -> dict:
        response = client.get(f"/api/documents/book/preview{query}", headers=auth_headers)
        assert response.status_code == 200
        return response.json()

    assert preview("")["sample_chunks"] == sample
    assert preview("?page=40")["sample_chunks"] == [
        {"text": "Mining rewards", "label": "p. 40", "section": ""}
    ]
    empty = preview("?page=41")
    assert empty["sample_chunks"] == []
    # The text preview is the start of the document, not of the cited page.
    assert empty["extracted_text_preview"] is None


def _wrong_offset(archive: bytes) -> bytes:
    """The position of the first part becomes negative."""
    record = archive.rindex(b"PK\5\6") + 16
    offset = int.from_bytes(archive[record:record + 4], "little") + 10
    return archive[:record] + offset.to_bytes(4, "little") + archive[record + 4:]


def _office_file_with(part: str, content: bytes, declared: int | None = None) -> bytes:
    """A Word document with one more part, which can declare a smaller size than its own."""
    buffer = io.BytesIO(_office_file("word"))
    with zipfile.ZipFile(buffer, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(part, content)
        if declared is not None:
            info = archive.getinfo(part)
            info.file_size, info.CRC = declared, zlib.crc32(content[:declared])
    return buffer.getvalue()


_XML_LIMIT = pipeline.MAX_OFFICE_XML_BYTES
_TOTAL_LIMIT = pipeline.MAX_OFFICE_BYTES


@pytest.mark.integration
@pytest.mark.parametrize(("content", "status"), [
    pytest.param(lambda: _office_file_with("word/a.xml", b"<x>".ljust(_XML_LIMIT // 2)), 201, id="long text"),
    pytest.param(lambda: _office_file_with("word/a.xml", b"<x>".ljust(_XML_LIMIT)), 413, id="too much text"),
    pytest.param(lambda: _office_file_with("word/a.xml", b"<x>".rjust(_XML_LIMIT)), 413, id="indented text"),
    pytest.param(
        lambda: _office_file_with("word/media/a.png", "<x>".encode("utf-16").ljust(_XML_LIMIT)), 413,
        id="text with the name of an image",
    ),
    pytest.param(lambda: _office_file_with("word/media/a.bmp", b"BM".ljust(_XML_LIMIT)), 201, id="large image"),
    pytest.param(lambda: _office_file_with("word/media/a.bmp", b"BM".ljust(_TOTAL_LIMIT)), 413, id="huge image"),
    pytest.param(
        lambda: _office_file_with("word/a.xml", b"<x>".ljust(_XML_LIMIT), declared=3), 415,
        id="declared size is not the real one",
    ),
    pytest.param(lambda: _office_file_with("word/a.xml", b"<x/>").replace(b"<x/>", b"<y/>", 1), 415, id="damaged part"),
    pytest.param(lambda: _wrong_offset(_office_file_with("word/a.xml", b"<x/>")), 415, id="damaged directory"),
])
def test_upload_limits_the_unpacked_size_of_office_files(client, db, auth_headers, uploads, content, status):
    course, _ = make_course_with_lessons(db)

    with patch("app.workers.pipeline.run") as run:
        response = client.post(
            f"/api/courses/{course.id}/documents",
            headers=auth_headers,
            files={"file": ("a.docx", content(), documents_api._MIME_BY_EXT[".docx"])},
        )

    assert response.status_code == status
    assert run.called is (status == 201)
