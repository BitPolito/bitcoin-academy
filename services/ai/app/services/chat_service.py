"""Chat service — hybrid RAG pipeline: QVAC dense + BM25 sparse + reranker + parent context."""
import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List

import httpx

from app.core.config import settings
from app.rag.retriever import unified_retrieval
from app.services import qvac_router

logger = logging.getLogger(__name__)


def _strip_markdown(text: str) -> str:
    """Remove Markdown syntax and PDF artefacts from a text block before passing it to the LLM."""
    # LaTeX source metadata lines ("Ammous c01.tex V1 - 03/05/2018 1:08pm Page 10")
    text = re.sub(r'^[A-Za-z]+\s+\w+\.tex\s+V\d+[^\n]*$', '', text, flags=re.MULTILINE)
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)
    text = re.sub(r'\*{1,3}([^*\n]+)\*{1,3}', r'\1', text)
    text = re.sub(r'_{1,3}([^_\n]+)_{1,3}', r'\1', text)
    text = re.sub(r'^\|[\s|:-]+\|\s*$', '', text, flags=re.MULTILINE)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def _clean_answer(text: str) -> str:
    """Post-process raw LLM output: strip artefacts, trailing delimiters, markdown."""
    text = text.strip()
    text = re.sub(r'(===+|---+)\s*$', '', text).strip()
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)
    text = re.sub(r'\*{1,2}([^*]+)\*{1,2}', r'\1', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text


# Same wording as the study stream; the client shows it below the partial answer.
INTERRUPTED = "[ERROR] Answer interrupted. Please retry."
_NOT_GENERATED = "[ERROR] The answer could not be generated."

# RAG_MAX_CONTEXT_TOKENS: rough token budget (words × 1.3) for context blocks.
_MAX_CONTEXT_TOKENS = int(os.getenv("RAG_MAX_CONTEXT_TOKENS", "6000"))

# Default (task_type-less) client, kept as a module-level singleton for
# backward-compatible patchability (tests mock app.services.chat_service._client
# directly). Real call sites resolve their base_url via
# app.services.qvac_router.resolve(task_type) first — when that matches this
# default URL (true today, since QVAC_LOCAL_URL/QVAC_SERVER_URL both default
# to QVAC_SERVICE_URL) this same client is reused via _client_for() instead of
# opening a second connection pool. See app.services.qvac_structured for the
# same pattern.
_DEFAULT_QVAC_URL = settings.QVAC_SERVICE_URL

_RETRIEVAL_DOWN_ANSWER = "The search service is not available. Please try again in a moment."
_MODELS_NOT_READY_ANSWER = "The AI models are not ready yet. Please try again in a few minutes."

_client = qvac_router.generation_client(_DEFAULT_QVAC_URL)
_routed_clients: Dict[str, httpx.AsyncClient] = {}


def _client_for(base_url: str) -> httpx.AsyncClient:
    if base_url == _DEFAULT_QVAC_URL:
        return _client
    client = _routed_clients.get(base_url)
    if client is None:
        client = qvac_router.generation_client(base_url)
        _routed_clients[base_url] = client
    return client

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class Citation:
    snippet: str
    score: float
    label: str = ""
    page: int = 0
    slide: int = 0
    section: str = ""
    doc_id: str = ""


@dataclass
class ChatResult:
    answer: str
    citations: List[Citation] = field(default_factory=list)
    retrieval_used: bool = False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _retrieve_and_rank(
    question: str,
    course_id: str,
    retrieval_query: str,
) -> tuple[list[dict], list[Citation]]:
    """Shared hybrid retrieval, then chat-specific compression and token budget.

    Retrieval itself lives in app.rag.retriever so the study actions run the
    same pipeline. Raises httpx.HTTPError when the dense search fails.
    """
    from app.rag.compressor import compress_passages  # noqa: PLC0415

    route = await qvac_router.resolve_async("retrieval")
    client = _client_for(route.base_url)
    context_chunks, reranked = await unified_retrieval(
        question, course_id, retrieval_query, client=client
    )

    # ── Context compression (opt-in via RAG_COMPRESS_CONTEXT=true) ───────────
    # Runs in executor to avoid blocking the event loop (QVAC /generate calls).
    texts_raw = [_strip_markdown(c.text) for c in context_chunks]
    compressed_texts: list[str] = await asyncio.get_event_loop().run_in_executor(
        None, compress_passages, question, texts_raw
    )

    # ── Token budget assembly ─────────────────────────────────────────────────
    context_blocks: list[dict] = []
    total_est_tokens = 0
    for c, clean_text in zip(context_chunks, compressed_texts):
        est_tokens = int(len(clean_text.split()) * 1.3)
        if total_est_tokens + est_tokens > _MAX_CONTEXT_TOKENS:
            break
        total_est_tokens += est_tokens
        loc = (
            f"p.{c.anchor.page}" if c.anchor.page
            else (f"slide {c.anchor.slide}" if c.anchor.slide else "")
        )
        label = f"{c.anchor.doc_name} · {loc}" if loc else c.anchor.doc_name
        context_blocks.append({"label": label, "text": clean_text})

    citations = [
        Citation(
            snippet=c.text[:200],
            score=c.score,
            label=c.anchor.doc_name,
            page=c.anchor.page or 0,
            slide=c.anchor.slide or 0,
            section=c.anchor.section or "",
            doc_id=c.anchor.doc_id,
        )
        for c in reranked
    ]
    return context_blocks, citations


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def answer(
    question: str,
    course_id: str,
    history: list[dict] | None = None,
) -> ChatResult:
    """Hybrid RAG answer: dense (QVAC) + sparse (BM25) → RRF → rerank → parent context → LLM."""
    from app.rag.query_rewriter import expand_query  # noqa: PLC0415
    from app.services.cache_service import answer_key, get_cached, set_cached  # noqa: PLC0415

    # Semantic cache — skip pipeline on near-duplicate query.
    cache_key = answer_key(question, course_id, "chat")
    # The answer to a follow-up depends on the conversation, which the cache does not know.
    cached = None if history else get_cached(cache_key, course_id)
    if cached is not None:
        return ChatResult(
            answer=cached["answer"],
            citations=[Citation(**c) for c in cached.get("citations", [])],
            retrieval_used=cached.get("retrieval_used", True),
        )

    retrieval_query = await expand_query(question)

    try:
        context_blocks, citations = await _retrieve_and_rank(question, course_id, retrieval_query)
    except httpx.HTTPError as exc:
        logger.warning("QVAC /retrieve unavailable (%s)", exc)
        return ChatResult(
            answer=_MODELS_NOT_READY_ANSWER if qvac_router.models_not_ready(exc) else _RETRIEVAL_DOWN_ANSWER,
            citations=[],
            retrieval_used=False,
        )

    best_passage = context_blocks[0]["text"] if context_blocks else ""
    if history:
        history_lines = [
            f"{'Student' if m['role'] == 'user' else 'Tutor'}: {m['content'][:500]}"
            for m in history[-4:]
        ]
        context_blocks.insert(0, {
            "label": "Conversation history",
            "text": "\n".join(history_lines),
        })

    answer_text = ""
    try:
        gen_route = await qvac_router.resolve_async("chat_fast")
        gen_client = _client_for(gen_route.base_url)
        gen_resp = await gen_client.post(
            "/generate",
            json={"question": question, "context": context_blocks},
        )
        gen_resp.raise_for_status()
        answer_text = _clean_answer(gen_resp.json().get("answer") or "")
        if not answer_text:
            return ChatResult(answer="No answer is available.", citations=citations, retrieval_used=bool(citations))
    except httpx.HTTPError as exc:
        logger.warning("QVAC /generate failed (%s) — returning truncated context snippet", exc)
        if qvac_router.models_not_ready(exc):
            return ChatResult(answer=_MODELS_NOT_READY_ANSWER, citations=[], retrieval_used=False)
        if best_passage:
            snippet = best_passage[:600].rstrip() + ("…" if len(best_passage) > 600 else "")
            answer_text = f"The answer could not be generated. Most relevant passage:\n\n{snippet}"
        else:
            answer_text = "No answer is available."
        # A failure is not an answer to keep.
        return ChatResult(answer=answer_text, citations=citations, retrieval_used=bool(citations))

    citations_json = [
        {"snippet": c.snippet, "score": c.score, "label": c.label,
         "page": c.page, "slide": c.slide, "section": c.section, "doc_id": c.doc_id}
        for c in citations
    ]
    if citations and not history:
        set_cached(cache_key, course_id, {
            "answer": answer_text,
            "citations": citations_json,
            "retrieval_used": bool(citations),
        })

    return ChatResult(answer=answer_text, citations=citations, retrieval_used=bool(citations))


async def stream_answer(
    question: str,
    course_id: str,
    history: list[dict] | None = None,
):
    """Stream tokens from QVAC /stream using the same retrieval pipeline as answer().

    Yields raw token strings.  Ends with a special "\x00CITATIONS\x00<json>"
    sentinel so the client can render citations after streaming completes.
    Falls back to buffered /generate when QVAC /stream fails before the first token;
    after it, ends with INTERRUPTED and caches nothing. A failure without any text to
    show is one "[ERROR] ..." token.
    Serves cached answer as a single burst when a near-duplicate query hits the cache.
    """
    import json as _json  # noqa: PLC0415
    from app.rag.query_rewriter import expand_query  # noqa: PLC0415
    from app.services.cache_service import answer_key, get_cached, set_cached  # noqa: PLC0415

    cache_key = answer_key(question, course_id, "chat")
    # The answer to a follow-up depends on the conversation, which the cache does not know.
    cached = None if history else get_cached(cache_key, course_id)
    if cached is not None:
        yield cached["answer"]
        yield "\x00CITATIONS\x00" + _json.dumps(cached.get("citations", []))
        return

    retrieval_query = await expand_query(question)

    try:
        context_blocks, citations = await _retrieve_and_rank(question, course_id, retrieval_query)
    except httpx.HTTPError as exc:
        logger.warning("QVAC /retrieve unavailable (%s)", exc)
        yield "[ERROR] " + (_MODELS_NOT_READY_ANSWER if qvac_router.models_not_ready(exc) else _RETRIEVAL_DOWN_ANSWER)
        return

    best_passage = context_blocks[0]["text"] if context_blocks else ""
    if history:
        history_lines = [
            f"{'Student' if m['role'] == 'user' else 'Tutor'}: {m['content'][:500]}"
            for m in history[-4:]
        ]
        context_blocks.insert(0, {
            "label": "Conversation history",
            "text": "\n".join(history_lines),
        })

    citations_json = [
        {"snippet": c.snippet, "score": c.score, "label": c.label,
         "page": c.page, "slide": c.slide, "section": c.section, "doc_id": c.doc_id}
        for c in citations
    ]

    accumulated: list[str] = []
    stream_failed = True  # until QVAC sends its end marker

    try:
        stream_route = await qvac_router.resolve_async("chat_fast")
        stream_client = _client_for(stream_route.base_url)
        async with stream_client.stream(
            "POST", "/stream",
            json={"question": question, "context": context_blocks},
        ) as stream_resp:
            stream_resp.raise_for_status()
            async for line in stream_resp.aiter_lines():
                if not line.startswith("data: "):
                    continue
                payload = line[6:]
                if payload == "[DONE]":
                    stream_failed = False
                    break
                try:
                    token = _json.loads(payload)
                except Exception:
                    token = payload
                # QVAC returns "[ERROR] ..." as a regular token when the LLM is busy.
                # Treat any error token as a stream failure.
                if isinstance(token, str) and token.startswith("[ERROR]"):
                    logger.warning("QVAC /stream error token: %s", token)
                    yield INTERRUPTED if accumulated else _NOT_GENERATED
                    return
                yield token
                accumulated.append(token)
    except httpx.ReadTimeout as exc:
        # The model hangs: /generate would wait for it as long again.
        logger.warning("QVAC /stream timed out (%s)", exc)
        yield INTERRUPTED if accumulated else _NOT_GENERATED
        return
    except httpx.HTTPError as exc:
        logger.warning("QVAC /stream failed (%s)", exc)

    if stream_failed and accumulated:
        # The reader already has the first part: a second answer after it would be nonsense.
        yield INTERRUPTED
        return

    # Fall back to buffered /generate when streaming errored or returned nothing.
    if stream_failed or not "".join(accumulated).strip():
        try:
            fallback_route = await qvac_router.resolve_async("chat_fast")
            fallback_client = _client_for(fallback_route.base_url)
            gen_resp = await fallback_client.post(
                "/generate",
                json={"question": question, "context": context_blocks},
            )
            gen_resp.raise_for_status()
            token = _clean_answer(gen_resp.json().get("answer") or "")
            if not token:
                yield _NOT_GENERATED
                return
            yield token
            accumulated.append(token)
        except httpx.HTTPError as exc2:
            logger.warning("QVAC /generate also failed (%s)", exc2)
            if qvac_router.models_not_ready(exc2):
                yield "[ERROR] " + _MODELS_NOT_READY_ANSWER
                return
            if not best_passage:
                yield _NOT_GENERATED
                return
            snippet = best_passage[:600].rstrip() + ("…" if len(best_passage) > 600 else "")
            yield f"The answer could not be generated. Most relevant passage:\n\n{snippet}"
            accumulated.clear()  # a failure is not an answer to keep

    full_answer = "".join(accumulated)
    if full_answer and citations and not history:
        set_cached(cache_key, course_id, {
            "answer": full_answer,
            "citations": citations_json,
            "retrieval_used": bool(citations),
        })

    yield "\x00CITATIONS\x00" + _json.dumps(citations_json)
