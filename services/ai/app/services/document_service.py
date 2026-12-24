"""Document service - business logic for document upload, status, and preview."""
import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.db.models import ChunkParent, CourseDocument, DocumentProcessingStage, DocumentStatus
from app.repositories import document_repo
from app.schemas.pagination import encode_cursor
from app.services.parent_expansion import _parent_id_from_child

logger = logging.getLogger(__name__)

_PREVIEW_PASSAGES = 50


def list_documents(db: Session, course_id: str) -> List[CourseDocument]:
    return document_repo.list_by_course(db, course_id)


def list_documents_page(
    db: Session,
    course_id: str,
    *,
    after: tuple[str, str] | None,
    limit: int,
) -> tuple[List[CourseDocument], str | None]:
    documents, has_more = document_repo.list_page_by_course(
        db, course_id, after=after, limit=limit
    )
    next_cursor = (
        encode_cursor(documents[-1].created_at, documents[-1].id)
        if has_more and documents
        else None
    )
    return documents, next_cursor


def get_document(db: Session, document_id: str) -> Optional[CourseDocument]:
    return document_repo.get_by_id(db, document_id)


def create_document(
    db: Session,
    course_id: str,
    filename: str,
    size: int,
    mime_type: Optional[str] = None,
    document_type: str = "lecture",
) -> CourseDocument:
    doc = CourseDocument(
        id=str(uuid.uuid4()),
        course_id=course_id,
        filename=filename,
        mime_type=mime_type,
        size=size,
        status=DocumentStatus.PROCESSING,
        processing_stage=DocumentProcessingStage.QUEUED,
        document_type=document_type,
    )
    created = document_repo.create(db, doc)
    from app.services.outline_staleness_service import mark_new_document
    mark_new_document(db, course_id, filename)
    db.commit()
    return created


def reset_status(db: Session, document_id: str) -> Optional[CourseDocument]:
    """Reset a failed document to pending so the pipeline can retry it."""
    doc = document_repo.get_by_id(db, document_id)
    if doc is None:
        return None
    from app.services.outline_staleness_service import mark_document_changed
    mark_document_changed(db, document_id, f'Source "{doc.filename}" is being reprocessed.')
    doc.status = DocumentStatus.PROCESSING
    doc.processing_stage = DocumentProcessingStage.QUEUED
    doc.error_message = None
    db.commit()
    db.refresh(doc)
    return doc


def _qvac_delete_workspace_chunks(course_id: str, doc_id: str) -> None:
    """Ask QVAC to drop this document's vectors and citation metadata.

    A failure is only logged: the user's deletion must not depend on QVAC, and
    the retriever drops chunks of documents that no longer exist.
    """
    import httpx  # noqa: PLC0415

    from app.services import qvac_router  # noqa: PLC0415

    qvac_url = qvac_router.resolve("retrieval").base_url
    try:
        with httpx.Client(timeout=10.0) as client:
            client.delete(
                f"{qvac_url}/documents/{doc_id}", params={"workspace": course_id}
            ).raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("QVAC did not confirm removing the vectors of document %s: %s", doc_id, exc)


def remove_document_artifacts(course_id: str, document_id: str) -> None:
    """Remove a deleted document's upload, derived text, BM25 entries and vectors.

    Call it after the row deletion is committed: an ingest still running for the
    document then sees that the row is gone and cleans up whatever it wrote later.
    Failures are logged, because the document is already deleted for the user.
    """
    from app.workers import pipeline  # noqa: PLC0415

    # The JSONL goes before the QVAC call, so a queued ingest cannot read it afterwards.
    files = [
        *(pipeline.UPLOADS_DIR / course_id).glob(f"{document_id}_*"),
        pipeline.QVAC_INGEST_DIR / f"{document_id}_contingency.jsonl",
    ]
    for f in files:
        try:
            f.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not remove file %s: %s", f, exc)

    try:
        pipeline._build_bm25_index([], course_id, document_id)
    except Exception as exc:
        logger.warning("Could not remove document %s from the BM25 index: %s", document_id, exc)

    _qvac_delete_workspace_chunks(course_id, document_id)


def delete_document(db: Session, document_id: str, commit: bool = True) -> bool:
    """Delete a document: its DB rows, files, index entries and cached answers.

    commit=False lets a caller (course_service.delete_course) fold several
    documents' deletions into one outer transaction, so a mid-cascade failure
    rolls back everything. That caller must call remove_document_artifacts and
    invalidate the course cache after its own commit.
    """
    doc = document_repo.get_by_id(db, document_id)
    if doc is None:
        return False
    course_id = doc.course_id

    from app.services.outline_staleness_service import mark_document_changed
    mark_document_changed(db, document_id, f'Source "{doc.filename}" was deleted.')

    db.query(ChunkParent).filter(ChunkParent.doc_id == document_id).delete()
    document_repo.delete(db, doc, commit=commit)

    if commit:
        from app.services import cache_service  # noqa: PLC0415

        remove_document_artifacts(course_id, document_id)
        cache_service.invalidate_course(course_id)
    return True


def _mark_cut(text: str, limit: int) -> str:
    """The pipeline stores samples cut at `limit` characters: end them at a word, with "…"."""
    return text if len(text) < limit else re.sub(r"\s+\S*$", "", text[:limit]) + "…"


def _cited_text(parent: ChunkParent, chunk_id: str) -> str:
    """The part of a passage that a citation refers to, or all of it when that is not known."""
    from app.workers import pipeline  # noqa: PLC0415

    try:
        with (pipeline.QVAC_INGEST_DIR / f"{parent.doc_id}_contingency.jsonl").open(encoding="utf-8") as f:
            chunks = (json.loads(line) for line in f if chunk_id in line)
            text = next((c["text"] for c in chunks if c["id"] == chunk_id), "")
    except (OSError, ValueError):
        text = ""
    # Splitting a passage changes only its white space.
    match = re.search(r"\s*".join(map(re.escape, text.split())), parent.text)
    return (match and match.group()) or parent.text


def get_preview(
    db: Session,
    document_id: str,
    page: int | None = None,
    chunk_id: str | None = None,
    position: int | None = None,
) -> Optional[Dict[str, Any]]:
    """Return the passages of a page or slide, those around a citation or position, or a short sample."""
    doc = document_repo.get_by_id(db, document_id)
    if doc is None:
        return None

    sections = None
    if doc.sections_json:
        try:
            sections = json.loads(doc.sections_json)
        except json.JSONDecodeError:
            sections = None

    sample_chunks = None
    if doc.sample_chunks_json:
        try:
            sample_chunks = json.loads(doc.sample_chunks_json)
        except json.JSONDecodeError:
            sample_chunks = None
    for sample in sample_chunks or []:
        sample["text"] = _mark_cut(sample["text"], 300)

    text_preview = _mark_cut(doc.extracted_text_preview or "", 500) or None
    page_label = {".pptx": "Slide", ".pdf": "p."}.get(Path(doc.filename).suffix.lower())
    # A citation names a part of a passage, a lesson source the whole passage.
    cited_id = _parent_id_from_child(chunk_id or "") or chunk_id
    parents: List[ChunkParent] | None = None
    passages: List[tuple[str, str]] = []
    first = 0
    if page is not None and page_label is not None:
        # Only the cited page: the stored samples come from the start of the document.
        text_preview = None
        parents = document_repo.list_parents_on_page(db, document_id, page)
    elif chunk_id is not None or position is not None:
        passages = document_repo.list_parent_sections(db, document_id)
        ids = [passage_id for passage_id, _ in passages]
        start = ids.index(cited_id) if cited_id in ids else min(position or 0, max(len(ids) - 1, 0))
        first = start - start % _PREVIEW_PASSAGES
        if passages:
            parents = document_repo.list_parents(
                db, document_id, offset=first, limit=_PREVIEW_PASSAGES
            )

    if parents is not None:
        sample_chunks = [
            {
                "text": parent.text,
                "label": f"{page_label} {parent.citation_page}" if page_label else None,
                "section": parent.citation_section,
                **({"cited_text": _cited_text(parent, chunk_id)} if chunk_id and parent.id == cited_id else {}),
            }
            for parent in parents
        ]
    shown = [section for _, section in passages] or [c.get("section") for c in sample_chunks or []]

    return {
        "id": doc.id,
        "filename": doc.filename,
        "extracted_text_preview": text_preview,
        "page_count": doc.page_count,
        "chunk_count": doc.chunk_count,
        "sections": sections,
        "sample_chunks": sample_chunks,
        "first_passage": first,
        "passage_count": len(passages) or None,
        "outline": [
            {"title": section or "", "position": i}
            for i, section in enumerate(shown)
            if i == 0 or section != shown[i - 1]
        ],
    }


def get_section_tree(db: Session, document_id: str) -> Optional[Dict[str, Any]]:
    """Return the document's heading tree, rebuilding it for legacy documents.

    Documents ingested before the section-tree stage have no
    section_tree_json and their source file may be gone (the pipeline
    deletes it), so a full re-parse is impossible. In that case a flat
    level-1 tree is rebuilt on the fly from the chunk_parent rows (which
    preserve section title and page per parent) and returned with
    source="rebuilt" — not persisted, so the flag stays honest.
    Re-ingesting via POST /courses/{id}/reindex produces the full heading
    hierarchy (source="ingest").
    """
    doc = document_repo.get_by_id(db, document_id)
    if doc is None:
        return None

    if doc.section_tree_json:
        try:
            return {"tree": json.loads(doc.section_tree_json), "source": "ingest"}
        except json.JSONDecodeError:
            pass  # corrupt blob — fall through to rebuild

    if doc.status != DocumentStatus.READY:
        return {"tree": None, "source": "unavailable"}

    from app.workers.pipeline import build_section_events_from_parents, build_section_tree

    parent_rows = (
        db.query(ChunkParent)
        .filter(ChunkParent.doc_id == document_id)
        .order_by(ChunkParent.id)
        .all()
    )
    if not parent_rows:
        return {"tree": None, "source": "unavailable"}

    tree = build_section_tree(build_section_events_from_parents(parent_rows))
    return {"tree": tree, "source": "rebuilt"}
