"""Unified retrieval pipeline shared by the chat and study paths.

Dense (QVAC) + sparse (BM25) -> normalized fusion ->
cross-encoder rerank -> MMR diversity -> parent context expansion.

Callers pass their own QVAC HTTP client so each keeps its own timeouts and
remains the single point tests patch. Caller-specific steps stay with the
caller: compression and token budgeting in chat_service, action boosting and
two-hop retrieval in study_service.
"""
import logging
import os
from threading import Lock

import httpx
from fastapi.concurrency import run_in_threadpool

from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk

logger = logging.getLogger(__name__)

# RAG_RETRIEVE_K: total candidates fetched from dense + sparse pool.
# RAG_TOP_K: chunks kept after reranking and MMR (context window budget).
_TOP_K_RETRIEVE = int(os.getenv("RAG_RETRIEVE_K", "20"))
_TOP_K_GENERATE = int(os.getenv("RAG_TOP_K", "5"))
# The index of a large course takes many megabytes: only one is in memory at a time.
_keyword_search = Lock()


def _qvac_dict_to_chunk(d: dict) -> EvidenceChunk:
    """Convert a QVAC /retrieve response dict to an EvidenceChunk."""
    return EvidenceChunk(
        chunk_id=d.get("chunk_id", ""),
        text=d.get("content", "") or d.get("text", ""),
        score=float(d.get("score", 0.0)),
        anchor=CitationAnchor(
            doc_id=d.get("doc_id", ""),
            doc_name=d.get("label", ""),
            section=d.get("section") or None,
            page=int(d["page"]) if d.get("page") else None,
            slide=int(d["slide"]) if d.get("slide") else None,
            chunk_id=d.get("chunk_id", ""),
            chunk_type="paragraph",
        ),
    )


def _existing_documents(doc_ids: set[str]) -> set[str]:
    from app.db.session import get_db_context  # noqa: PLC0415
    from app.repositories import document_repo  # noqa: PLC0415

    with get_db_context() as db:
        return document_repo.existing_ids(db, doc_ids)


def _cite_existing_documents(hits: list[dict]) -> list[dict]:
    """Cite a text that several documents share from one that still exists.

    QVAC names the first document it came from, which stays there when QVAC is
    down during its deletion."""
    doc_ids = {o["doc_id"] for h in hits if h.get("shared_with") for o in [h, *h["shared_with"]]}
    if not doc_ids:
        return hits
    existing = _existing_documents(doc_ids)
    return [
        {**h, **next((o for o in [h, *h.get("shared_with", [])] if o["doc_id"] in existing), {})}
        for h in hits
    ]


def _drop_deleted_documents(chunks: list[EvidenceChunk]) -> list[EvidenceChunk]:
    """Drop chunks of deleted documents that an index still holds, e.g. because
    QVAC was down during the deletion. Chunks without a doc_id cannot be checked."""
    doc_ids = {c.anchor.doc_id for c in chunks if c.anchor.doc_id}
    if not doc_ids:
        return chunks
    deleted = doc_ids - _existing_documents(doc_ids)
    if deleted:
        logger.warning("Index still holds chunks of deleted documents: %s", sorted(deleted))
    return [c for c in chunks if c.anchor.doc_id not in deleted]


async def unified_retrieval(
    question: str,
    course_id: str,
    retrieval_query: str,
    *,
    client: httpx.AsyncClient,
) -> tuple[list[EvidenceChunk], list[EvidenceChunk]]:
    """Run the hybrid pipeline and return (context_chunks, reranked).

    *retrieval_query* (possibly rewritten) drives dense search; the original
    *question* drives BM25, reranking and MMR. *reranked* are the selected
    child chunks (citations); *context_chunks* are their parent-expanded form.

    Raises httpx.HTTPError when QVAC /retrieve is unavailable.
    """

    # ── Dense retrieval (QVAC) ───────────────────────────────────────────────
    resp = await client.post(
        "/retrieve",
        json={"question": retrieval_query, "workspace": course_id, "topK": _TOP_K_RETRIEVE},
    )
    resp.raise_for_status()
    # Ranking and database reads take long enough to stop every other user of the process.
    return await run_in_threadpool(_fuse_and_rank, question, course_id, resp.json().get("chunks", []))


def _add_keyword_hits(
    question: str, course_id: str, dense_chunks: list[EvidenceChunk]
) -> list[EvidenceChunk]:
    from app.services import hybrid_search  # noqa: PLC0415

    index = hybrid_search.load_bm25_index(course_id)
    bm25_hits = hybrid_search.bm25_search(question, course_id, _TOP_K_RETRIEVE, index) if index else []
    if not index or not bm25_hits:
        logger.debug("No keyword hits for course '%s' — dense-only retrieval", course_id)
        return dense_chunks
    return hybrid_search.normalized_hybrid_fuse(
        dense_chunks, bm25_hits, index[2], top_k=len(dense_chunks) + len(bm25_hits)
    )


def _fuse_and_rank(
    question: str, course_id: str, dense: list[dict]
) -> tuple[list[EvidenceChunk], list[EvidenceChunk]]:
    """The synchronous part of unified_retrieval, after the dense search."""
    from app.services import parent_expansion, reranker  # noqa: PLC0415

    hits = _cite_existing_documents([d for d in dense if d.get("chunk_id")])
    dense_chunks = [_qvac_dict_to_chunk(d) for d in hits]

    # ── Sparse retrieval (BM25) + normalized hybrid fusion ───────────────────
    with _keyword_search:
        merged = _add_keyword_hits(question, course_id, dense_chunks)
    # Before the cut, so that leftovers do not take the place of valid chunks.
    merged = _drop_deleted_documents(merged)[:_TOP_K_RETRIEVE]

    # ── Rerank + MMR diversity + parent context expansion ────────────────────
    reranked_all = reranker.rerank(question, merged)
    reranked = reranker.mmr_select(reranked_all, _TOP_K_GENERATE)
    context_chunks = parent_expansion.expand_to_parents(reranked)

    return context_chunks, reranked
