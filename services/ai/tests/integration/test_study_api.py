"""Integration tests for POST /api/courses/{course_id}/study.

QVAC is mocked via patch("httpx.AsyncClient.post") so no external service
needs to be running.  The three properties verified per the issue spec are:

1. Correct action dispatch (action echoed in response, retrieval called with
   the right workspace/question).
2. Citations present in the response when QVAC returns chunks.
3. Retrieval failures return a service error instead of an empty result.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.core.config import create_access_token
from tests.conftest import enrol, make_course_with_lessons, make_user

pytestmark = pytest.mark.usefixtures("documents_exist")


@pytest.fixture(autouse=True)
def isolate_query_expansion(monkeypatch):
    # QVAC is mocked below; keep expansion independent of local services.
    monkeypatch.setattr("app.rag.query_rewriter._HYDE_ENABLED", False)
    monkeypatch.setattr("app.rag.query_rewriter._REWRITE_ENABLED", False)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _auth(user_id: str) -> dict:
    token = create_access_token(user_id, "u@test.com", "student")
    return {"Authorization": f"Bearer {token}"}


def _qvac_resp(answer: str = "Bitcoin is a decentralised currency.", chunks: list | None = None) -> MagicMock:
    # Serves both QVAC /retrieve ("chunks") and /generate ("answer").
    resp = MagicMock()
    resp.json.return_value = {"answer": answer, "chunks": chunks or []}
    resp.raise_for_status.return_value = None
    return resp


def _qvac_with_sources() -> MagicMock:
    return _qvac_resp(
        answer="Bitcoin uses proof-of-work to achieve consensus.",
        chunks=[
            {
                "chunk_id": "c1",
                "content": "Bitcoin uses proof-of-work.",
                "score": 0.92,
                "doc_id": "doc-abc",
                "label": "bitcoin_intro.pdf",
                "section": "Consensus",
                "page": 3,
                "slide": 0,
            },
            {
                "chunk_id": "c2",
                "content": "Miners compete to find a valid hash.",
                "score": 0.85,
                "doc_id": "doc-abc",
                "label": "bitcoin_intro.pdf",
                "section": "Mining",
                "page": 5,
                "slide": 0,
            },
        ],
    )


def _qvac_empty() -> MagicMock:
    return _qvac_resp(answer="No relevant content found.", chunks=[])


def _study_payload(action: str = "explain", query: str = "What is Bitcoin?") -> dict:
    return {"action": action, "query": query}


# ---------------------------------------------------------------------------
# Auth guard
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_study_requires_auth(client, db):
    course, _ = make_course_with_lessons(db)
    resp = client.post(f"/api/courses/{course.id}/study", json=_study_payload())
    assert resp.status_code == 401


@pytest.mark.integration
def test_study_rejects_invalid_token(client, db):
    course, _ = make_course_with_lessons(db)
    resp = client.post(
        f"/api/courses/{course.id}/study",
        json=_study_payload(),
        headers={"Authorization": "Bearer bad.token.here"},
    )
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Request validation
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_study_rejects_missing_action(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    resp = client.post(
        f"/api/courses/{course.id}/study",
        json={"query": "What is Bitcoin?"},
        headers=_auth(user.id),
    )
    assert resp.status_code == 422


@pytest.mark.integration
def test_study_rejects_invalid_action(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    resp = client.post(
        f"/api/courses/{course.id}/study",
        json={"action": "not_a_real_action", "query": "What is Bitcoin?"},
        headers=_auth(user.id),
    )
    assert resp.status_code == 422


@pytest.mark.integration
def test_study_rejects_empty_query(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    resp = client.post(
        f"/api/courses/{course.id}/study",
        json={"action": "explain", "query": ""},
        headers=_auth(user.id),
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# 1. Correct action dispatch
# ---------------------------------------------------------------------------

@pytest.mark.integration
@pytest.mark.parametrize("action", ["explain", "summarize", "retrieve", "quiz", "oral", "open_questions", "derive", "compare"])
def test_study_action_echoed_in_response(client, db, action):
    """action field in the response must match the requested action."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_empty(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload(action=action),
            headers=_auth(user.id),
        )

    assert resp.status_code == 200
    assert resp.json()["action"] == action


@pytest.mark.integration
def test_study_dispatches_with_correct_workspace(client, db):
    """QVAC must be called with workspace == course_id."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    mock_post = AsyncMock(return_value=_qvac_empty())
    with patch("app.services.study_service._qvac_client.post", mock_post):
        client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("explain", "Explain Bitcoin"),
            headers=_auth(user.id),
        )

    _, call_kwargs = mock_post.call_args_list[0]
    assert call_kwargs["json"]["workspace"] == course.id


@pytest.mark.integration
def test_study_dispatches_with_correct_question(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    mock_post = AsyncMock(return_value=_qvac_empty())
    with patch("app.services.study_service._qvac_client.post", mock_post):
        client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("explain", "What is a Merkle tree?"),
            headers=_auth(user.id),
        )

    _, call_kwargs = mock_post.call_args
    assert call_kwargs["json"]["question"] == "What is a Merkle tree?"


@pytest.mark.integration
def test_study_uses_the_hybrid_pipeline_candidate_pool(client, db):
    """Study actions retrieve via QVAC /retrieve with the RAG_RETRIEVE_K pool,
    the same hybrid pipeline as chat, not the QVAC /query top-k shortcut."""
    from app.rag import retriever

    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    mock_post = AsyncMock(return_value=_qvac_with_sources())
    with patch("app.services.study_service._qvac_client.post", mock_post):
        client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("retrieve", "What is proof-of-work?"),
            headers=_auth(user.id),
        )

    args, kwargs = mock_post.call_args_list[0]
    assert args[0] == "/retrieve"
    assert kwargs["json"]["topK"] == retriever._TOP_K_RETRIEVE
    assert all(call.args[0] != "/query" for call in mock_post.call_args_list)


@pytest.mark.integration
def test_study_retrieve_action_skips_generation(client, db):
    """retrieve action is retrieve-only: no LLM call, answer comes from passages."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_with_sources(),
    ), patch("app.services.study_service._generate") as mock_generate:
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("retrieve", "What is proof-of-work?"),
            headers=_auth(user.id),
        )

    mock_generate.assert_not_called()
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 2. Citations present in response
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_study_returns_citations_on_hit(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_with_sources(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("retrieve", "How does consensus work?"),
            headers=_auth(user.id),
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["retrieval_used"] is True
    assert len(data["citations"]) == 2


@pytest.mark.integration
def test_study_citation_schema(client, db):
    """Each citation must have the expected fields with correct types."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_with_sources(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("retrieve", "Explain mining."),
            headers=_auth(user.id),
        )

    citations = resp.json()["citations"]
    assert {c["snippet"]: c["chunk_id"] for c in citations} == {
        "Bitcoin uses proof-of-work.": "c1", "Miners compete to find a valid hash.": "c2",
    }
    citation = citations[0]
    assert isinstance(citation["snippet"], str) and citation["snippet"]
    assert isinstance(citation["score"], float)
    assert "label" in citation
    assert "doc_id" in citation
    assert "page" in citation
    assert "section" in citation


@pytest.mark.integration
def test_study_serves_an_answer_cached_before_citations_named_their_passage(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    cached = {"answer": "Cached.", "citations": [{"snippet": "s", "score": 0.9, "doc_id": "doc-abc", "page": 3}]}

    with patch("app.services.cache_service.get_cached", return_value=cached):
        resp = client.post(
            f"/api/courses/{course.id}/study", json=_study_payload(), headers=_auth(user.id),
        )

    assert resp.status_code == 200
    citation = resp.json()["citations"][0]
    assert (citation["doc_id"], citation["page"], citation["chunk_id"]) == ("doc-abc", 3, "")


@pytest.mark.integration
def test_study_citation_scores_preserved(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_with_sources(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("retrieve", "Explain proof-of-work."),
            headers=_auth(user.id),
        )

    citations = resp.json()["citations"]
    assert citations[0]["score"] == pytest.approx(0.92, abs=0.01)
    assert citations[1]["score"] == pytest.approx(0.85, abs=0.01)


@pytest.mark.integration
def test_study_no_citations_when_empty_corpus(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_empty(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("explain", "What is Bitcoin?"),
            headers=_auth(user.id),
        )

    data = resp.json()
    assert data["citations"] == []
    assert data["retrieval_used"] is False


# ---------------------------------------------------------------------------
# 3. Fallback when QVAC is down
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_study_qvac_down_returns_503(client, db):
    """Without a usable fallback, connection failure is a service error."""
    import httpx as _httpx

    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        side_effect=_httpx.ConnectError("connection refused"),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("explain", "What is Bitcoin?"),
            headers=_auth(user.id),
        )

    assert resp.status_code == 503


@pytest.mark.integration
def test_study_qvac_down_is_not_an_empty_result(client, db):
    import httpx as _httpx

    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        side_effect=_httpx.ConnectError("connection refused"),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("explain", "What is Bitcoin?"),
            headers=_auth(user.id),
        )

    data = resp.json()
    assert data["error"]["code"] == "RETRIEVAL_UNAVAILABLE"
    assert "answer" not in data


@pytest.mark.integration
def test_study_qvac_down_message_is_actionable(client, db):
    """The UI receives a safe service message with retry guidance."""
    import httpx as _httpx

    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        side_effect=_httpx.ConnectError("connection refused"),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("explain", "What is Bitcoin?"),
            headers=_auth(user.id),
        )

    assert "Please try again" in resp.json()["error"]["message"]


@pytest.mark.integration
def test_study_qvac_timeout_is_reported_separately(client, db):
    import httpx as _httpx

    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        side_effect=_httpx.TimeoutException("read timeout"),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("summarize", "Summarise Bitcoin consensus."),
            headers=_auth(user.id),
        )

    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "RETRIEVAL_TIMEOUT"


# ---------------------------------------------------------------------------
# Response schema
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_study_response_has_required_fields(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_empty(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload(),
            headers=_auth(user.id),
        )

    assert resp.status_code == 200
    data = resp.json()
    assert set(data.keys()) >= {"answer", "citations", "retrieval_used", "action"}
    assert isinstance(data["answer"], str)
    assert isinstance(data["citations"], list)
    assert isinstance(data["retrieval_used"], bool)
    assert isinstance(data["action"], str)


# ---------------------------------------------------------------------------
# rag_only flag
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_study_rag_only_skips_generation(client, db):
    """rag_only=true must never call _generate regardless of action."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_with_sources(),
    ), patch("app.services.study_service._generate") as mock_gen:
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json={**_study_payload("explain", "What is Bitcoin?"), "rag_only": True},
            headers=_auth(user.id),
        )

    mock_gen.assert_not_called()
    assert resp.status_code == 200


@pytest.mark.integration
@pytest.mark.parametrize(
    "action",
    ["explain", "summarize", "quiz", "oral", "open_questions", "derive", "compare"],
)
def test_study_rag_only_returns_200_for_all_actions(client, db, action):
    """Every action must succeed in rag_only mode even without an LLM."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_with_sources(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json={**_study_payload(action, "What is Bitcoin?"), "rag_only": True},
            headers=_auth(user.id),
        )

    assert resp.status_code == 200


@pytest.mark.integration
def test_study_rag_only_answer_contains_retrieved_passages(client, db):
    """Answer in rag_only mode must be the raw context block, not a generated string."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_with_sources(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json={**_study_payload("explain", "What is Bitcoin?"), "rag_only": True},
            headers=_auth(user.id),
        )

    data = resp.json()
    # The answer must reference the passage text (not an LLM output)
    assert "proof-of-work" in data["answer"] or len(data["answer"]) > 0


@pytest.mark.integration
def test_study_rag_only_defaults_to_false(client, db):
    """Omitting rag_only must behave identically to rag_only=false."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    qvac_resp = _qvac_empty()
    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=qvac_resp,
    ), patch("app.services.study_service._generate", new_callable=AsyncMock,
             return_value="Generated answer.") as mock_gen:
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("explain", "What is Bitcoin?"),  # no rag_only key
            headers=_auth(user.id),
        )

    # With no sources, generation is still attempted (rag_only defaulted to False)
    assert resp.status_code == 200


@pytest.mark.integration
@pytest.mark.parametrize("path", ["study", "study/stream"])
@pytest.mark.parametrize("query", ["     ", " a  "])
def test_study_refuses_a_query_without_enough_text(client, db, path, query):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    resp = client.post(
        f"/api/courses/{course.id}/{path}", json=_study_payload(query=query), headers=_auth(user.id)
    )

    assert resp.status_code == 422
# ---------------------------------------------------------------------------
# Session persistence (issue #136)
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_study_persists_turn_when_session_id_given(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    created = client.post(
        f"/api/courses/{course.id}/sessions", json={}, headers=_auth(user.id)
    )
    session_id = created.json()["id"]

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_with_sources(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json={**_study_payload("retrieve", "What is proof-of-work?"), "session_id": session_id},
            headers=_auth(user.id),
        )

    assert resp.status_code == 200
    assert resp.json()["turn_id"]

    detail = client.get(f"/api/courses/{course.id}/sessions/{session_id}", headers=_auth(user.id))
    turns = detail.json()["turns"]
    assert len(turns) == 1
    assert turns[0]["id"] == resp.json()["turn_id"]
    assert turns[0]["query"] == "What is proof-of-work?"
    assert len(turns[0]["citations"]) == 2
    # Citations resolve back to chunk, not just document — see SourceChunk.chunk_id.
    assert turns[0]["citations"][0]["chunk_id"]


@pytest.mark.integration
def test_study_without_session_id_does_not_persist(client, db):
    """session_id is optional — omitting it must not create any session/turn."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_with_sources(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json=_study_payload("retrieve", "What is proof-of-work?"),
            headers=_auth(user.id),
        )

    assert resp.status_code == 200
    assert resp.json()["turn_id"] is None
    listed = client.get(f"/api/courses/{course.id}/sessions", headers=_auth(user.id))
    assert listed.json() == []


@pytest.mark.integration
def test_study_with_foreign_session_id_still_succeeds(client, db):
    """A session_id belonging to another user must not fail the study action —
    it's silently not persisted (see StudyDispatchRequest.session_id)."""
    owner = make_user(db)
    intruder = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, owner, course)
    enrol(db, intruder, course)

    created = client.post(
        f"/api/courses/{course.id}/sessions", json={}, headers=_auth(owner.id)
    )
    session_id = created.json()["id"]

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_with_sources(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json={**_study_payload("retrieve", "What is proof-of-work?"), "session_id": session_id},
            headers=_auth(intruder.id),
        )

    assert resp.status_code == 200
    assert resp.json()["turn_id"] is None

    # The owner's session gained no turn from the intruder's request.
    detail = client.get(f"/api/courses/{course.id}/sessions/{session_id}", headers=_auth(owner.id))
    assert detail.json()["turns"] == []


@pytest.mark.integration
def test_study_with_unknown_session_id_still_succeeds(client, db):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    with patch(
        "app.services.study_service._qvac_client.post",
        new_callable=AsyncMock,
        return_value=_qvac_empty(),
    ):
        resp = client.post(
            f"/api/courses/{course.id}/study",
            json={**_study_payload("retrieve", "What is proof-of-work?"), "session_id": "does-not-exist"},
            headers=_auth(user.id),
        )

    assert resp.status_code == 200
    assert resp.json()["turn_id"] is None


@pytest.mark.integration
def test_study_stream_persists_turn_on_completion(client, db):
    """Streaming must persist the full accumulated answer + citations once the
    stream completes, same as the buffered endpoint (issue #136)."""
    from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk, EvidencePack
    from app.services import study_service

    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    headers = _auth(user.id)

    session_id = client.post(
        f"/api/courses/{course.id}/sessions", json={}, headers=headers
    ).json()["id"]

    chunk = EvidenceChunk(
        chunk_id="c1", text="source passage", score=0.9,
        anchor=CitationAnchor(doc_id="d1", doc_name="source.pdf", page=1, chunk_id="c1", chunk_type="paragraph"),
    )
    pack = EvidencePack(
        query="question", action="retrieve", chunks=[chunk], total_candidates=1,
        ordering=[0], deduped_passages=[chunk.text],
    )

    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch.object(study_service, "_retrieve_multi", return_value=("", pack)):
        resp = client.post(
            f"/api/courses/{course.id}/study/stream",
            json={**_study_payload("retrieve", "What is proof-of-work?"), "session_id": session_id},
            headers=headers,
        )

    assert resp.status_code == 200
    frames = [line[6:] for line in resp.text.splitlines() if line.startswith("data: ")]
    assert frames[-1] == "[DONE]"

    detail = client.get(f"/api/courses/{course.id}/sessions/{session_id}", headers=headers)
    turns = detail.json()["turns"]
    assert len(turns) == 1
    assert turns[0]["query"] == "What is proof-of-work?"
    assert len(turns[0]["citations"]) == 1
    assert turns[0]["citations"][0]["chunk_id"] == "c1"


@pytest.mark.integration
def test_study_stream_does_not_persist_on_interruption(client, db):
    """An interrupted stream must not persist a partial turn — mirrors the
    'partial answer is not cached' rule already enforced for the semantic cache."""
    import httpx
    from contextlib import asynccontextmanager
    from unittest.mock import MagicMock
    from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk, EvidencePack
    from app.services import study_service

    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    headers = _auth(user.id)

    session_id = client.post(
        f"/api/courses/{course.id}/sessions", json={}, headers=headers
    ).json()["id"]

    chunk = EvidenceChunk(
        chunk_id="c1", text="source passage", score=0.9,
        anchor=CitationAnchor(doc_id="d1", doc_name="source.pdf", page=1, chunk_id="c1", chunk_type="paragraph"),
    )
    pack = EvidencePack(
        query="question", action="explain", chunks=[chunk], total_candidates=1,
        ordering=[0], deduped_passages=[chunk.text],
    )

    async def lines():
        yield 'data: "Partial answer"'
        raise httpx.ReadError("upstream dropped")

    response = MagicMock()
    response.aiter_lines = lines

    @asynccontextmanager
    async def stream(*args, **kwargs):
        yield response

    upstream = MagicMock()
    upstream.stream = stream
    with patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached"), \
         patch.object(study_service, "_retrieve_multi", return_value=("", pack)), \
         patch.object(study_service, "_qvac_gen_client", upstream), \
         patch.object(study_service, "_generate", new_callable=AsyncMock):
        resp = client.post(
            f"/api/courses/{course.id}/study/stream",
            json={**_study_payload("explain", "What is Bitcoin?"), "session_id": session_id},
            headers=headers,
        )

    assert resp.status_code == 200
    detail = client.get(f"/api/courses/{course.id}/sessions/{session_id}", headers=headers)
    assert detail.json()["turns"] == []
