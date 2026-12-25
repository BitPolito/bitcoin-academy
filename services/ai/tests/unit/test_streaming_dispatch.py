"""SSE streaming paths — study_service.stream_dispatch and chat_service.stream_answer.

These were the least-covered code in the service layer (~53-54% on the coverage
audit) despite streaming being the primary interaction path for most study
actions. Every fallback here matters: a student watching a live response has
no way to tell "the model produced nothing" from "the network call never
returned" — both must try buffered generation rather than hang or emit an
empty stream. When that fails too, see test_study_stream_interruption.py.

The QVAC client's `.stream()` is used as an async context manager, which is a
different mocking shape from `.post()` — `_FakeStream` below reproduces just
enough of httpx's `Response.aiter_lines()` contract to drive it.
"""
import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.schemas.study_schemas import StudyAction
from app.services import chat_service, study_service

_CITATIONS_SENTINEL = "\x00CITATIONS\x00"
COURSE_ID = "course-1"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class _FakeStreamResponse:
    """Minimal stand-in for the httpx streaming response used by aiter_lines()."""

    def __init__(self, lines: list[str], status_error: Exception | None = None):
        self._lines = lines
        self._status_error = status_error

    def raise_for_status(self):
        if self._status_error:
            raise self._status_error

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class _FakeStreamContext:
    """Reproduces `async with client.stream(...) as resp:` for a fixed sequence
    of SSE lines, or raises on entry to simulate a connection failure."""

    def __init__(self, lines: list[str] | None = None, connect_error: Exception | None = None,
                 status_error: Exception | None = None):
        self._lines = lines or []
        self._connect_error = connect_error
        self._status_error = status_error

    def __call__(self, *args, **kwargs):
        return self

    async def __aenter__(self):
        if self._connect_error:
            raise self._connect_error
        return _FakeStreamResponse(self._lines, self._status_error)

    async def __aexit__(self, *exc):
        return False


def _sse(token: str) -> str:
    return f"data: {json.dumps(token)}"


def _qvac_json_response(payload: dict) -> MagicMock:
    resp = MagicMock()
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


async def _drain(gen):
    return [chunk async for chunk in gen]


def _pack_with_one_chunk():
    """Generation only runs on retrieved evidence, so streaming tests need one."""
    from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk, EvidencePack

    chunk = EvidenceChunk(
        chunk_id="c1", text="source passage", score=0.9,
        anchor=CitationAnchor(doc_id="DOC1", doc_name="notes.pdf", section="", page=1,
                              slide=None, chunk_id="c1", chunk_type="paragraph"),
    )
    return EvidencePack(
        query="q", action="explain", chunks=[chunk], total_candidates=1,
        ordering=[0], deduped_passages=["source passage"],
    )


# ---------------------------------------------------------------------------
# study_service.stream_dispatch
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_study_partial_stream_failure_is_reported_and_not_cached():
    from app.core.errors import ExternalServiceError

    async def broken_stream(*args, **kwargs):
        yield "Partial answer"
        raise httpx.ReadError("private upstream address")

    chunks = []
    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as cache, \
         patch.object(study_service, "_retrieve_multi", return_value=("", _pack_with_one_chunk())), \
         patch.object(study_service, "_stream_generate", side_effect=broken_stream):
        with pytest.raises(ExternalServiceError, match="Answer interrupted. Please retry."):
            async for chunk in study_service.stream_dispatch("Explain the source", COURSE_ID, StudyAction.EXPLAIN):
                chunks.append(chunk)
    assert chunks == ["Partial answer"]
    cache.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", [[], [_sse("[ERROR] private upstream failure"), "data: [DONE]"]])
async def test_study_upstream_partial_stream_requires_successful_completion(ending):
    client = MagicMock()
    client.stream = _FakeStreamContext(lines=[_sse("Partial answer"), *ending])
    chunks = []
    with patch.object(study_service, "_qvac_gen_client", client):
        with pytest.raises(httpx.HTTPError):
            async for chunk in study_service._stream_generate(StudyAction.EXPLAIN, "question", "source"):
                chunks.append(chunk)
    assert chunks == ["Partial answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [
    StudyAction.EXPLAIN, StudyAction.QUIZ, StudyAction.ORAL, StudyAction.DERIVE,
    StudyAction.COMPARE, StudyAction.SUMMARIZE,
])
async def test_the_rule_on_citations_follows_the_question(action):
    client = MagicMock()
    client.post = AsyncMock(return_value=_qvac_json_response({"answer": "Text"}))
    client.stream = MagicMock(side_effect=_FakeStreamContext(lines=[_sse("Text"), "data: [DONE]"]))
    with patch.object(study_service, "_qvac_gen_client", client):
        await study_service._generate(action, "question", "source")
        assert [t async for t in study_service._stream_generate(action, "question", "source")] == ["Text"]
    rule = "" if action == StudyAction.SUMMARIZE else "\n\nCite the passage of every claim as [ref_N]."
    for call in (client.post, client.stream):
        assert call.call_args.kwargs["json"]["question"] == f"question{rule}"


@pytest.mark.asyncio
async def test_stream_dispatch_rejects_a_too_short_query():
    with pytest.raises(ValueError):
        await _drain(study_service.stream_dispatch("hi", COURSE_ID, StudyAction.EXPLAIN))


@pytest.mark.asyncio
async def test_stream_dispatch_serves_a_cache_hit_as_a_single_burst_without_retrieval():
    """A cache hit must short-circuit before any retrieval call — the whole
    point of the cache is to skip the expensive path entirely."""
    cached_payload = {"answer": "cached explanation", "citations": [{"snippet": "s"}]}

    retrieval_calls = []

    async def _fake_multi(*args, **kwargs):
        retrieval_calls.append(args)
        raise AssertionError("retrieval must not run on a cache hit")

    with patch("app.services.cache_service.get_cached", return_value=cached_payload), \
         patch("app.services.cache_service.set_cached"), \
         patch.object(study_service, "_retrieve_multi", side_effect=_fake_multi):
        chunks = await _drain(
            study_service.stream_dispatch("Explain proof of work", COURSE_ID, StudyAction.EXPLAIN)
        )

    assert chunks[0] == "cached explanation"
    assert chunks[1].startswith(_CITATIONS_SENTINEL)
    assert json.loads(chunks[1][len(_CITATIONS_SENTINEL):]) == cached_payload["citations"]
    assert retrieval_calls == []


@pytest.mark.asyncio
async def test_stream_dispatch_does_not_generate_without_evidence():
    """With an empty evidence pack a streaming action must not call the model:
    the answer would be ungrounded and presented as course material."""
    from app.schemas.evidence_pack import EvidencePack

    empty_pack = EvidencePack(
        query="q", action="explain", chunks=[], total_candidates=0,
        ordering=[], deduped_passages=[],
    )

    async def _fake_stream_generate(*args, **kwargs):
        yield "An ungrounded answer."

    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as mock_set, \
         patch.object(study_service, "_retrieve_multi", return_value=("", empty_pack)), \
         patch.object(study_service, "_stream_generate", side_effect=_fake_stream_generate) as mock_stream, \
         patch.object(study_service, "_generate", new_callable=AsyncMock,
                      return_value="An ungrounded answer.") as mock_gen:
        chunks = await _drain(
            study_service.stream_dispatch("this course material", COURSE_ID, StudyAction.EXPLAIN)
        )

    mock_stream.assert_not_called()
    mock_gen.assert_not_called()
    mock_set.assert_not_called()
    assert chunks[0] == "No relevant content found."
    assert json.loads(chunks[1][len(_CITATIONS_SENTINEL):]) == []


@pytest.mark.asyncio
async def test_stream_dispatch_buffers_retrieve_action_instead_of_streaming():
    """RETRIEVE needs the full parsed chunk list, not a token stream — it must
    never call QVAC /stream even though it is not excluded by generation_required."""
    from app.schemas.evidence_pack import EvidencePack

    empty_pack = EvidencePack(
        query="q", action="retrieve", chunks=[], total_candidates=0,
        ordering=[], deduped_passages=[],
    )
    stream_calls = []

    async def _fake_stream_generate(*args, **kwargs):
        stream_calls.append(args)
        yield "should not happen"

    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch.object(study_service, "_retrieve_multi", return_value=("", empty_pack)), \
         patch.object(study_service, "_stream_generate", side_effect=_fake_stream_generate):
        chunks = await _drain(
            study_service.stream_dispatch("What is a UTXO?", COURSE_ID, StudyAction.RETRIEVE)
        )

    assert stream_calls == []
    assert chunks[0] == "No relevant content found."


@pytest.mark.asyncio
@pytest.mark.parametrize(("action", "rag_only"), [(StudyAction.RETRIEVE, False), (StudyAction.EXPLAIN, True)])
async def test_streamed_sources_without_generation_name_their_passage(action, rag_only):
    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch.object(study_service, "_retrieve_multi", return_value=("", _pack_with_three_chunks())):
        chunks = await _drain(
            study_service.stream_dispatch("What is a UTXO?", COURSE_ID, action, rag_only=rag_only)
        )

    sources = json.loads(chunks[-1][len(_CITATIONS_SENTINEL):])
    assert [s["chunk_id"] for s in sources] == ["c1", "c2", "c3"]


@pytest.mark.asyncio
async def test_stream_dispatch_yields_tokens_progressively_for_a_streaming_action():
    from app.schemas.evidence_pack import EvidencePack

    pack = _pack_with_one_chunk()

    async def _fake_stream_generate(*args, **kwargs):
        for tok in ["Bitcoin ", "uses ", "proof of work."]:
            yield tok

    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch.object(study_service, "_retrieve_multi", return_value=("", pack)), \
         patch.object(study_service, "_stream_generate", side_effect=_fake_stream_generate):
        chunks = await _drain(
            study_service.stream_dispatch("Explain proof of work", COURSE_ID, StudyAction.EXPLAIN)
        )

    assert chunks[:3] == ["Bitcoin ", "uses ", "proof of work."]
    assert chunks[-1].startswith(_CITATIONS_SENTINEL)


def _pack_with_three_chunks():
    from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk, EvidencePack

    chunks = [
        EvidenceChunk(
            chunk_id=f"c{i}", text=f"passage {i}", score=0.9,
            anchor=CitationAnchor(doc_id="DOC1", doc_name="notes.pdf", section="", page=i,
                                  slide=None, chunk_id=f"c{i}", chunk_type="paragraph"),
        )
        for i in (1, 2, 3)
    ]
    return EvidencePack(
        query="q", action="summarize", chunks=chunks, total_candidates=3,
        ordering=[0, 1, 2], deduped_passages=[c.text for c in chunks],
    )


@pytest.mark.asyncio
async def test_stream_dispatch_renumbers_streamed_citations_to_match_the_sources():
    """#264: the client shows streamed text as is and numbers the sources from 1,
    so markers must be renumbered while streaming, even when split across tokens."""
    async def _fake_stream_generate(*args, **kwargs):
        for tok in ["Halving [re", "f_3] and fees [ref_", "1]. Again [REF_3], bad [ref_9]."]:
            yield tok

    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as cache, \
         patch.object(study_service, "_retrieve_multi", return_value=("", _pack_with_three_chunks())), \
         patch.object(study_service, "_stream_generate", side_effect=_fake_stream_generate):
        chunks = await _drain(
            study_service.stream_dispatch("Summarize the halving", COURSE_ID, StudyAction.SUMMARIZE)
        )

    streamed = "".join(chunks[:-1])
    assert streamed == "Halving [ref_1] and fees [ref_2]. Again [ref_1], bad [ref_9]."
    sources = json.loads(chunks[-1][len(_CITATIONS_SENTINEL):])
    assert [s["snippet"] for s in sources] == ["passage 3", "passage 1"]
    assert [s["chunk_id"] for s in sources] == ["c3", "c1"]
    assert cache.call_args.args[2]["answer"] == streamed


@pytest.mark.asyncio
async def test_stream_dispatch_flushes_a_trailing_partial_marker():
    async def _fake_stream_generate(*args, **kwargs):
        for tok in ["See [ref_2]", " and [ref"]:
            yield tok

    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch.object(study_service, "_retrieve_multi", return_value=("", _pack_with_three_chunks())), \
         patch.object(study_service, "_stream_generate", side_effect=_fake_stream_generate):
        chunks = await _drain(
            study_service.stream_dispatch("Summarize the halving", COURSE_ID, StudyAction.SUMMARIZE)
        )

    assert "".join(chunks[:-1]) == "See [ref_1] and [ref"


@pytest.mark.asyncio
async def test_stream_dispatch_buffered_fallback_yields_the_renumbered_text():
    async def _empty_stream(*args, **kwargs):
        return
        yield  # pragma: no cover — makes this an async generator

    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch.object(study_service, "_retrieve_multi", return_value=("", _pack_with_three_chunks())), \
         patch.object(study_service, "_stream_generate", side_effect=_empty_stream), \
         patch.object(study_service, "_generate", new=AsyncMock(return_value="Fees [ref_2].")):
        chunks = await _drain(
            study_service.stream_dispatch("Summarize the halving", COURSE_ID, StudyAction.SUMMARIZE)
        )

    assert chunks[0] == "Fees [ref_1]."
    sources = json.loads(chunks[-1][len(_CITATIONS_SENTINEL):])
    assert [s["snippet"] for s in sources] == ["passage 2"]


@pytest.mark.asyncio
async def test_stream_dispatch_falls_back_to_buffered_generate_when_the_stream_yields_nothing():
    """QVAC /stream returning zero tokens (connection dropped, empty response)
    must not leave the student staring at a blank answer."""
    from app.schemas.evidence_pack import EvidencePack

    pack = _pack_with_one_chunk()

    async def _empty_stream(*args, **kwargs):
        return
        yield  # pragma: no cover — makes this an async generator

    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch.object(study_service, "_retrieve_multi", return_value=("", pack)), \
         patch.object(study_service, "_stream_generate", side_effect=_empty_stream), \
         patch.object(study_service, "_generate", new=AsyncMock(return_value="buffered fallback")):
        chunks = await _drain(
            study_service.stream_dispatch("Explain proof of work", COURSE_ID, StudyAction.EXPLAIN)
        )

    assert chunks[0] == "buffered fallback"
    assert chunks[-1].startswith(_CITATIONS_SENTINEL)


@pytest.mark.asyncio
async def test_stream_dispatch_streams_quiz_tokens_progressively():
    """#327 regression: QUIZ used to be forced into a fully-buffered path
    (`_generate()` then a single yield) even on /study/stream, so the client
    never saw live tokens for it. It must now stream exactly like EXPLAIN."""
    pack = _pack_with_one_chunk()

    async def _fake_stream_generate(*args, **kwargs):
        for tok in ["Q: What is a UTXO?\n", "A) ...\n", "Answer: A"]:
            yield tok

    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch.object(study_service, "_retrieve_multi", return_value=("", pack)), \
         patch.object(study_service, "_stream_generate", side_effect=_fake_stream_generate) as mock_stream:
        chunks = await _drain(
            study_service.stream_dispatch("Quiz me", COURSE_ID, StudyAction.QUIZ)
        )

    mock_stream.assert_called_once()
    assert chunks[:3] == ["Q: What is a UTXO?\n", "A) ...\n", "Answer: A"]
    assert chunks[-1].startswith(_CITATIONS_SENTINEL)


# ---------------------------------------------------------------------------
# chat_service.stream_answer
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_chat_stream_serves_a_cache_hit_without_calling_retrieval():
    cached_payload = {"answer": "cached chat answer", "citations": []}

    with patch("app.services.cache_service.get_cached", return_value=cached_payload), \
         patch("app.services.cache_service.set_cached"), \
         patch.object(chat_service, "_retrieve_and_rank", new=AsyncMock(
             side_effect=AssertionError("must not be called on a cache hit"))):
        chunks = await _drain(chat_service.stream_answer("What is Bitcoin?", COURSE_ID))

    assert chunks[0] == "cached chat answer"
    assert chunks[1].startswith("\x00CITATIONS\x00")


@pytest.mark.asyncio
async def test_chat_stream_reports_retrieval_failure_and_stops():
    """This is what a student sees when QVAC is not running."""
    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.rag.query_rewriter.expand_query", new=AsyncMock(side_effect=lambda q: q)), \
         patch.object(chat_service, "_retrieve_and_rank",
                       new=AsyncMock(side_effect=httpx.ConnectError("refused"))):
        chunks = await _drain(chat_service.stream_answer("What is Bitcoin?", COURSE_ID))

    # Marked as an error, so that the page offers Retry.
    assert len(chunks) == 1
    assert chunks[0].startswith("[ERROR] ") and "search service is not available" in chunks[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("lines", [["data: [DONE]"], ['data: "\\n"', "data: [DONE]"]])
async def test_chat_stream_with_an_empty_answer_ends_with_an_error(lines):
    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as cache, \
         patch("app.rag.query_rewriter.expand_query", new=AsyncMock(side_effect=lambda q: q)), \
         patch.object(chat_service, "_retrieve_and_rank",
                       new=AsyncMock(return_value=([{"label": "d", "text": "t"}], []))), \
         patch.object(chat_service, "_client") as mock_client:
        mock_client.stream = _FakeStreamContext(lines=lines)
        mock_client.post = AsyncMock(return_value=_qvac_json_response({"answer": ""}))
        chunks = await _drain(chat_service.stream_answer("What is Bitcoin?", COURSE_ID))
        buffered = await chat_service.answer("What is Bitcoin?", COURSE_ID)

    assert "".join(chunks).strip() == "[ERROR] The answer could not be generated."
    assert buffered.answer == "No answer is available."
    cache.assert_not_called()


@pytest.mark.asyncio
async def test_chat_stream_without_model_and_passages_ends_with_an_error():
    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as cache, \
         patch("app.rag.query_rewriter.expand_query", new=AsyncMock(side_effect=lambda q: q)), \
         patch.object(chat_service, "_retrieve_and_rank", new=AsyncMock(return_value=([], []))), \
         patch.object(chat_service, "_client") as mock_client:
        mock_client.stream = _FakeStreamContext(connect_error=httpx.ConnectError("stream down"))
        mock_client.post = AsyncMock(side_effect=httpx.ConnectError("down"))
        chunks = await _drain(chat_service.stream_answer("What is Bitcoin?", COURSE_ID))

    assert chunks == ["[ERROR] The answer could not be generated."]
    cache.assert_not_called()


@pytest.mark.asyncio
async def test_chat_stream_falls_back_to_buffered_generate_when_stream_endpoint_is_down():
    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch("app.rag.query_rewriter.expand_query", new=AsyncMock(side_effect=lambda q: q)), \
         patch.object(chat_service, "_retrieve_and_rank",
                       new=AsyncMock(return_value=([{"label": "d", "text": "t"}], []))), \
         patch.object(chat_service, "_client") as mock_client:
        mock_client.stream = _FakeStreamContext(connect_error=httpx.ConnectError("stream down"))
        mock_client.post = AsyncMock(
            return_value=_qvac_json_response({"answer": "buffered chat answer"})
        )
        chunks = await _drain(chat_service.stream_answer("What is Bitcoin?", COURSE_ID))

    assert chunks[0] == "buffered chat answer"


@pytest.mark.asyncio
async def test_chat_stream_treats_an_error_token_as_a_stream_failure():
    """QVAC returns [ERROR] ... as a regular SSE token rather than an HTTP
    error when the LLM is busy — this must be recognised and trigger fallback,
    not be shown to the student as if it were the answer."""
    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch("app.rag.query_rewriter.expand_query", new=AsyncMock(side_effect=lambda q: q)), \
         patch.object(chat_service, "_retrieve_and_rank",
                       new=AsyncMock(return_value=([{"label": "d", "text": "t"}], []))), \
         patch.object(chat_service, "_client") as mock_client:
        mock_client.stream = _FakeStreamContext(
            lines=[_sse("[ERROR] model busy"), "data: [DONE]"]
        )
        mock_client.post = AsyncMock(
            return_value=_qvac_json_response({"answer": "buffered after error token"})
        )
        chunks = await _drain(chat_service.stream_answer("What is Bitcoin?", COURSE_ID))

    # An error after the first token is covered in tests/integration/test_chat_api.py.
    assert chunks[0] == "buffered after error token"


@pytest.mark.asyncio
async def test_chat_stream_falls_back_to_a_raw_source_snippet_when_everything_fails():
    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch("app.rag.query_rewriter.expand_query", new=AsyncMock(side_effect=lambda q: q)), \
         patch.object(chat_service, "_retrieve_and_rank", new=AsyncMock(
             return_value=([{"label": "d", "text": "raw retrieved passage"}], []))), \
         patch.object(chat_service, "_client") as mock_client:
        mock_client.stream = _FakeStreamContext(connect_error=httpx.ConnectError("down"))
        mock_client.post = AsyncMock(side_effect=httpx.ConnectError("generate also down"))
        chunks = await _drain(chat_service.stream_answer("What is Bitcoin?", COURSE_ID))

    assert "raw retrieved passage" in chunks[0]
    assert "could not be generated" in chunks[0]
