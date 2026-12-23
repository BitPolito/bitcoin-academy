"""A deleted document must no longer be found, cited or kept on disk."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from app.db import session as db_session
from app.db.models import ChunkParent, CourseDocument
from app.rag import retriever
from app.services import cache_service, document_service, hybrid_search, reranker
from app.workers import pipeline
from tests.conftest import make_course_with_lessons

_TOPICS = {
    "mining": "Miners secure blocks with energy and hashing work. ",
    "wallets": "Wallets derive addresses from a seed phrase backup. ",
    "lightning": "Lightning routes payments through channels offchain. ",
}


@pytest.fixture
def env(db, tmp_path, monkeypatch):
    """Real pipeline, BM25 files and database; QVAC is unreachable (see conftest)."""
    sessions = sessionmaker(bind=db.get_bind(), autoflush=False)

    @contextmanager
    def db_context():
        with sessions() as session:
            yield session

    monkeypatch.setattr(pipeline, "get_db_context", db_context)
    monkeypatch.setattr(db_session, "get_db_context", db_context)
    monkeypatch.setattr(pipeline, "UPLOADS_DIR", tmp_path / "uploads")
    monkeypatch.setattr(pipeline, "QVAC_INGEST_DIR", tmp_path / "index")
    monkeypatch.setattr(hybrid_search, "_QVAC_INGEST_DIR", tmp_path / "index")
    monkeypatch.setattr(reranker, "rerank", lambda _question, chunks: chunks)
    course, _ = make_course_with_lessons(db)
    return db, course.id, tmp_path


def _ingest(env, topic: str) -> str:
    db, course_id, tmp_path = env
    doc = CourseDocument(course_id=course_id, filename=f"{topic}.md", size=1,
                         status="processing", processing_stage="queued")
    db.add(doc)
    db.commit()
    doc_id, filename = doc.id, doc.filename
    path = tmp_path / "uploads" / course_id / f"{doc_id}_{filename}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {topic}\n\n" + _TOPICS[topic] * 30, encoding="utf-8")
    pipeline.run(document_id=doc_id, course_id=course_id, filename=filename, file_path=str(path))
    return doc_id


async def _retrieved_documents(course_id: str, question: str, dense: list[dict]) -> set[str]:
    client = MagicMock()
    client.post = AsyncMock(return_value=httpx.Response(
        200, json={"chunks": dense}, request=httpx.Request("POST", "http://qvac/retrieve")))
    context, reranked = await retriever.unified_retrieval(question, course_id, question, client=client)
    return {c.anchor.doc_id for c in context + reranked}


def _dense(doc_id: str) -> dict:
    return {"chunk_id": f"{doc_id}_dense", "content": "Miners.", "score": 0.9, "doc_id": doc_id}


def test_deletion_removes_the_document_from_bm25_and_disk(env):
    db, course_id, tmp_path = env
    mining, wallets, lightning = (_ingest(env, topic) for topic in _TOPICS)
    assert hybrid_search.bm25_search("hashing", course_id, 5)

    assert document_service.delete_document(db, mining)

    assert hybrid_search.bm25_search("hashing", course_id, 5) == []
    _, ids, corpus = hybrid_search.load_bm25_index(course_id)
    assert ids == list(corpus)
    assert {entry["doc_id"] for entry in corpus.values()} == {wallets, lightning}
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and mining in p.read_text(errors="ignore") + p.name]


def test_deleting_the_last_document_leaves_no_index(env):
    db, course_id, tmp_path = env
    doc_id = _ingest(env, "mining")
    document_service.delete_document(db, doc_id)
    assert hybrid_search.load_bm25_index(course_id) is None
    left = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert all(p.stat().st_size == 0 for p in left), left  # only the lock file


@pytest.mark.asyncio
async def test_vectors_left_by_a_failed_qvac_deletion_are_not_served(env, caplog):
    db, course_id, _ = env
    mining, wallets = _ingest(env, "mining"), _ingest(env, "wallets")
    dense = [_dense(mining), _dense(wallets), _dense("")]
    assert await _retrieved_documents(course_id, "miners", dense) == {mining, wallets, ""}

    assert document_service.delete_document(db, mining)  # QVAC is down
    assert "QVAC did not confirm" in caplog.text

    assert await _retrieved_documents(course_id, "miners", dense) == {wallets, ""}


@pytest.mark.asyncio
async def test_leftover_vectors_do_not_take_the_place_of_valid_chunks(env, monkeypatch):
    _, course_id, _ = env
    # BM25 scores a term above zero only when most of the corpus lacks it.
    _, wallets, _ = (_ingest(env, topic) for topic in _TOPICS)
    monkeypatch.setattr(retriever, "_TOP_K_RETRIEVE", 2)
    dense = [{**_dense("deleted"), "chunk_id": f"x{i}"} for i in range(3)]
    assert await _retrieved_documents(course_id, "seed", dense) == {wallets}


@pytest.mark.asyncio
async def test_a_shared_text_is_cited_from_the_document_that_still_exists(env):
    """A file deleted while QVAC was down, then uploaded again: QVAC still names the first copy."""
    _, course_id, _ = env
    mining, wallets, _ = (_ingest(env, topic) for topic in _TOPICS)
    copy = {**_dense(mining), "page": 2}
    dense = [{**_dense("deleted"), "page": 1, "shared_with": [copy]}, _dense(wallets)]

    client = MagicMock()
    client.post = AsyncMock(return_value=httpx.Response(
        200, json={"chunks": dense}, request=httpx.Request("POST", "http://qvac/retrieve")))
    _, cited = await retriever.unified_retrieval("unrelated", course_id, "unrelated", client=client)

    assert {(c.chunk_id, c.anchor.doc_id, c.anchor.page) for c in cited} == {
        (f"{mining}_dense", mining, 2), (f"{wallets}_dense", wallets, None)}


def test_course_cache_is_cleared_by_deletion_ingest_and_reindex(env, monkeypatch):
    db, course_id, _ = env
    cleared = []
    monkeypatch.setattr(cache_service, "invalidate_course", lambda cid: cleared.append(cid) or 0)
    doc_id = _ingest(env, "mining")
    assert cleared == [course_id]
    pipeline.reindex_qvac(doc_id, course_id)
    assert cleared == [course_id] * 2
    document_service.delete_document(db, doc_id)
    assert cleared == [course_id] * 3


def test_document_deleted_during_its_ingest_leaves_nothing_behind(env, monkeypatch):
    db, course_id, tmp_path = env

    def delete_meanwhile(jsonl_path, workspace, rebuild=False):
        document_service.delete_document(db, jsonl_path.name.split("_")[0])
        return "indexed"

    monkeypatch.setattr(pipeline, "_qvac_ingest", delete_meanwhile)
    removed = MagicMock()
    monkeypatch.setattr(document_service, "_qvac_delete_workspace_chunks", removed)

    _ingest(env, "mining")

    assert hybrid_search.load_bm25_index(course_id) is None
    assert not list(tmp_path.rglob("*_contingency.jsonl"))
    assert db.query(ChunkParent).filter(ChunkParent.course_id == course_id).count() == 0
    assert removed.call_count == 2  # the deletion, then the ingest's own clean-up


def test_concurrent_updates_of_the_bm25_files_lose_no_document(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "QVAC_INGEST_DIR", tmp_path)
    load = json.load

    def slow_load(f):
        data = load(f)
        time.sleep(0.02)
        return data

    monkeypatch.setattr(pipeline.json, "load", slow_load)

    def chunk(doc_id):
        return {"id": f"{doc_id}_c", "text": doc_id, "citation_label": "", "citation_page": 1,
                "citation_section": "", "doc_id": doc_id}

    pipeline._build_bm25_index([chunk("deleted")], "C", "deleted")
    with ThreadPoolExecutor(5) as pool:
        jobs = [pool.submit(pipeline._build_bm25_index, [chunk(f"d{i}")], "C", f"d{i}") for i in range(4)]
        jobs.append(pool.submit(pipeline._build_bm25_index, [], "C", "deleted"))
        for job in jobs:
            job.result()

    corpus = json.loads((tmp_path / "C_corpus.json").read_text())
    assert {c["doc_id"] for c in corpus.values()} == {f"d{i}" for i in range(4)}
