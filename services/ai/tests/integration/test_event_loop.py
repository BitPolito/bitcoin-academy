"""One slow step of a request must not stop the other users of the process (#482)."""
import asyncio
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.core.token_blacklist import TokenBlacklist
from app.middleware.security import AccountLockoutManager
from app.rag import retriever
from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk
from app.schemas.study_schemas import StudyAction
from app.services import cache_service, evidence_pack_service, hybrid_search, reranker, study_service


def _chunk(chunk_id: str) -> EvidenceChunk:
    return EvidenceChunk(chunk_id=chunk_id, text="Miners secure blocks.", score=0.9, anchor=CitationAnchor(
        doc_id="", doc_name="d.pdf", page=1, chunk_id=chunk_id, chunk_type="paragraph"))


def _dense_client(*chunk_ids: str, doc_id: str = "") -> AsyncMock:
    client = AsyncMock()
    client.post.return_value = httpx.Response(
        200, json={"chunks": [{"chunk_id": c, "content": "Miners.", "score": 0.9, "doc_id": doc_id}
                              for c in chunk_ids]},
        request=httpx.Request("POST", "http://qvac/retrieve"))
    return client


async def _longest_pause(work) -> float:
    """The longest time that *work* keeps the event loop from serving anyone else."""
    task, longest = asyncio.ensure_future(work), 0.0
    while not task.done():
        started = time.perf_counter()
        await asyncio.sleep(0.01)
        longest = max(longest, time.perf_counter() - started)
    await task
    return longest


def _slow(result):
    def step(*args, **kwargs):
        time.sleep(0.3)
        return result(*args) if callable(result) else result
    return step


@pytest.mark.integration
@pytest.mark.parametrize("target", [
    (reranker, "rerank", lambda _question, chunks: chunks),
    (hybrid_search, "load_bm25_index", None),
    (retriever, "_existing_documents", lambda doc_ids: doc_ids),
])
async def test_a_slow_search_step_does_not_stop_the_process(monkeypatch, target):
    monkeypatch.setattr(reranker, "rerank", lambda _question, chunks: chunks)
    monkeypatch.setattr(retriever, "_existing_documents", lambda doc_ids: doc_ids)
    module, name, result = target
    monkeypatch.setattr(module, name, _slow(result))
    client = _dense_client("a", doc_id="doc-1")

    pause = await _longest_pause(retriever.unified_retrieval("mining", "course", "mining", client=client))

    assert pause < 0.2


@pytest.mark.integration
async def test_building_the_study_evidence_does_not_stop_the_process(monkeypatch):
    pack = study_service._empty_pack("mining", StudyAction.EXPLAIN)
    monkeypatch.setattr(evidence_pack_service, "build_from_chunks", _slow(pack))
    with patch.object(study_service, "unified_retrieval", AsyncMock(return_value=([], [_chunk("a")]))), \
         patch("app.rag.query_rewriter.expand_query", AsyncMock(return_value="mining")):
        pause = await _longest_pause(study_service._retrieve("mining", "course", StudyAction.EXPLAIN))

    assert pause < 0.2


@pytest.mark.integration
async def test_a_question_loads_the_keyword_index_once(monkeypatch):
    bm25 = MagicMock(idf={})
    bm25.get_scores.return_value = MagicMock(tolist=lambda: [1.0])
    index = (bm25, ["k"], {"k": {"text": "Miners.", "label": "d.pdf", "doc_id": ""}})
    load = MagicMock(return_value=index)
    monkeypatch.setattr(hybrid_search, "load_bm25_index", load)
    monkeypatch.setattr(reranker, "rerank", lambda _question, chunks: chunks)

    _, found = await retriever.unified_retrieval("miners", "course", "miners", client=_dense_client("a"))

    assert {c.chunk_id for c in found} == {"a", "k"}
    load.assert_called_once()


@pytest.mark.integration
def test_questions_at_the_same_time_share_one_ranking_model(monkeypatch):
    """The model loads once, no question goes without it, and only one run uses its memory."""
    running, most, loads = 0, 0, 0

    class Ranker:
        def __init__(self, **_):
            nonlocal loads
            loads += 1
            time.sleep(0.1)

        def rerank(self, request):
            nonlocal running, most
            running += 1
            most = max(most, running)
            time.sleep(0.01)
            running -= 1
            return [{"id": request.passages[0]["id"], "score": 0.5}]

    monkeypatch.setattr(reranker, "_flashrank_attempted", False)
    monkeypatch.setattr(reranker, "_flashrank_ranker", None)
    monkeypatch.setattr(reranker, "_get_cross_encoder", lambda: None)
    with patch("flashrank.Ranker", Ranker), ThreadPoolExecutor(4) as pool:
        ranked = list(pool.map(lambda _: reranker.rerank("mining", [_chunk("a"), _chunk("b")]), range(4)))

    assert all(c.rerank_score == 0.5 for chunks in ranked for c in chunks)
    assert (loads, most) == (1, 1)


@pytest.fixture
def silent_redis():
    """A server that accepts the connection and never answers."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield f"redis://127.0.0.1:{server.getsockname()[1]}/0"


@pytest.mark.integration
@pytest.mark.parametrize("use", [
    pytest.param(lambda url: TokenBlacklist(), id="token-blacklist"),
    pytest.param(lambda url: AccountLockoutManager(), id="lockout"),
    pytest.param(lambda url: cache_service.get_cached("What is mining?", "course"), id="answer-cache"),
])
def test_a_redis_that_does_not_answer_fails_fast(monkeypatch, silent_redis, use):
    monkeypatch.setenv("REDIS_URL", silent_redis)
    monkeypatch.setattr(cache_service, "_REDIS_URL", silent_redis)
    monkeypatch.setattr(cache_service, "_ENABLED", True)
    pool = ThreadPoolExecutor(1)
    try:
        pool.submit(use, silent_redis).result(timeout=4)
    finally:
        pool.shutdown(wait=False)
