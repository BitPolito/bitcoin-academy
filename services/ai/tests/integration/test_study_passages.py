"""What the model reads for a study action, from the search to the prompt (#483).

Database, retrieval, expansion and budget are real; only the models are stubs.
"""
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.db import session as db_session
from app.db.models import ChunkParent, CourseDocument
from app.schemas.study_schemas import StudyAction
from app.services import evidence_pack_service, qvac_router, reranker, study_service
from tests.conftest import make_course_with_lessons


_PROSE = "Miners compete to extend the longest valid chain with every new block they find. "  # 14 words


def _prose(words: int) -> str:
    return _PROSE * (words // 14)


@pytest.fixture
def course_with_passages(db, monkeypatch):
    """A course with *parents* sections of *words* words, each found through *children* passages."""

    @contextmanager
    def db_context():
        yield db

    monkeypatch.setattr(db_session, "get_db_context", db_context)
    monkeypatch.setattr(reranker, "rerank", lambda _question, chunks: chunks)
    monkeypatch.setattr(reranker, "mmr_select", lambda chunks, top_k: chunks[:top_k])
    course, _ = make_course_with_lessons(db)
    doc = CourseDocument(course_id=course.id, filename="lecture.pdf", size=1,
                         status="ready", processing_stage="done")
    db.add(doc)
    db.commit()

    def build(parents: int, words: int, children: int = 1) -> tuple[str, list[dict]]:
        found = []
        for p in range(parents):
            parent_id = f"{doc.id}_p{p:04d}"
            db.add(ChunkParent(id=parent_id, doc_id=doc.id, course_id=course.id,
                               text=f"parent{p} " + _prose(words)))
            found += [{"chunk_id": f"{parent_id}_c{c:04d}", "doc_id": doc.id, "label": doc.filename,
                       "content": f"child{p}-{c} " + _prose(150), "score": 0.9 - p / 10}
                      for c in range(children)]
        db.commit()
        return course.id, found

    return build


async def _passages(course_id: str, found: list[dict], question="What is mining?",
                    action=StudyAction.EXPLAIN):
    client = AsyncMock()
    client.post.return_value = httpx.Response(
        200, json={"chunks": found}, request=httpx.Request("POST", "http://qvac/retrieve"))
    route = qvac_router.Route(task_type="retrieval", target="local", base_url="http://qvac", model="")
    with patch.object(qvac_router, "resolve_async", AsyncMock(return_value=route)), \
         patch.object(study_service, "_retrieval_client_for", return_value=client), \
         patch("app.rag.query_rewriter.expand_query", AsyncMock(side_effect=lambda q: q)):
        _, pack = await study_service._retrieve_multi(question, course_id, action)
    return pack


@pytest.mark.integration
@pytest.mark.parametrize("words", [600, 1200])
async def test_every_selected_passage_reaches_the_model(course_with_passages, words):
    pack = await _passages(*course_with_passages(parents=5, words=words))

    assert [t.split("-")[0].split()[0].replace("child", "parent") for t in pack.deduped_passages] == [
        f"parent{p}" for p in range(5)
    ]
    assert pack.deduped_passages[0].startswith("parent0")
    assert sum(len(t) // 4 for t in pack.deduped_passages) <= evidence_pack_service._MAX_TOKENS
    # The sources that the student sees stay the short passages.
    assert all(c.text.startswith("child") for c in pack.chunks)


@pytest.mark.integration
async def test_two_passages_of_a_section_do_not_repeat_it(course_with_passages):
    pack = await _passages(*course_with_passages(parents=1, words=600, children=2))

    assert [t.split()[0] for t in pack.deduped_passages] == ["parent0", "child0-1"]


@pytest.mark.integration
async def test_a_comparison_counts_the_expanded_text_once(course_with_passages):
    course_id, found = course_with_passages(parents=5, words=1200)
    pack = await _passages(course_id, found, "Compare mining with staking", StudyAction.COMPARE)

    assert len(pack.deduped_passages) == 3  # both sides find the same three best passages
    assert sum(len(t) // 4 for t in pack.deduped_passages) <= evidence_pack_service._MAX_TOKENS
