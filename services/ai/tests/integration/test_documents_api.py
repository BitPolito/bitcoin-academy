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
import time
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
    """Instructors can read and change the documents of every course."""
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
def test_list_documents_unknown_course_returns_404(client, db, auth_headers):
    resp = client.get("/api/courses/nonexistent-course-id/documents", headers=auth_headers)
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"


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


def _handbook(db, tmp_path, monkeypatch, course_id: str, doc_id: str, pages: list[dict], name="long.docx"):
    """A document stored as the pipeline leaves it: passages in the DB, cited parts in a file."""
    monkeypatch.setattr(pipeline, "QVAC_INGEST_DIR", tmp_path)
    parents, children, _ = pipeline.build_parent_child_chunks(pages, doc_id)
    pipeline._write_jsonl(children, doc_id)
    sample = [{"text": c["text"][:300], "label": "p. 1", "section": c["citation_section"]} for c in children[:5]]
    db.add(CourseDocument(
        id=doc_id, course_id=course_id, filename=name, size=1, status=DocumentStatus.READY,
        extracted_text_preview=pages[0]["text"][:500], sample_chunks_json=json.dumps(sample),
    ))
    pipeline._save_parents_to_db(parents, course_id, db)
    return parents, children


def _sections(count: int, sentences: int = 20) -> list[dict]:
    text = "\n\n".join(
        f"## Section {i}\n\n" + "\n\n".join(
            f"Sentence {j} of section {i} explains how wallets choose the outputs they spend." for j in range(sentences)
        )
        for i in range(count)
    )
    return [{"page": 1, "text": text}]


@pytest.mark.integration
def test_the_whole_text_of_a_document_can_be_read(client, db, auth_headers, tmp_path, monkeypatch):
    course, _ = make_course_with_lessons(db)
    pages = _sections(120)
    _handbook(db, tmp_path, monkeypatch, course.id, "long", pages)

    read, position = [], 0
    while True:
        body = client.get(f"/api/documents/long/preview?position={position}", headers=auth_headers).json()
        assert body["first_passage"] == position
        read += [chunk["text"] for chunk in body["sample_chunks"]]
        position = len(read)
        if position == body["passage_count"]:
            break
    assert "\n\n".join(read) == pages[0]["text"]
    # A Word file has no pages, so no passage claims to be on page 1.
    assert {chunk["label"] for chunk in body["sample_chunks"]} == {None}
    # The outline names every section, also those of the passages that were not sent.
    assert body["outline"] == [{"title": f"Section {i}", "position": i} for i in range(120)]


@pytest.mark.integration
def test_passages_keep_their_order_after_the_ten_thousandth(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    db.add(CourseDocument(id="d", course_id=course.id, filename="a.txt", size=1, status=DocumentStatus.READY))
    for number in (10000, 9999, 2):
        db.add(ChunkParent(id=f"d_p{number:04d}", doc_id="d", course_id=course.id, text=str(number)))
    db.commit()

    body = client.get("/api/documents/d/preview?position=0", headers=auth_headers).json()
    assert [chunk["text"] for chunk in body["sample_chunks"]] == ["2", "9999", "10000"]


@pytest.mark.integration
def test_a_citation_opens_its_own_part_of_the_document(client, db, auth_headers, tmp_path, monkeypatch):
    course, _ = make_course_with_lessons(db)
    _, children = _handbook(db, tmp_path, monkeypatch, course.id, "long", _sections(60, sentences=40))

    def cited(chunk: str) -> tuple[int, list[dict]]:
        response = client.get(f"/api/documents/long/preview?chunk={chunk}", headers=auth_headers)
        assert response.status_code == 200
        body = response.json()
        return body["first_passage"], [c for c in body["sample_chunks"] if "cited_text" in c]

    # Two parts of the same passage, after the first group of passages.
    in_section = [c for c in children if c["citation_section"] == "Section 55"]
    assert len(in_section) >= 2
    for child in in_section[0], in_section[-1]:
        first, chunks = cited(child["id"])
        assert first == 50
        assert [c["section"] for c in chunks] == ["Section 55"]
        assert chunks[0]["cited_text"].split() == child["text"].split()
        assert chunks[0]["cited_text"] in chunks[0]["text"]

    # A lesson source names the whole passage. Without the file of the parts, so does a citation.
    first, chunks = cited("long_p0055")
    assert first == 50 and chunks[0]["cited_text"] == chunks[0]["text"]
    (tmp_path / "long_contingency.jsonl").unlink()
    assert cited(in_section[0]["id"]) == (first, chunks)


def _one_passage(db, tmp_path, monkeypatch, course_id: str, text: str, cited: str, name="block.txt") -> None:
    """A document of one passage, "block_p0000", and one cited part of it, "block_p0000_c0000"."""
    monkeypatch.setattr(pipeline, "QVAC_INGEST_DIR", tmp_path)
    pipeline._write_jsonl([{"id": "block_p0000_c0000", "text": cited}], "block")
    db.add(CourseDocument(id="block", course_id=course_id, filename=name, size=1, status=DocumentStatus.READY))
    db.add(ChunkParent(id="block_p0000", doc_id="block", course_id=course_id, text=text, citation_page=7))
    db.commit()


def _marked(client, headers, query="chunk=block_p0000_c0000") -> str:
    """The cited text, joined from the pieces of the passage and checked against its position."""
    body = client.get(f"/api/documents/block/preview?{query}", headers=headers).json()
    marked = [chunk for chunk in body["sample_chunks"] if "cited_text" in chunk]
    for chunk in marked:
        units = chunk["text"].encode("utf-16-le")[chunk["cited_at"] * 2:]
        assert units.decode("utf-16-le").startswith(chunk["cited_text"])
    return "".join(chunk["cited_text"] for chunk in marked)


@pytest.mark.integration
def test_a_passage_without_sentences_is_read_in_pieces(client, db, auth_headers, tmp_path, monkeypatch):
    """A CSV-like file is one passage, however long it is."""
    course, _ = make_course_with_lessons(db)
    text = "\n".join(f"{i},wallet {i},\N{ROCKET},{i * 7}" for i in range(60000))
    # A long part that starts in one piece and ends in a later one.
    cited = text[text.index("50000,wallet"):text.index("50900,wallet")].strip()
    _one_passage(db, tmp_path, monkeypatch, course.id, text, cited)

    read, position = [], 0
    while True:
        response = client.get(f"/api/documents/block/preview?position={position}", headers=auth_headers)
        assert len(response.json()["sample_chunks"]) <= 50
        assert max(len(chunk["text"]) for chunk in response.json()["sample_chunks"]) < 11000
        read += [chunk["text"] for chunk in response.json()["sample_chunks"]]
        position = len(read)
        if position == response.json()["passage_count"]:
            break
    assert len(read) > 100
    assert "".join(read) == text
    assert all(piece[0].isspace() for piece in read[1:])  # no word is split

    assert _marked(client, auth_headers) == cited
    # After the end, the last group.
    body = client.get("/api/documents/block/preview?position=2147483647", headers=auth_headers).json()
    assert body["sample_chunks"][-1]["text"] == read[-1]


@pytest.mark.integration
def test_a_citation_in_a_large_repeated_text_is_found_quickly(client, db, auth_headers, tmp_path, monkeypatch):
    course, _ = make_course_with_lessons(db)
    cited = "la " * 350 + "end"
    _one_passage(db, tmp_path, monkeypatch, course.id, "la " * 1_000_000 + "end", cited)
    started = time.perf_counter()
    marked = _marked(client, auth_headers)
    assert time.perf_counter() - started < 5
    assert marked == cited


@pytest.mark.integration
@pytest.mark.parametrize("cited", [
    pytest.param("**Fees** (see [1]) are | a + b |\nper $x^2$ byte.", id="Markdown marks"),
    pytest.param("This part is about fees.\n\n**Fees** (see [1]) are | a + b | per $x^2$ byte.", id="added context"),
])
def test_a_citation_marks_its_words(client, db, auth_headers, tmp_path, monkeypatch, cited):
    course, _ = make_course_with_lessons(db)
    words = "**Fees** (see [1])\n\nare | a + b | per $x^2$ byte."
    _one_passage(db, tmp_path, monkeypatch, course.id, f"\N{ROCKET} Before. {words} After.", cited)
    assert _marked(client, auth_headers) == words


@pytest.mark.integration
@pytest.mark.parametrize(("name", "label"), [("book.pdf", "p. 7"), ("deck.pptx", "Slide 7")])
def test_a_page_with_a_citation_marks_it_and_a_position_names_the_page(
    client, db, auth_headers, tmp_path, monkeypatch, name, label
):
    course, _ = make_course_with_lessons(db)
    _one_passage(db, tmp_path, monkeypatch, course.id, "Before. The cited words. After.", "The cited words.", name)
    db.add(ChunkParent(id="block_p0001", doc_id="block", course_id=course.id, text="Next page.", citation_page=8))
    db.commit()

    assert _marked(client, auth_headers, "page=7&chunk=block_p0000_c0000&position=0") == "The cited words."
    assert _marked(client, auth_headers, "page=8&chunk=block_p0000_c0000&position=0") == ""
    body = client.get("/api/documents/block/preview?page=7&chunk=block_p0000_c0000", headers=auth_headers).json()
    assert [chunk["label"] for chunk in body["sample_chunks"]] == [label]
    body = client.get("/api/documents/block/preview?position=0", headers=auth_headers).json()
    assert [chunk["label"] for chunk in body["sample_chunks"]] == [label, label.replace("7", "8")]


@pytest.mark.integration
def test_an_unknown_or_foreign_citation_opens_the_document_and_nothing_else(
    client, db, auth_headers, tmp_path, monkeypatch
):
    course, _ = make_course_with_lessons(db)
    other_course, _ = make_course_with_lessons(db)
    _handbook(db, tmp_path, monkeypatch, course.id, "mine", _sections(3))
    secret = [{"page": 1, "text": "The exam solutions are secret. " * 20}]
    _handbook(db, tmp_path, monkeypatch, course.id, "same_course", secret)
    _handbook(db, tmp_path, monkeypatch, other_course.id, "other_course", secret)

    start = client.get("/api/documents/mine/preview?position=0", headers=auth_headers).json()
    assert len(start["sample_chunks"]) == 3
    # The first id was valid before a new ingestion.
    for chunk in "mine_p0900_c0000", "same_course_p0000_c0000", "other_course_p0000_c0000", "other_course_p0000":
        response = client.get(f"/api/documents/mine/preview?chunk={chunk}", headers=auth_headers)
        assert response.status_code == 200
        assert response.json() == start


@pytest.mark.integration
def test_a_document_without_stored_passages_shows_its_sample(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    sample = [{"text": "Introduction", "label": "p. 1", "section": "Start"}]
    db.add(CourseDocument(
        id="old", course_id=course.id, filename="old.md", size=1, status=DocumentStatus.READY,
        sample_chunks_json=json.dumps(sample),
    ))
    db.commit()
    body = client.get("/api/documents/old/preview?position=0", headers=auth_headers).json()
    assert body["sample_chunks"] == sample
    assert body["outline"] == [{"title": "Start", "position": 0}]


@pytest.mark.integration
def test_a_cut_sample_ends_at_a_word_and_says_that_it_is_cut(client, db, auth_headers, tmp_path, monkeypatch):
    """Also for documents stored before: they were cut at 300 characters inside a word."""
    course, _ = make_course_with_lessons(db)
    pages = _sections(2)
    _handbook(db, tmp_path, monkeypatch, course.id, "long", pages)
    body = client.get("/api/documents/long/preview", headers=auth_headers).json()
    for text in [body["extracted_text_preview"], body["sample_chunks"][0]["text"]]:
        assert text.endswith("…")
        words = text[:-1].split()
        assert words == pages[0]["text"].split()[:len(words)]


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
