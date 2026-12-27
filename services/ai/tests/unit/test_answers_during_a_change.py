"""Answers that must not be given again: from old material (#466, #510) or without a model (#425)."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.schemas.study_schemas import StudyAction
from app.services import cache_service, chat_service, study_service
from app.services.chat_service import Citation
from tests.unit.test_chat_cache import _model
from tests.unit.test_study_service import _make_pack
from tests.unit.test_token_blacklist import FakeRedis

QUESTION = "What is mining?"


async def _chat(question=QUESTION):
    return (await chat_service.answer(question, "course")).answer


async def _chat_stream():
    return "".join([piece async for piece in chat_service.stream_answer(QUESTION, "course")])


async def _study():
    return (await study_service.dispatch(QUESTION, "course", StudyAction.EXPLAIN)).answer


async def _study_stream():
    return "".join([p async for p in study_service.stream_dispatch(QUESTION, "course", StudyAction.EXPLAIN)])


@pytest.fixture
def searches(monkeypatch):
    """Every search finds a passage. A test can change the material during the next one."""
    redis = FakeRedis()
    monkeypatch.setattr(cache_service, "_ENABLED", True)
    monkeypatch.setattr(cache_service, "_redis_client", lambda *_: redis)
    monkeypatch.setattr("app.rag.query_rewriter.expand_query", AsyncMock(side_effect=lambda q: q))
    during: list = []
    done: list = []

    def _search(result):
        done.append(1)
        if during:
            during.pop()()
        return result

    async def _tokens(*_args):
        yield "Miners add blocks [ref_1]."

    monkeypatch.setattr(chat_service, "_retrieve_and_rank", AsyncMock(
        side_effect=lambda *_: _search(([{"label": "a.pdf", "text": "passage"}], [Citation("passage", 0.9)]))))
    monkeypatch.setattr(study_service, "_retrieve_multi", AsyncMock(
        side_effect=lambda *_: _search(("", _make_pack()))))
    monkeypatch.setattr(study_service, "_generate", AsyncMock(return_value="Miners add blocks [ref_1]."))
    monkeypatch.setattr(study_service, "_stream_generate", _tokens)
    _model(monkeypatch)
    return SimpleNamespace(done=done, during=during)


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", [_chat, _chat_stream, _study, _study_stream])
async def test_an_answer_begun_before_a_change_is_not_given_after_it(searches, ask):
    searches.during.append(lambda: cache_service.invalidate_course("course"))
    await ask()
    await ask()
    assert len(searches.done) == 2, "the answer from the old material was given again"
    await ask()
    assert len(searches.done) == 2, "the answer from the new material was not kept"


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", [_chat, _chat_stream, _study, _study_stream])
@pytest.mark.parametrize("notice", cache_service.LLM_OFF_NOTICES)
async def test_the_notice_of_a_model_switched_off_is_not_given_after_it_is_on(
    searches, monkeypatch, ask, notice
):
    text = f"{notice} Most relevant passage found: [ref_1]"

    async def _tokens(*_args):
        yield text

    async def _search(*_args):
        searches.done.append(1)
        return [{"label": "a.pdf", "text": text}], [Citation("passage", 0.9)]

    monkeypatch.setattr(chat_service, "_retrieve_and_rank", _search)
    monkeypatch.setattr(study_service, "_generate", AsyncMock(return_value=text))
    monkeypatch.setattr(study_service, "_stream_generate", _tokens)
    assert notice in await ask()
    await ask()
    assert len(searches.done) == 2


def test_the_notices_are_those_of_the_qvac_service():
    source = (Path(__file__).parents[4] / "workers/qvac-service/src/query.js").read_text(encoding="utf-8")
    assert all(notice in source for notice in cache_service.LLM_OFF_NOTICES)


@pytest.mark.asyncio
async def test_a_chat_message_cannot_become_the_answer_of_an_action(searches):
    await _chat(f"explain:{QUESTION}")
    await _chat(f"{QUESTION} [action:explain]")
    await _study()
    assert len(searches.done) == 3
