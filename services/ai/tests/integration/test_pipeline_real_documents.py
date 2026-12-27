"""Upload to cited answer on real PDF, PPTX and DOCX files (#156).

Everything runs through the public API with the real parsers, chunker, database,
BM25 index, fusion and evidence pack. Only HTTP requests to the QVAC service are
answered by FakeQvac. Not proven here: the Node service itself (its contract is
copied from workers/qvac-service/src), embedding quality and the wording of
generated answers. The reranking models and the semantic cache are switched off
because they download weights; the product supports running without them.
"""
import asyncio
import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pymupdf
import pytest
from arq import func
from docx import Document
from pptx import Presentation
from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from app.api import documents_api
from app.core.config import create_access_token, settings
from app.db import session as app_session
from app.db.models import ChunkParent, Lesson, UserRole
from app.schemas.study_schemas import StudyAction
from app.services import cache_service, hybrid_search, lesson_service, reranker
from app.services.outline_staleness_service import source_snapshot
from app.workers import arq_worker, pipeline
from tests.conftest import make_course_with_lessons, make_user
from tests.integration.test_pipeline_e2e import PDF_PATH, PPTX_PATH

pytestmark = pytest.mark.integration

_OFFICE = "application/vnd.openxmlformats-officedocument."
MIME = {
    ".pdf": "application/pdf",
    ".pptx": f"{_OFFICE}presentationml.presentation",
    ".docx": f"{_OFFICE}wordprocessingml.document",
}


# ---------------------------------------------------------------------------
# QVAC HTTP boundary
# ---------------------------------------------------------------------------

@dataclass
class FakeQvac:
    """Answers the HTTP routes of workers/qvac-service/src/server.js.

    /retrieve gives every chunk of the workspace the same score, so any ranking
    a test observes comes from the application and not from this fake.
    """

    down: bool = False
    llm_enabled: bool = True
    quote: str = ""  # the fake model cites the passage that contains this text
    rows: dict[str, list[dict]] = field(default_factory=dict)
    prompts: list[dict] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down or not str(request.url).startswith(settings.QVAC_SERVICE_URL):
            raise httpx.ConnectError("connection refused", request=request)
        body = json.loads(request.content)
        path = request.url.path
        if path == "/ingest":
            lines = Path(body["jsonlPath"]).read_text(encoding="utf-8").splitlines()
            rows = [json.loads(line) for line in lines]
            doc_ids = {row["doc_id"] for row in rows}
            kept = [] if body["rebuild"] else [
                row for row in self.rows.get(body["workspace"], []) if row["doc_id"] not in doc_ids
            ]
            self.rows[body["workspace"]] = kept + rows
            return httpx.Response(200, json={"ok": True})
        if path == "/retrieve":
            return httpx.Response(200, json={"chunks": [
                {
                    "chunk_id": row["id"], "content": row["text"], "score": 0.5,
                    "label": row["citation_label"], "page": row["citation_page"],
                    "slide": row["citation_slide"], "section": row["citation_section"],
                    "doc_id": row["doc_id"], "parent_id": row["parent_id"],
                }
                for row in self.rows.get(body["workspace"], [])[:body["topK"]]
            ]})
        if path in ("/generate", "/stream"):
            self.prompts.append(body)
            answer = self._answer(body["context"][0]["text"])
            if path == "/generate":
                return httpx.Response(200, json={"answer": answer})
            frames = "".join(f"data: {json.dumps(part)}\n\n" for part in re.split(r"(?<= )", answer))
            return httpx.Response(200, text=frames + "data: [DONE]\n\n")
        return httpx.Response(404, json={"error": "not found"})

    def _answer(self, context: str) -> str:
        if not self.llm_enabled:
            return f"The AI model is switched off. Most relevant passage found:\n\n{context[:600]}"
        for number, passage in re.findall(r"\[ref_(\d+)\] (.*?)(?=\n\n---\n\n\[ref_|\Z)", context, re.S):
            if self.quote in _flat(passage):
                return f"The material explains this [ref_{number}]."
        return "This specific point is not covered in the provided material."


@pytest.fixture
def qvac(monkeypatch, engine, tmp_path) -> FakeQvac:
    """The whole application on temporary storage, with only QVAC faked."""
    fake = FakeQvac()

    async def handle_async(_transport, request):
        return fake.handle(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _, request: fake.handle(request))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async)
    monkeypatch.setattr(
        app_session, "SessionLocal", sessionmaker(bind=engine, autocommit=False, autoflush=False)
    )
    for module in (pipeline, documents_api):
        monkeypatch.setattr(module, "UPLOADS_DIR", tmp_path / "uploads")
    monkeypatch.setattr(pipeline, "QVAC_INGEST_DIR", tmp_path / "index")
    monkeypatch.setattr(hybrid_search, "_QVAC_INGEST_DIR", tmp_path / "index")
    monkeypatch.setattr(pipeline, "_RAG_CONTEXTUAL_CHUNKS", False)
    monkeypatch.setattr(pipeline, "_USE_DOCLING", False)
    monkeypatch.setattr(cache_service, "_ENABLED", False)
    for model, attempted in (
        ("_flashrank_ranker", "_flashrank_attempted"),
        ("_cross_encoder", "_cross_encoder_attempted"),
        ("_mmr_emb", "_mmr_emb_attempted"),
    ):
        monkeypatch.setattr(reranker, model, None)
        monkeypatch.setattr(reranker, attempted, True)
    return fake


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------

def _docx_bytes(*blocks: tuple[str, str]) -> bytes:
    document = Document()
    for style, text in blocks:
        document.add_paragraph(text, style=style)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _lecture_notes() -> bytes:
    return _docx_bytes(
        ("Heading 1", "Payment Channels"),
        ("Normal", "A payment channel lets two parties exchange many payments while only two "
                   "transactions reach the blockchain: the funding transaction that opens the "
                   "channel and the closing transaction that settles the final balance."),
        ("Heading 2", "Hash Time Locked Contracts"),
        ("Normal", "A routed payment is locked to the hash of a secret preimage. Each hop can "
                   "claim the amount by revealing the preimage, or the sender recovers it after "
                   "the timeout expires, so no intermediate node has to be trusted."),
        ("Heading 2", "Watchtowers"),
        ("Normal", "A watchtower monitors the chain on behalf of an offline participant and "
                   "broadcasts a penalty transaction when the counterparty publishes a revoked "
                   "commitment, which removes the incentive to cheat."),
    )


@dataclass(frozen=True)
class Probe:
    """A question, text from the one passage that answers it, and where that passage is."""
    question: str
    quote: str
    position: int
    section: str


@dataclass(frozen=True)
class Case:
    filename: str
    parser: str
    page_count: int | None
    content: tuple[tuple[int, str], ...]  # (page or slide, text that must survive parsing)
    probes: tuple[Probe, ...]

    @property
    def suffix(self) -> str:
        return Path(self.filename).suffix

    def read(self) -> bytes:
        return {".pdf": PDF_PATH.read_bytes, ".pptx": PPTX_PATH.read_bytes,
                ".docx": _lecture_notes}[self.suffix]()


CASES = [
    Case(
        filename=PDF_PATH.name, parser="pymupdf4llm-page-chunks", page_count=4,
        content=(
            (2, "tx_in count varint Number of transaction inputs"),  # table row
            (3, "H(block_header || nonce) < target"),                # formula
        ),
        probes=(
            Probe("Which outputs does a transaction consume as inputs?",
                  "consumes one or more existing UTXOs", 2, "The UTXO Model"),
            Probe("Which branch do nodes save when two miners broadcast different blocks?",
                  "save the other branch in case it becomes longer", 3, "Chain Selection"),
            Probe("How does a user obtain the Merkle branch from block headers?",
                  "obtaining the Merkle branch", 4, "Simplified Payment Verification"),
        ),
    ),
    Case(
        filename=PPTX_PATH.name, parser="python-pptx", page_count=5, content=(),
        probes=(
            Probe("Why can digital cash be copied and spent twice?",
                  "be copied and spent twice", 3, "The Double-Spending Problem"),
            Probe("Why does the difficulty adjust for miners?",
                  "Difficulty adjusts to keep block time", 4, "Proof of Work"),
        ),
    ),
    Case(
        filename="payment_channels.docx", parser="python-docx", page_count=None, content=(),
        probes=(  # DOCX has no page numbers: the section locates the passage
            Probe("Who can claim the amount by revealing the preimage?",
                  "claim the amount by revealing the preimage", 1, "Hash Time Locked Contracts"),
            Probe("What does a watchtower do for an offline participant?",
                  "monitors the chain on behalf of an offline participant", 1, "Watchtowers"),
        ),
    ),
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture
def api(client, db, qvac):
    course, _ = make_course_with_lessons(db)
    user = make_user(db, UserRole.INSTRUCTOR)
    client.headers["Authorization"] = (
        f"Bearer {create_access_token(user.id, user.email, UserRole.INSTRUCTOR.value)}"
    )

    def upload(filename: str, content: bytes) -> str:
        response = client.post(
            f"/api/courses/{course.id}/documents",
            files={"file": (filename, content, MIME[Path(filename).suffix])},
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    def detail(doc_id: str) -> dict:
        return client.get(f"/api/documents/{doc_id}").json()

    def study(question: str, action: str = "retrieve") -> httpx.Response:
        return client.post(
            f"/api/courses/{course.id}/study", json={"query": question, "action": action}
        )

    return SimpleNamespace(
        client=client, course_id=course.id, upload=upload, detail=detail, study=study
    )


def _text_at(suffix: str, content: bytes, citation: dict) -> str:
    """Read the cited location of the original file without using the pipeline's parsers."""
    if suffix == ".pdf":
        with pymupdf.open(stream=content, filetype="pdf") as pdf:
            return _flat(pdf[citation["page"] - 1].get_text())
    if suffix == ".pptx":
        slide = Presentation(io.BytesIO(content)).slides[citation["slide"] - 1]
        return _flat(" ".join(s.text_frame.text for s in slide.shapes if s.has_text_frame))
    sections: dict[str, str] = {}
    heading = ""
    for paragraph in Document(io.BytesIO(content)).paragraphs:
        if paragraph.style.name.startswith("Heading"):
            heading = paragraph.text
        else:
            sections[heading] = sections.get(heading, "") + paragraph.text
    return _flat(sections[citation["section"]])


def _stream(api, question: str) -> tuple[str, list[dict]]:
    response = api.client.post(
        f"/api/courses/{api.course_id}/study/stream",
        json={"query": question, "action": "explain"},
    )
    frames = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
    assert frames[-1] == "[DONE]"
    *tokens, citations = [json.loads(frame) for frame in frames[:-1]]
    return "".join(tokens), json.loads(citations.removeprefix("\x00CITATIONS\x00"))


# ---------------------------------------------------------------------------
# Upload -> parse -> chunk -> index -> retrieve -> answer
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("case", CASES, ids=lambda case: case.suffix[1:])
def test_document_goes_from_upload_to_cited_answer(api, db, qvac, case):
    # Other course material: the right passage has to win against a second document
    companion = CASES[1] if case is CASES[2] else CASES[2]
    api.upload(companion.filename, companion.read())
    original = case.read()

    # Upload: accepted, and the original is kept unchanged
    doc_id = api.upload(case.filename, original)
    assert api.client.get(f"/api/documents/{doc_id}/file").content == original

    # Parse: the right parser ran and the text is found on the page it came from
    doc = api.detail(doc_id)
    assert (doc["status"], doc["processing_stage"]) == ("ready", "done"), doc["error_message"]
    assert (doc["parser_used"], doc["page_count"]) == (case.parser, case.page_count)
    parents = {p.id: p for p in db.query(ChunkParent).filter_by(doc_id=doc_id)}
    for position, text in (*case.content, *((p.position, p.quote) for p in case.probes)):
        pages = {p.citation_page for p in parents.values() if text in _flat(p.text)}
        assert pages == {position}, text

    # Chunk: every chunk is traceable to its parent, page or slide, and section
    indexed = qvac.rows[api.course_id]
    chunks = [chunk for chunk in indexed if chunk["doc_id"] == doc_id]
    assert len(chunks) == doc["chunk_count"] > 0
    for chunk in chunks:
        parent = parents[chunk["parent_id"]]
        page = chunk["citation_page"]
        is_slide = case.suffix == ".pptx"
        assert _flat(chunk["text"]) in _flat(parent.text)
        assert (page, chunk["citation_section"]) == (parent.citation_page, parent.citation_section)
        assert chunk["citation_slide"] == (page if is_slide else 0)
        assert chunk["citation_label"] == (f"Slide {page}" if is_slide else f"p. {page}")

    # Index: the dense and the BM25 index hold the same chunks
    assert doc["indexing_status"] == "indexed"
    loaded = hybrid_search.load_bm25_index(api.course_id)
    assert loaded is not None
    assert sorted(loaded[1]) == sorted(chunk["id"] for chunk in indexed)

    for probe in case.probes:
        # Retrieve: the passage that answers the question comes first
        best = api.study(probe.question).json()["citations"][0]
        assert probe.quote in _flat(best["snippet"])
        assert (best["doc_id"], best["section"]) == (doc_id, probe.section)
        assert best["slide" if case.suffix == ".pptx" else "page"] == probe.position

        # Answer: the model received the passage, and its citation leads back to the file
        qvac.quote = probe.quote
        answer = api.study(probe.question, "explain").json()
        assert probe.quote in _flat(qvac.prompts[-1]["context"][0]["text"])
        assert answer["answer"] == "The material explains this [ref_1]."
        [citation] = answer["citations"]
        assert citation["doc_id"] == doc_id
        assert probe.quote in _text_at(case.suffix, original, citation)

        # The streaming endpoint used by the web app gives the same answer
        text, [streamed] = _stream(api, probe.question)
        assert text == answer["answer"]
        assert {key: streamed[key] for key in citation} == citation


# ---------------------------------------------------------------------------
# Files that cannot be ingested
# ---------------------------------------------------------------------------

def _password_protected_pdf() -> bytes:
    with pymupdf.open(PDF_PATH) as pdf:
        return pdf.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="student", owner_pw="teacher"
        )


def _scan_with_page_numbers() -> bytes:
    with pymupdf.open() as pdf:
        for number in range(1, 7):
            page = pdf.new_page()
            picture = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 50))
            picture.set_rect(picture.irect, (200, 220, 240))
            page.insert_image(pymupdf.Rect(50, 50, 500, 700), pixmap=picture)
            page.insert_text((290, 800), f"Page {number} of 6")
        content: bytes = pdf.tobytes()
    return content


def _blank_deck() -> bytes:
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[6])
    buffer = io.BytesIO()
    deck.save(buffer)
    return buffer.getvalue()


def _damaged(archive: bytes) -> bytes:
    """Unreadable content behind an intact file list."""
    return archive[:100] + bytes(900) + archive[1000:]


def _broken_xml(folder: str) -> bytes:
    """An intact archive, which is all the upload checks, that no parser can read."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types")
        archive.writestr(f"{folder}/main.xml", "<x/>")
    return buffer.getvalue()


@pytest.mark.parametrize(("filename", "content", "status"), [
    pytest.param("truncated.pptx", lambda: PPTX_PATH.read_bytes()[:9000], 415, id="truncated-pptx"),
    pytest.param("truncated.docx", lambda: _lecture_notes()[:9000], 415, id="truncated-docx"),
    pytest.param("damaged.pptx", lambda: _damaged(PPTX_PATH.read_bytes()), 415, id="damaged-pptx"),
    pytest.param("damaged.docx", lambda: _damaged(_lecture_notes()), 415, id="damaged-docx"),
    pytest.param("empty.pptx", lambda: b"", 422, id="empty-pptx"),
    pytest.param("empty.docx", lambda: b"", 422, id="empty-docx"),
])
def test_file_refused_at_upload_leaves_nothing_behind(api, qvac, tmp_path, filename, content, status):
    response = api.client.post(
        f"/api/courses/{api.course_id}/documents",
        files={"file": (filename, content(), MIME[Path(filename).suffix])},
    )
    assert response.status_code == status
    assert api.client.get(f"/api/courses/{api.course_id}/documents").json()["items"] == []
    assert not [path for path in tmp_path.rglob("*") if path.is_file()]
    assert qvac.rows == {}


@pytest.mark.parametrize(("filename", "content", "message"), [
    pytest.param("locked.pdf", _password_protected_pdf, "", id="password-protected-pdf"),
    pytest.param("damaged.pptx", lambda: _broken_xml("ppt"), "", id="corrupt-pptx"),
    pytest.param("damaged.docx", lambda: _broken_xml("word"), "", id="corrupt-docx"),
    pytest.param("blank.pptx", _blank_deck, "No selectable text", id="pptx-without-text"),
    pytest.param("blank.docx", lambda: _docx_bytes(), "No selectable text", id="docx-without-text"),
    pytest.param("symbols.docx", lambda: _docx_bytes(("Heading 1", "Notes"), ("Normal", "* * *")),
                 "only numbers, symbols or figure captions", id="docx-without-words"),
    pytest.param("scan.pdf", _scan_with_page_numbers, "Image-only or scanned PDFs", id="scanned-pdf"),
])
def test_unusable_file_ends_in_error_and_leaves_nothing_indexed(
    api, db, qvac, filename, content, message
):
    doc_id = api.upload(filename, content())

    # A retry must end the same way instead of leaving the document in `processing`
    for attempt in ("upload", "retry"):
        if attempt == "retry":
            assert api.client.post(f"/api/documents/{doc_id}/retry").status_code == 200
        doc = api.detail(doc_id)
        assert (doc["status"], doc["processing_stage"]) == ("error", "error"), attempt
        assert doc["error_message"] and message in doc["error_message"]
        assert not doc["chunk_count"]

    assert qvac.rows == {}
    assert db.query(ChunkParent).filter_by(doc_id=doc_id).count() == 0
    assert api.study("What does this document say?").json()["citations"] == []


NOTES = CASES[2]
PROBE = NOTES.probes[0]


# ---------------------------------------------------------------------------
# Short texts and repeated processing (#454)
# ---------------------------------------------------------------------------

def test_file_with_one_short_sentence_is_searchable_and_shown_in_the_preview(api, qvac):
    definition = "A nonce is a number used once."
    doc_id = api.upload("nonce.docx", _docx_bytes(("Heading 1", "Nonce"), ("Normal", definition)))

    doc = api.detail(doc_id)
    assert (doc["status"], doc["chunk_count"]) == ("ready", 1), doc["error_message"]
    assert definition in api.study("What is a nonce?").json()["citations"][0]["snippet"]
    [passage] = api.client.get(f"/api/documents/{doc_id}/preview?position=0").json()["sample_chunks"]
    assert passage["text"] == f"# Nonce\n\n{definition}"


def _stored_text(db, qvac, api, tmp_path, doc_id: str) -> dict[str, str]:
    """All the text that each store holds for a document."""
    index = tmp_path / "index"
    corpus = json.loads((index / f"{api.course_id}_corpus.json").read_text(encoding="utf-8"))
    loaded = hybrid_search.load_bm25_index(api.course_id)
    assert loaded is not None
    assert loaded[1] == list(corpus)
    db.expire_all()
    parents = db.query(ChunkParent).filter_by(doc_id=doc_id)
    return {
        "parents": " ".join(p.text for p in parents),
        "vectors": " ".join(r["text"] for r in qvac.rows[api.course_id] if r["doc_id"] == doc_id),
        "keywords": " ".join(c["text"] for c in corpus.values() if c["doc_id"] == doc_id),
        "file": (index / f"{doc_id}_contingency.jsonl").read_text(encoding="utf-8"),
    }


def _replace_upload(tmp_path, api, doc_id: str, content: bytes) -> None:
    [upload] = (tmp_path / "uploads" / api.course_id).glob(f"{doc_id}_*")
    upload.write_bytes(content)


def test_document_processed_again_keeps_only_the_parts_of_the_last_run(api, db, qvac, tmp_path):
    other_id = api.upload("other.docx", _docx_bytes(("Normal", "Another file about block headers.")))
    doc_id = api.upload(NOTES.filename, NOTES.read())
    before = _stored_text(db, qvac, api, tmp_path, doc_id)
    assert all("watchtower" in text for text in before.values())
    gone = db.query(ChunkParent).filter(
        ChunkParent.doc_id == doc_id, ChunkParent.citation_section == "Watchtowers").one().id
    [lesson, *_] = db.query(Lesson).all()
    lesson_id = lesson.id
    lesson.source_refs_json = json.dumps([gone])
    lesson.source_snapshot_json = json.dumps(source_snapshot(db, [gone]))
    db.commit()

    _replace_upload(tmp_path, api, doc_id, _docx_bytes(("Heading 1", "Fees"), ("Normal", "Miners earn fees.")))
    assert api.client.post(f"/api/courses/{api.course_id}/reindex").status_code == 200

    after = _stored_text(db, qvac, api, tmp_path, doc_id)
    assert after["parents"] == after["vectors"] == after["keywords"] == "# Fees\n\nMiners earn fees."
    assert "watchtower" not in after["file"]
    assert "block headers" in _stored_text(db, qvac, api, tmp_path, other_id)["parents"]

    # A lesson made from a part that is gone asks for a review, and still opens.
    lesson = db.get(Lesson, lesson_id)
    assert (lesson.is_stale, lesson.content) == (True, "Content.")
    assert api.client.get(f"/api/lessons/{lesson_id}/content").json()["source_refs"] == []
    outline = api.client.get(f"/api/courses/{api.course_id}/outline")
    assert outline.status_code == 200, outline.text
    # It says what a lesson without sources says today.
    lesson.content_hash = None
    assert asyncio.run(lesson_service.process_lesson(lesson_id, db)) == "needs_review"
    assert lesson.content == "Content."
    preview = api.client.get(f"/api/documents/{doc_id}/preview", params={"chunk_id": gone})
    assert preview.json()["first_passage"] == 0


def _notes_with_a_definition_first() -> bytes:
    document = Document(io.BytesIO(_lecture_notes()))
    first = document.paragraphs[0]
    first.insert_paragraph_before("Nonce", style="Heading 1")
    first.insert_paragraph_before("A number used once.")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize("saved", [True, False], ids=["saved", "save-fails"])
def test_lesson_keeps_its_source_when_an_earlier_text_shifts_the_passages(
    api, db, qvac, tmp_path, monkeypatch, saved
):
    doc_id = api.upload(NOTES.filename, NOTES.read())
    source = db.query(ChunkParent).filter_by(doc_id=doc_id, citation_section="Watchtowers").one()
    old_id, text = source.id, source.text
    lesson = db.query(Lesson).first()
    lesson.source_refs_json = json.dumps([old_id])
    lesson.source_snapshot_json = json.dumps(source_snapshot(db, [old_id]))
    lesson_id, status = lesson.id, lesson.status
    db.commit()
    if not saved:
        monkeypatch.setattr(pipeline, "_save_parents_to_db", Mock(side_effect=OSError("No space")))

    _replace_upload(tmp_path, api, doc_id, _notes_with_a_definition_first())
    api.client.post(f"/api/courses/{api.course_id}/reindex")

    assert api.detail(doc_id)["status"] == ("ready" if saved else "error")
    db.expire_all()
    lesson = db.get(Lesson, lesson_id)
    [new_id] = json.loads(lesson.source_refs_json)
    assert (new_id != old_id) is saved
    assert db.get(ChunkParent, new_id).text == text
    assert json.loads(lesson.source_snapshot_json) == source_snapshot(db, [new_id])
    assert (lesson.is_stale, lesson.status, lesson.content) == (True, status, "Content.")


def test_run_locks_its_document_before_it_reads_or_changes_the_passages(api, tmp_path):
    """SQLite has no row locks, so this checks the order of the statements of each transaction."""
    doc_id = api.upload(NOTES.filename, NOTES.read())
    [upload] = (tmp_path / "uploads").rglob(f"*{Path(NOTES.filename).suffix}")
    transactions: list[list[str]] = [[]]

    def on_execute(state):
        if getattr(state.statement, "_for_update_arg", None) is not None:
            transactions[-1].append("lock")
        elif "chunk_parent" in str(state.statement):
            transactions[-1].append("passages")

    def on_commit(_session):
        transactions.append([])

    event.listen(Session, "do_orm_execute", on_execute)
    event.listen(Session, "after_commit", on_commit)
    try:
        pipeline.run(doc_id, api.course_id, NOTES.filename, str(upload))
    finally:
        event.remove(Session, "do_orm_execute", on_execute)
        event.remove(Session, "after_commit", on_commit)

    writes = [statements for statements in transactions if "passages" in statements]
    assert [statements[0] for statements in writes] == ["lock", "lock"]


@pytest.mark.parametrize("failure", ["_write_jsonl", "build_section_tree"])
def test_failed_run_keeps_the_parts_that_only_the_earlier_run_had(
    api, db, qvac, tmp_path, monkeypatch, failure
):
    doc_id = api.upload(NOTES.filename, NOTES.read())
    last = max(p.id for p in db.query(ChunkParent).filter_by(doc_id=doc_id))
    _replace_upload(tmp_path, api, doc_id, _docx_bytes(("Normal", "Miners earn fees.")))
    monkeypatch.setattr(pipeline, failure, Mock(side_effect=OSError("No space")))

    api.client.post(f"/api/courses/{api.course_id}/reindex")

    assert api.detail(doc_id)["status"] == "error"
    db.expire_all()
    assert db.get(ChunkParent, last) is not None


# ---------------------------------------------------------------------------
# Degraded services
# ---------------------------------------------------------------------------

def test_document_uploaded_while_qvac_is_down_is_recoverable(api, qvac):
    qvac.down = True
    doc_id = api.upload(NOTES.filename, NOTES.read())
    doc = api.detail(doc_id)
    assert (doc["status"], doc["indexing_status"]) == ("ready", "qvac_pending")
    response = api.study(PROBE.question, "explain")
    assert response.status_code == 503
    assert "unavailable" in response.text

    # QVAC is back but has no vectors: the BM25 index alone still finds the passage
    qvac.down = False
    assert qvac.rows == {}
    assert PROBE.quote in api.study(PROBE.question).json()["citations"][0]["snippet"]

    assert api.client.post(f"/api/documents/{doc_id}/reindex").status_code == 200
    assert api.detail(doc_id)["indexing_status"] == "indexed"
    assert len(qvac.rows[api.course_id]) == doc["chunk_count"]


def test_every_action_returns_passages_when_the_llm_is_disabled(api, qvac):
    """QVAC_LLM_ENABLED=false: the worker answers /generate with the best passage."""
    qvac.llm_enabled = False
    doc_id = api.upload(NOTES.filename, NOTES.read())

    for action in StudyAction:
        response = api.study(PROBE.question, action.value)
        assert response.status_code == 200, action
        body = response.json()
        assert PROBE.quote in _flat(body["answer"]), action
        assert body["citations"][0]["doc_id"] == doc_id, action


def test_study_works_when_the_redis_cache_is_unreachable(api, monkeypatch):
    client = Mock(side_effect=cache_service._redis_client)
    monkeypatch.setattr(cache_service, "_ENABLED", True)
    monkeypatch.setattr(cache_service, "_REDIS_URL", "redis://127.0.0.1:9/0")
    api.upload(NOTES.filename, NOTES.read())
    monkeypatch.setattr(cache_service, "_redis_client", client)

    response = api.study(PROBE.question)

    assert response.status_code == 200
    assert PROBE.quote in response.json()["citations"][0]["snippet"]
    assert client.call_count == 3, "The course version, the cache read and the cache write must be attempted"


def test_document_waits_in_the_queue_until_a_worker_starts(api, qvac, monkeypatch):
    jobs = []

    class Queue:
        async def enqueue_job(self, name, _job_id=None, **kwargs):
            jobs.append((name, kwargs))
            return _job_id or name  # like arq: None would mean the write is uncertain

    monkeypatch.setattr(api.client.app.state, "arq_pool", Queue(), raising=False)
    doc_id = api.upload(NOTES.filename, NOTES.read())

    # No worker: the document is visible as queued and nothing was indexed
    [listed] = api.client.get(f"/api/courses/{api.course_id}/documents").json()["items"]
    assert (listed["id"], listed["status"], listed["processing_stage"]) == (
        doc_id, "processing", "queued"
    )
    assert qvac.rows == {}

    # A worker starts and runs the job exactly as it was queued
    [(name, kwargs)] = jobs
    worker = {job.name: job.coroutine for job in map(func, arq_worker.WorkerSettings.functions)}
    asyncio.run(worker[name]({}, **kwargs))
    assert api.detail(doc_id)["status"] == "ready"
    assert PROBE.quote in api.study(PROBE.question).json()["citations"][0]["snippet"]
