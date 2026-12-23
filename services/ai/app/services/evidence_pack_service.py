"""Evidence pack service — reranks, deduplicates, and assembles EvidencePack."""
import logging
import os

from app.schemas.evidence_pack import EvidenceChunk, EvidencePack

logger = logging.getLogger(__name__)

# Max evidence chunks returned by the study endpoint (documented as
# RAG_MAX_EVIDENCE in the README configuration table).
_TOP_EVIDENCE = int(os.getenv("RAG_MAX_EVIDENCE", "6"))
_MAX_TOKENS = 2000


def _token_estimate(text: str) -> int:
    """Rough token count heuristic: 4 characters ≈ 1 token."""
    return len(text) // 4


def within_budget(
    chunks: list[EvidenceChunk], max_tokens: int = _MAX_TOKENS, share: int = 1
) -> list[EvidenceChunk]:
    """The first chunks that fit in one of `share` equal parts of the budget, at least one."""
    selected: list[EvidenceChunk] = []
    token_sum = 0
    for chunk in chunks[: max(1, _TOP_EVIDENCE // share)]:
        token_sum += _token_estimate(chunk.text)
        if token_sum > max_tokens // share and selected:
            break
        selected.append(chunk)
    return selected


def build_from_chunks(
    query: str,
    action: str,
    candidates: list[EvidenceChunk],
    max_tokens: int | None = _MAX_TOKENS,
) -> EvidencePack:
    """Assemble an EvidencePack from an already-retrieved list of EvidenceChunks.

    Pipeline: deduplicate → boost (action-specific) → rerank → token-truncate
    (not when max_tokens is None).

    Shared by both the debug path (build()) and the QVAC production
    path in study_service, so dedup/boost/rerank logic stays in one place.
    """
    total = len(candidates)
    deduped = _deduplicate(candidates)
    boosted = _apply_boost(deduped, action)

    # Reranking: cross-encoder improves ordering beyond vector similarity.
    # Imported lazily to avoid circular imports and to allow graceful fallback.
    from app.services import reranker as _reranker
    reranked = _reranker.rerank(query, boosted)

    # Sort by rerank_score when available (cross-encoder scale), else by vector score.
    has_rerank = any(c.rerank_score != 0.0 for c in reranked)
    if has_rerank:
        sorted_candidates = sorted(reranked, key=lambda c: c.rerank_score, reverse=True)
    else:
        sorted_candidates = sorted(reranked, key=lambda c: c.score, reverse=True)

    # Token-aware truncation: take up to _TOP_EVIDENCE chunks but stop when
    # cumulative token estimate exceeds max_tokens.
    ranked = sorted_candidates[:_TOP_EVIDENCE]
    truncated = False
    if max_tokens is not None:
        fitting = within_budget(ranked, max_tokens)
        truncated = len(fitting) < len(ranked)
        ranked = fitting

    # Parent expansion: swap child text → full parent context for LLM generation.
    # `ranked` keeps child text (used for citation snippets in the API response).
    # `context_chunks` carries the expanded parent text that becomes deduped_passages
    # (what the LLM receives as context). Citation anchors stay at child precision.
    from app.services import parent_expansion as _pe
    context_chunks = _pe.expand_to_parents(ranked)

    # Compress each passage to query-relevant sentences (opt-in, no-op when disabled).
    from app.rag.compressor import compress_passages
    raw_passages = [c.text for c in context_chunks]
    deduped_passages = compress_passages(query, raw_passages)

    # ordering[i] = position of ranked[i] in the post-dedup list before rerank/sort
    pre_sort_ids = [c.chunk_id for c in deduped]
    ordering = [
        pre_sort_ids.index(c.chunk_id) if c.chunk_id in pre_sort_ids else i
        for i, c in enumerate(ranked)
    ]

    # Unique source names in rank order (preserves ordering, removes duplicates)
    sources = list(dict.fromkeys(c.anchor.doc_name for c in ranked))

    return EvidencePack(
        query=query,
        action=action,
        chunks=ranked,                                # child text — citation snippets
        total_candidates=total,
        ordering=ordering,
        deduped_passages=deduped_passages,            # compressed parent text — LLM context
        total_tokens_estimate=sum(_token_estimate(p) for p in deduped_passages),
        truncated=truncated,
        sources=sources,
    )


def _deduplicate(chunks: list[EvidenceChunk]) -> list[EvidenceChunk]:
    seen: set[str] = set()
    result = []
    for c in chunks:
        if c.chunk_id not in seen:
            seen.add(c.chunk_id)
            result.append(c)
    return result


def _apply_boost(chunks: list[EvidenceChunk], action: str) -> list[EvidenceChunk]:
    if action not in ("quiz", "oral"):
        return chunks
    return [
        c.model_copy(update={"score": min(round(c.score * 1.2, 4), 1.0)})
        if c.anchor.chunk_type == "past_exam"
        else c
        for c in chunks
    ]
