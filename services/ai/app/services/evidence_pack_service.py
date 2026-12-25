"""Evidence pack service — reranks, deduplicates, and assembles EvidencePack."""
import logging
import os

from app.schemas.evidence_pack import EvidenceChunk, EvidencePack

logger = logging.getLogger(__name__)

# Max evidence chunks returned by the study endpoint (documented as
# RAG_MAX_EVIDENCE in the README configuration table).
_TOP_EVIDENCE = int(os.getenv("RAG_MAX_EVIDENCE", "6"))
# Room for RAG_TOP_K short passages and the whole section of one of them (about 2100). The model
# has a window of 8192, but on a CPU a longer text makes the student wait.
_MAX_TOKENS = 3200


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


def _expand_within_budget(chunks: list[EvidenceChunk], max_tokens: int) -> list[str]:
    """The text of every chunk, or of its parent for the first ones that still fit."""
    from app.services import parent_expansion as _pe

    texts = [c.text for c in chunks]
    total = sum(map(_token_estimate, texts))
    for i, expanded in enumerate(_pe.expand_to_parents(chunks)):
        extra = _token_estimate(expanded.text) - _token_estimate(texts[i])
        if total + extra <= max_tokens:
            texts[i] = expanded.text
            total += extra
    return texts


def build_from_chunks(
    query: str,
    action: str,
    candidates: list[EvidenceChunk],
    max_tokens: int = _MAX_TOKENS,
    already_cut: bool = False,
) -> EvidencePack:
    """Assemble an EvidencePack from an already-retrieved list of EvidenceChunks.

    *candidates* carry their own short text: the expansion to the parents is
    here, so that the budget counts it. Pipeline: deduplicate → boost
    (action-specific) → rerank → token-truncate (not when *already_cut*) → expand
    within the budget.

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
    if not already_cut:
        fitting = within_budget(ranked, max_tokens)
        truncated = len(fitting) < len(ranked)
        ranked = fitting

    # `ranked` keeps child text (used for citation snippets in the API response).
    # The passages (what the LLM receives) carry the parent text where it fits.
    # Compression is opt-in, a no-op when disabled.
    from app.rag.compressor import compress_passages
    deduped_passages = compress_passages(query, _expand_within_budget(ranked, max_tokens))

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
