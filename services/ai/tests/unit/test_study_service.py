"""Unit tests for app.services.study_service.

Covers _parse_citations(), _generate(), _route() with/without rag_only, and dispatch().
All QVAC HTTP calls are mocked; no external services needed.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.core.errors import ExternalServiceError
from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk, EvidencePack
from app.schemas.study_schemas import StudyAction
from app.services import study_service
from app.services.study_service import (
    DispatchResult,
    SourceChunk,
    _parse_citations,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_chunk(chunk_id: str = "c1", text: str = "Bitcoin is peer-to-peer cash.",
                score: float = 0.9) -> EvidenceChunk:
    return EvidenceChunk(
        chunk_id=chunk_id,
        text=text,
        score=score,
        anchor=CitationAnchor(
            doc_id="DOC1",
            doc_name="whitepaper.pdf",
            section="Intro",
            page=1,
            slide=None,
            chunk_id=chunk_id,
            chunk_type="paragraph",
        ),
    )


def _make_pack(chunks: list[EvidenceChunk] | None = None, query: str = "What is Bitcoin?") -> EvidencePack:
    _chunks = chunks or [_make_chunk("c1"), _make_chunk("c2", text="Mining secures the chain.")]
    return EvidencePack(
        query=query,
        action="explain",
        chunks=_chunks,
        total_candidates=len(_chunks),
        ordering=list(range(len(_chunks))),
        deduped_passages=[c.text for c in _chunks],
    )


def _make_httpx_resp(json_data: dict, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.json.return_value = json_data
    resp.status_code = status_code
    resp.raise_for_status = MagicMock()
    return resp


# ---------------------------------------------------------------------------
# _parse_citations
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_parse_citations_extracts_referenced_chunks():
    pack = _make_pack()
    text = "Bitcoin [ref_1] was described in 2008. Mining [ref_2] keeps it secure."
    remapped_text, result = _parse_citations(text, pack)
    assert len(result) == 2
    assert result[0].snippet == pack.chunks[0].text
    assert result[1].snippet == pack.chunks[1].text


@pytest.mark.unit
def test_parse_citations_returns_empty_when_no_markers():
    pack = _make_pack()
    text = "Bitcoin is interesting but no citations here."
    remapped_text, result = _parse_citations(text, pack)
    # No [ref_N] markers -> no unrelated chunks attached (#291)
    assert result == []


@pytest.mark.unit
def test_parse_citations_deduplicates_repeated_refs():
    pack = _make_pack()
    text = "[ref_1] is cited again in [ref_1]."
    remapped_text, result = _parse_citations(text, pack)
    assert len(result) == 1
    assert result[0].snippet == pack.chunks[0].text


@pytest.mark.unit
def test_parse_citations_ignores_out_of_range_refs():
    pack = _make_pack()
    text = "See [ref_99] for details."  # out of range
    remapped_text, result = _parse_citations(text, pack)
    # No valid ref found -> no unrelated chunks attached (#291)
    assert result == []


@pytest.mark.unit
def test_parse_citations_ref_is_one_based():
    chunks = [_make_chunk("c1", "First chunk."), _make_chunk("c2", "Second chunk.")]
    pack = _make_pack(chunks=chunks)
    text = "The second passage [ref_2] covers mining."
    remapped_text, result = _parse_citations(text, pack)
    assert len(result) == 1
    assert result[0].snippet == "Second chunk."


@pytest.mark.unit
def test_parse_citations_preserves_anchor_metadata():
    pack = _make_pack()
    text = "See [ref_1]."
    remapped_text, result = _parse_citations(text, pack)
    src = result[0]
    assert src.label == "whitepaper.pdf"
    assert src.page == 1
    assert src.doc_id == "DOC1"


# ---------------------------------------------------------------------------
# _generate
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.unit
async def test_generate_calls_qvac_generate_endpoint():
    resp = _make_httpx_resp({"answer": "Bitcoin uses proof-of-work."})
    with patch("app.services.study_service._qvac_gen_client") as mock_client:
        mock_client.post = AsyncMock(return_value=resp)
        from app.services.study_service import _generate
        result = await _generate(StudyAction.EXPLAIN, "What is PoW?", "[ref_1] context text")

    mock_client.post.assert_awaited_once()
    call_args = mock_client.post.call_args
    assert call_args[0][0] == "/generate"
    payload = call_args[1]["json"]
    assert payload["question"].startswith("What is PoW?")
    assert payload["context"][0]["text"] == "[ref_1] context text"
    assert "systemPrompt" in payload
    assert result == "Bitcoin uses proof-of-work."


@pytest.mark.asyncio
@pytest.mark.unit
async def test_generate_passes_action_specific_system_prompt():
    resp = _make_httpx_resp({"answer": "Q1..."})
    with patch("app.services.study_service._qvac_gen_client") as mock_client:
        mock_client.post = AsyncMock(return_value=resp)
        from app.services.study_service import _generate, _SYSTEM_PROMPTS
        await _generate(StudyAction.QUIZ, "Quiz me.", "some context")

    payload = mock_client.post.call_args[1]["json"]
    assert payload["systemPrompt"] == _SYSTEM_PROMPTS[StudyAction.QUIZ]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_generate_raises_on_qvac_http_error():
    import httpx
    with patch("app.services.study_service._qvac_gen_client") as mock_client:
        mock_client.post = AsyncMock(side_effect=httpx.ConnectError("refused"))
        from app.services.study_service import _generate
        with pytest.raises(ExternalServiceError, match="Answer generation failed"):
            await _generate(StudyAction.EXPLAIN, "question", "context")


@pytest.mark.asyncio
@pytest.mark.unit
async def test_generate_raises_on_empty_answer():
    resp = _make_httpx_resp({"answer": ""})
    with patch("app.services.study_service._qvac_gen_client") as mock_client:
        mock_client.post = AsyncMock(return_value=resp)
        from app.services.study_service import _generate
        with pytest.raises(ExternalServiceError, match="Answer generation failed"):
            await _generate(StudyAction.EXPLAIN, "question", "context")


# ---------------------------------------------------------------------------
# _route with rag_only
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.unit
async def test_route_rag_only_skips_generation():
    pack = _make_pack()
    with patch("app.services.study_service._retrieve", new_callable=AsyncMock, return_value=("raw", pack)), \
         patch("app.services.study_service._generate", new_callable=AsyncMock) as mock_gen, \
         patch("app.services.study_service.DispatchTrace") as _trace:
        trace = MagicMock()
        from app.services.study_service import _route, StudyAction
        result = await _route("What is Bitcoin?", "COURSE1", StudyAction.EXPLAIN, trace, rag_only=True)

    mock_gen.assert_not_called()
    assert isinstance(result, DispatchResult)
    assert result.retrieval_used is True


@pytest.mark.asyncio
@pytest.mark.unit
async def test_route_rag_only_answer_is_context_block():
    pack = _make_pack()
    expected_block = pack.context_block()
    with patch("app.services.study_service._retrieve", new_callable=AsyncMock, return_value=("raw", pack)):
        trace = MagicMock()
        from app.services.study_service import _route
        result = await _route("Q", "COURSE1", StudyAction.EXPLAIN, trace, rag_only=True)

    assert result.answer == expected_block


@pytest.mark.asyncio
@pytest.mark.unit
async def test_route_rag_only_false_calls_generation():
    pack = _make_pack()
    with patch("app.services.study_service._retrieve", new_callable=AsyncMock, return_value=("", pack)), \
         patch("app.services.study_service._generate", new_callable=AsyncMock, return_value="Generated answer.") as mock_gen:
        trace = MagicMock()
        from app.services.study_service import _route
        result = await _route("Q", "COURSE1", StudyAction.EXPLAIN, trace, rag_only=False)

    mock_gen.assert_awaited_once()
    assert result.answer == "Generated answer."


@pytest.mark.asyncio
@pytest.mark.unit
async def test_route_retrieve_action_never_calls_generation():
    pack = _make_pack()
    with patch("app.services.study_service._retrieve", new_callable=AsyncMock, return_value=("raw", pack)), \
         patch("app.services.study_service._generate", new_callable=AsyncMock) as mock_gen:
        trace = MagicMock()
        from app.services.study_service import _route
        await _route("Q", "COURSE1", StudyAction.RETRIEVE, trace, rag_only=False)

    mock_gen.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_route_generation_fallback_to_raw_answer_when_pack_empty():
    from app.services.study_service import _route, _empty_pack
    # Use the service's actual empty pack builder to avoid the test fixture trap
    pack = _empty_pack("Q", StudyAction.EXPLAIN)

    with patch("app.services.study_service._retrieve_multi", new_callable=AsyncMock, return_value=("QVAC raw fallback", pack)), \
         patch("app.services.study_service._generate", new_callable=AsyncMock, return_value=None):
        trace = MagicMock()
        result = await _route("Q", "COURSE1", StudyAction.EXPLAIN, trace, rag_only=False)

    # Pack is empty, so it safely falls back to the raw answer
    assert result.answer == "QVAC raw fallback"
    assert trace.fallback_used is True

@pytest.mark.asyncio
@pytest.mark.unit
async def test_route_generation_fallback_to_default_error_when_all_empty():
    from app.services.study_service import _route, _empty_pack
    # Use the service's actual empty pack builder
    pack = _empty_pack("Q", StudyAction.EXPLAIN)

    with patch("app.services.study_service._retrieve_multi", new_callable=AsyncMock, return_value=("", pack)), \
         patch("app.services.study_service._generate", new_callable=AsyncMock, return_value=None):
        trace = MagicMock()
        result = await _route("Q", "COURSE1", StudyAction.EXPLAIN, trace, rag_only=False)

    # Absolute worst-case scenario yields the generic fallback string
    assert result.answer == "No relevant content found."
    assert trace.fallback_used is True


@pytest.mark.asyncio
@pytest.mark.unit
async def test_route_does_not_generate_without_evidence():
    """Study outputs must come only from retrieved evidence (specification 10).
    With an empty pack the model would answer from its own knowledge, and the
    UI would present that as course material."""
    from app.services.study_service import _route, _empty_pack
    pack = _empty_pack("this course material", StudyAction.EXPLAIN)

    with patch("app.services.study_service._retrieve_multi", new_callable=AsyncMock, return_value=("", pack)), \
         patch("app.services.study_service._generate", new_callable=AsyncMock,
               return_value="An ungrounded answer.") as mock_gen:
        trace = MagicMock()
        result = await _route("this course material", "COURSE1", StudyAction.EXPLAIN, trace)

    mock_gen.assert_not_called()
    assert result.answer == "No relevant content found."
    assert result.citations == []
    assert result.retrieval_used is False


@pytest.mark.asyncio
@pytest.mark.unit
async def test_dispatch_does_not_cache_a_no_evidence_result():
    """An empty result must not be cached: a document uploaded later has to be
    able to answer the same question."""
    with patch("app.services.study_service._route", new_callable=AsyncMock,
               return_value=DispatchResult(answer="No relevant content found.", citations=[],
                                           retrieval_used=False)), \
         patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as mock_set:
        from app.services.study_service import dispatch
        await dispatch("this course material", "COURSE1", StudyAction.EXPLAIN)

    mock_set.assert_not_called()


# ---------------------------------------------------------------------------
# dispatch
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.unit
async def test_dispatch_rag_only_propagated():
    pack = _make_pack()
    with patch("app.services.study_service._route", new_callable=AsyncMock,
               return_value=DispatchResult(answer="ok", citations=[], retrieval_used=True)) as mock_route, \
         patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"):
        from app.services.study_service import dispatch
        await dispatch("What is Bitcoin?", "COURSE1", StudyAction.EXPLAIN, rag_only=True)

    _, call_kwargs = mock_route.call_args
    assert call_kwargs.get("rag_only") is True


@pytest.mark.asyncio
@pytest.mark.unit
async def test_dispatch_rejects_short_query():
    from app.services.study_service import dispatch
    with pytest.raises(ValueError, match="too short"):
        await dispatch("ab", "COURSE1", StudyAction.EXPLAIN)


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize("topic", ["PoW", "UTXO", "SHA"])
async def test_dispatch_accepts_short_course_terms(topic):
    """Study actions take a topic; terms such as UTXO or PoW are valid ones."""
    with patch("app.services.study_service._route", new_callable=AsyncMock,
               return_value=DispatchResult(answer="ok", citations=[], retrieval_used=True)), \
         patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"):
        from app.services.study_service import dispatch
        result = await dispatch(topic, "COURSE1", StudyAction.EXPLAIN)

    assert result.answer == "ok"


@pytest.mark.unit
@pytest.mark.parametrize("topic", ["PoW", "UTXO"])
def test_study_request_accepts_short_course_terms(topic):
    from app.schemas.study_schemas import StudyDispatchRequest
    assert StudyDispatchRequest(query=topic, action=StudyAction.EXPLAIN).query == topic


@pytest.mark.unit
def test_study_request_rejects_a_two_character_query():
    from pydantic import ValidationError
    from app.schemas.study_schemas import StudyDispatchRequest
    with pytest.raises(ValidationError):
        StudyDispatchRequest(query="ab", action=StudyAction.EXPLAIN)


# ---------------------------------------------------------------------------
# Refusal & Unsupported Citation Suppression (Issue #291)
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_parse_citations_refusal_clears_citations():
    pack = _make_pack()

    text = "This specific point is not covered in the provided material. I cannot compare them."
    result_text, citations = _parse_citations(text, pack)

    assert result_text == text
    assert citations == []


@pytest.mark.asyncio
@pytest.mark.unit
async def test_stream_dispatch_refusal_clears_citations():
    from app.services.study_service import stream_dispatch, _CITATIONS_SENTINEL

    async def mock_stream(*args, **kwargs):
        yield "This specific point is not "
        yield "covered in the provided material."

    with patch("app.services.study_service._retrieve_multi", new_callable=AsyncMock) as mock_ret, \
         patch("app.services.study_service._stream_generate", mock_stream), \
         patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"):

        pack = _make_pack()
        mock_ret.return_value = ("", pack)

        gen = stream_dispatch("Compare X and Y", "COURSE1", StudyAction.COMPARE)
        outputs = [chunk async for chunk in gen]

        # The last chunk should be the sentinel payload containing exactly an empty JSON array
        assert outputs[-1] == _CITATIONS_SENTINEL + "[]"


@pytest.mark.unit
def test_parse_citations_partial_answer_preserves_and_renumbers_citations():
    """Partially supported answers keep cited sources and renumber markers (#291)."""
    chunks = [_make_chunk("c1", "Mining secures blocks."), _make_chunk("c2", "UTXOs are outputs.")]
    pack = _make_pack(chunks=chunks)
    text = (
        "UTXOs are outputs [ref_2]. Mining secures blocks [ref_1]. "
        "This specific point is not covered in the provided material."
    )
    remapped_text, result = _parse_citations(text, pack)
    assert "[ref_1]" in remapped_text
    assert "[ref_2]" in remapped_text
    assert remapped_text.startswith("UTXOs are outputs [ref_1].")
    assert len(result) == 2
    assert result[0].snippet == "UTXOs are outputs."
    assert result[1].snippet == "Mining secures blocks."


@pytest.mark.unit
def test_parse_citations_differently_worded_refusal_clears_citations():
    pack = _make_pack()
    text = "The provided material does not cover photosynthesis."
    remapped_text, result = _parse_citations(text, pack)
    assert remapped_text == text
    assert result == []


@pytest.mark.asyncio
@pytest.mark.unit
async def test_stream_dispatch_oral_refusal_clears_citations_and_skips_cache():
    from app.services.study_service import stream_dispatch, _CITATIONS_SENTINEL, _REFUSAL_SENTENCE

    async def mock_stream(*args, **kwargs):
        yield _REFUSAL_SENTENCE

    with patch("app.services.study_service._retrieve_multi", new_callable=AsyncMock) as mock_ret, \
         patch("app.services.study_service._stream_generate", mock_stream), \
         patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as mock_set_cached:

        mock_ret.return_value = ("", _make_pack())
        chunks = [
            c async for c in stream_dispatch(
                question="Explain photosynthesis in detail",
                course_id="course-1",
                action=StudyAction.ORAL,
            )
        ]

        assert chunks[0] == _REFUSAL_SENTENCE
        assert chunks[-1] == _CITATIONS_SENTINEL + "[]"
        mock_set_cached.assert_not_called()


@pytest.mark.unit
def test_parse_citations_falls_back_when_source_grounding_not_required():
    """Ungrounded actions (Open Questions, Summarize) keep pack chunks when marker-free."""
    pack = _make_pack()
    text = "1. How does difficulty adjustment maintain a 10-minute block interval?"
    remapped_text, result = _parse_citations(text, pack, source_grounding_required=False)
    assert remapped_text == text
    assert len(result) == len(pack.chunks)
    assert [s.snippet for s in result] == [c.text for c in pack.chunks]


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize("action", [StudyAction.OPEN_QUESTIONS, StudyAction.SUMMARIZE])
async def test_dispatch_ungrounded_actions_without_markers_keep_sources_and_cache(action):
    from app.services.study_service import dispatch

    pack = _make_pack()
    answer_text = "1. Why does Bitcoin adjust mining difficulty every 2016 blocks?"

    with patch("app.services.study_service._retrieve_multi", new_callable=AsyncMock, return_value=("", pack)), \
         patch("app.services.study_service._generate", new_callable=AsyncMock, return_value=answer_text), \
         patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as mock_set_cached:

        result = await dispatch(
            question="Generate study notes about Bitcoin mining",
            course_id="course-1",
            action=action,
        )

        assert result.answer == answer_text
        assert len(result.citations) == len(pack.chunks)
        assert result.retrieval_used is True
        mock_set_cached.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize("action", [StudyAction.OPEN_QUESTIONS, StudyAction.SUMMARIZE])
async def test_stream_dispatch_ungrounded_actions_without_markers_keep_sources_and_cache(action):
    import json
    from app.services.study_service import stream_dispatch, _CITATIONS_SENTINEL

    pack = _make_pack()

    async def mock_stream(*args, **kwargs):
        yield "1. Why does Bitcoin adjust mining difficulty "
        yield "every 2016 blocks?"

    with patch("app.services.study_service._retrieve_multi", new_callable=AsyncMock, return_value=("", pack)), \
         patch("app.services.study_service._stream_generate", mock_stream), \
         patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as mock_set_cached:

        chunks = [
            c async for c in stream_dispatch(
                question="Generate study notes about Bitcoin mining",
                course_id="course-1",
                action=action,
            )
        ]

        assert "".join(chunks[:-1]) == "1. Why does Bitcoin adjust mining difficulty every 2016 blocks?"
        assert chunks[-1].startswith(_CITATIONS_SENTINEL)
        citations = json.loads(chunks[-1][len(_CITATIONS_SENTINEL):])
        assert len(citations) == len(pack.chunks)
        assert [c["snippet"] for c in citations] == [c.text for c in pack.chunks]
        mock_set_cached.assert_called_once()
        cached_payload = mock_set_cached.call_args[0][2]
        assert cached_payload["retrieval_used"] is True
        assert len(cached_payload["citations"]) == len(pack.chunks)


# ---------------------------------------------------------------------------
# Inference-ladder routing — issue #160
# ---------------------------------------------------------------------------
# _generate/_retrieve must resolve their endpoint via qvac_router.resolve()
# with an appropriate task_type, rather than a QVAC_SERVICE_URL read baked
# in at import time.

@pytest.mark.asyncio
@pytest.mark.unit
async def test_generate_quiz_action_resolves_quiz_plan_task_type():
    from app.services import study_service, qvac_router

    with patch.object(qvac_router, "resolve_async", new_callable=AsyncMock) as mock_resolve:
        mock_resolve.return_value = qvac_router.Route(
            task_type="quiz_plan", target="server", base_url="http://server:2", model="m",
        )
        with patch.object(study_service, "_gen_client_for") as mock_client_for:
            mock_client_for.return_value.post = AsyncMock(
                return_value=_make_httpx_resp({"answer": "Q1..."})
            )
            await study_service._generate(StudyAction.QUIZ, "Quiz me.", "ctx")

    mock_resolve.assert_awaited_once_with("quiz_plan")
    mock_client_for.assert_called_once_with("http://server:2")


@pytest.mark.asyncio
@pytest.mark.unit
async def test_generate_non_quiz_action_resolves_content_gen_task_type():
    from app.services import study_service, qvac_router

    with patch.object(qvac_router, "resolve_async", new_callable=AsyncMock) as mock_resolve:
        mock_resolve.return_value = qvac_router.Route(
            task_type="content_gen", target="server", base_url="http://server:2", model="m",
        )
        with patch.object(study_service, "_gen_client_for") as mock_client_for:
            mock_client_for.return_value.post = AsyncMock(
                return_value=_make_httpx_resp({"answer": "answer"})
            )
            await study_service._generate(StudyAction.EXPLAIN, "What is PoW?", "ctx")

    mock_resolve.assert_awaited_once_with("content_gen")
    mock_client_for.assert_called_once_with("http://server:2")


@pytest.mark.asyncio
@pytest.mark.unit
async def test_retrieve_resolves_retrieval_task_type():
    from app.services import study_service, qvac_router

    with patch.object(qvac_router, "resolve_async", new_callable=AsyncMock) as mock_resolve, \
         patch("app.rag.query_rewriter.expand_query", new_callable=AsyncMock, return_value="q"), \
         patch("app.services.study_service.unified_retrieval", new_callable=AsyncMock,
               return_value=([], [])):
        mock_resolve.return_value = qvac_router.Route(
            task_type="retrieval", target="local", base_url="http://local:1", model="",
        )
        await study_service._retrieve("What is Bitcoin?", "COURSE1", StudyAction.EXPLAIN)

    mock_resolve.assert_awaited_once_with("retrieval")


@pytest.mark.unit
def test_gen_client_for_returns_new_client_for_diverging_base_url():
    from app.services import study_service

    client_a = study_service._gen_client_for("http://server-a:1")
    client_b = study_service._gen_client_for("http://server-b:2")
    assert client_a is not client_b
    assert client_a is study_service._gen_client_for("http://server-a:1")


# ---------------------------------------------------------------------------
# _retrieve_multi
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.parametrize("question,searches", [
    ("Compare Bitcoin UTXO model with Ethereum account model",
     ["Bitcoin UTXO model", "Ethereum account model"]),
    ("What is the difference between SegWit and Taproot?", ["SegWit", "Taproot"]),
    ("choose between proof of work and proof of stake", ["proof of work", "proof of stake"]),
    ("SegWit vs Taproot", ["SegWit", "Taproot"]),
    ("How does Bitcoin compare with gold and silver?", ["Bitcoin", "gold and silver"]),
    ("How does proof of work compare to proof of stake?", ["proof of work", "proof of stake"]),
    ("How does SegWit differ from Taproot?", ["SegWit", "Taproot"]),
    ("Derive the block reward after four halvings", ["Derive the block reward after four halvings"]),
])
async def test_a_comparison_searches_each_side_once(question, searches):
    pack = _make_pack()
    with patch.object(study_service, "_retrieve", new_callable=AsyncMock, return_value=("", pack)) as search:
        await study_service._retrieve_multi(question, "course-1", StudyAction.COMPARE)

    assert [call.args[0] for call in search.await_args_list] == searches


@pytest.mark.unit
@pytest.mark.parametrize("long_text", ["long " * 300, "long " * 2000])
async def test_both_sides_of_a_comparison_keep_evidence(long_text):
    """Even when one side has long passages that all score higher."""
    segwit = _make_pack([_make_chunk(f"segwit-{i}", long_text, score=0.9) for i in range(6)])
    taproot = _make_pack([_make_chunk(f"taproot-{i}", "Taproot.", score=0.2) for i in range(6)])
    with patch.object(study_service, "_retrieve", side_effect=[("", segwit), ("", taproot)]), \
         patch("app.services.reranker.rerank", side_effect=lambda query, chunks: chunks), \
         patch("app.services.parent_expansion.expand_to_parents", side_effect=lambda chunks: chunks):
        _, pack = await study_service._retrieve_multi("SegWit vs Taproot", "course-1", StudyAction.COMPARE)

    kept = [chunk.chunk_id.split("-")[0] for chunk in pack.chunks]
    assert kept.count("segwit") >= 1
    assert kept.count("taproot") == 3


@pytest.mark.unit
async def test_the_only_side_with_evidence_keeps_all_of_it():
    found = _make_pack([_make_chunk(f"c{i}") for i in range(6)])
    empty = study_service._empty_pack("Taproot", StudyAction.COMPARE)
    with patch.object(study_service, "_retrieve", side_effect=[("", found), ("", empty)]), \
         patch("app.services.reranker.rerank", side_effect=lambda query, chunks: chunks), \
         patch("app.services.parent_expansion.expand_to_parents", side_effect=lambda chunks: chunks):
        _, pack = await study_service._retrieve_multi("SegWit vs Taproot", "course-1", StudyAction.COMPARE)

    assert len(pack.chunks) == 6
