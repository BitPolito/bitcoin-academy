"""Failed Study generation must end visibly in failure, not success (#289, #316)."""
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk, EvidencePack
from app.services import study_service
from tests.conftest import enrol, make_course_with_lessons, make_user
from tests.integration.test_study_api import _auth, _study_payload


def _pack() -> EvidencePack:
    chunk = EvidenceChunk(
        chunk_id="c1", text="source passage", score=0.9,
        anchor=CitationAnchor(doc_id="d1", doc_name="source.pdf", page=1, chunk_id="c1", chunk_type="paragraph"),
    )
    return EvidencePack(
        query="question", action="explain", chunks=[chunk], total_candidates=1,
        ordering=[0], deduped_passages=[chunk.text],
    )


@pytest.mark.parametrize("ending", ["disconnect", "eof", "error_frame"])
def test_interrupted_study_stream_emits_safe_error_and_done(client, db, ending):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    pack = _pack()

    async def lines():
        yield 'data: "Partial answer"'
        if ending == "disconnect":
            raise httpx.ReadError("private upstream address")
        if ending == "error_frame":
            yield 'data: "[ERROR] private upstream address"'
            yield 'data: [DONE]'

    response = MagicMock()
    response.aiter_lines = lines

    @asynccontextmanager
    async def stream(*args, **kwargs):
        yield response

    upstream = MagicMock()
    upstream.stream = stream
    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as cache, \
         patch.object(study_service, "_retrieve_multi", return_value=("", pack)), \
         patch.object(study_service, "_qvac_gen_client", upstream), \
         patch.object(study_service, "_generate", new_callable=AsyncMock) as fallback:
        result = client.post(
            f"/api/courses/{course.id}/study/stream",
            json=_study_payload(), headers=_auth(user.id),
        )

    frames = [line[6:] for line in result.text.splitlines() if line.startswith("data: ")]
    assert frames[-1] == "[DONE]"
    assert [json.loads(frame) for frame in frames[:-1]] == [
        "Partial answer", "[ERROR] Answer interrupted. Please retry.",
    ]
    assert "private" not in result.text
    assert "CITATIONS" not in result.text
    cache.assert_not_called()
    fallback.assert_not_called()


@pytest.mark.parametrize("generate", [
    pytest.param({"side_effect": httpx.ReadTimeout("private upstream address")}, id="timeout"),
    pytest.param({"return_value": httpx.Response(
        200, json={"answer": ""}, request=httpx.Request("POST", "http://qvac/generate"))}, id="empty"),
])
@pytest.mark.parametrize("path", ["study", "study/stream"])
def test_failed_generation_is_reported_not_answered_with_sources(client, db, path, generate):
    """#316: source passages must not be presented as the generated answer."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    upstream = MagicMock()
    # A refused stream is retried with /generate; a hung one is not (test_slow_generations.py).
    upstream.stream.side_effect = httpx.ConnectError("private upstream address")
    upstream.post = AsyncMock(**generate)
    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as cache, \
         patch.object(study_service, "_retrieve_multi", return_value=("", _pack())), \
         patch.object(study_service, "_qvac_gen_client", upstream):
        result = client.post(
            f"/api/courses/{course.id}/{path}",
            json=_study_payload(action="derive"), headers=_auth(user.id),
        )

    message = "Answer generation failed. Please try again."
    if path == "study":
        assert result.status_code == 503
        assert message in result.text
        assert "GENERATION_FAILED" in result.text
    else:
        frames = [line[6:] for line in result.text.splitlines() if line.startswith("data: ")]
        assert frames[-1] == "[DONE]"
        assert [json.loads(frame) for frame in frames[:-1]] == [f"[ERROR] {message}"]
    assert "private" not in result.text
    assert "source passage" not in result.text
    cache.assert_not_called()
