"""What the chat keeps in the answer cache, and who can get it back."""
from json import dumps
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.services import cache_service, chat_service
from app.services.chat_service import Citation

QUESTION = "Can you explain more?"
HISTORY = [{"role": "user", "content": "my own words"}]


class _Stream:
    """A QVAC stream that sends these lines, or cannot be opened."""

    def __init__(self, lines):
        self.lines = lines

    async def __aenter__(self):
        if self.lines is None:
            raise httpx.ConnectError("down")
        return self

    async def __aexit__(self, *_exc):
        return False

    def raise_for_status(self):
        pass

    async def aiter_lines(self):
        for line in self.lines:
            yield line


@pytest.fixture
def store(monkeypatch):
    """The cache as a dictionary, with a retrieval that always finds one passage."""
    entries = {}
    monkeypatch.setattr(cache_service, "get_cached", lambda q, c: entries.get((q, c)))
    monkeypatch.setattr(cache_service, "set_cached", lambda q, c, a: entries.update({(q, c): a}))
    monkeypatch.setattr("app.rag.query_rewriter.expand_query", AsyncMock(side_effect=lambda q: q))

    async def retrieve(*_args):
        return [{"label": "a.pdf", "text": "the passage"}], [Citation("the passage", 0.9)]

    monkeypatch.setattr(chat_service, "_retrieve_and_rank", retrieve)
    return entries


def _model(monkeypatch, *, down=False):
    """A model that repeats its whole context, or that is not reachable."""
    client = MagicMock()

    async def post(_url, json):
        if down:
            raise httpx.ConnectError("down")
        response = MagicMock()
        response.json.return_value = {"answer": " / ".join(b["text"] for b in json["context"])}
        return response

    def stream(_method, _url, json, **_options):
        if down:
            return _Stream(None)
        return _Stream([*(f"data: {dumps(b['text'])}" for b in json["context"]), "data: [DONE]"])

    client.post, client.stream = post, stream
    monkeypatch.setattr(chat_service, "_client", client)


async def _answer(history=None):
    return (await chat_service.answer(QUESTION, "course", history)).answer


async def _stream(history=None):
    return "".join([piece async for piece in chat_service.stream_answer(QUESTION, "course", history)])


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", [_answer, _stream])
async def test_an_answer_that_depends_on_a_conversation_stays_in_it(store, monkeypatch, ask):
    _model(monkeypatch)
    assert "my own words" in await ask(HISTORY)
    assert store == {}
    assert "my own words" not in await ask()


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", [_answer, _stream])
async def test_a_follow_up_does_not_get_the_stored_answer(store, monkeypatch, ask):
    _model(monkeypatch)
    first = await ask()
    assert len(store) == 1
    assert await ask() == first
    assert "my own words" in await ask(HISTORY)


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", [_answer, _stream])
@pytest.mark.parametrize("history", [None, HISTORY])
async def test_without_the_model_the_reader_gets_a_passage_and_nothing_is_stored(
    store, monkeypatch, ask, history
):
    _model(monkeypatch, down=True)
    text = await ask(history)
    assert "the passage" in text.split("\x00")[0]
    assert "my own words" not in text
    assert store == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", [_answer, _stream])
async def test_an_answer_without_sources_is_not_stored(store, monkeypatch, ask):
    async def retrieve(*_args):
        return [{"label": "a.pdf", "text": "the passage"}], []

    monkeypatch.setattr(chat_service, "_retrieve_and_rank", retrieve)
    _model(monkeypatch)
    assert await ask()
    assert store == {}
