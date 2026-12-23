"""Issue #328: the QVAC worker is up but its models are still loading.

The worker listens from the first second and answers 503 until a model is
ready. The API must tell this apart from an outage and from a permanent
failure, and must never cache what it answered in the meantime.
"""
import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.services import chat_service, qvac_router, qvac_structured, study_service
from app.workers import pipeline
from tests.conftest import enrol, make_course_with_lessons, make_user
from tests.integration.test_study_api import _auth, _study_payload
from tests.unit.test_study_service import _make_pack

pytestmark = pytest.mark.integration


def _not_ready(path: str = "/generate") -> httpx.Response:
    return httpx.Response(
        503,
        json={"error": "The language model is still loading.", "code": "MODELS_NOT_READY"},
        request=httpx.Request("POST", f"http://qvac{path}"),
    )


def _worker_not_ready() -> MagicMock:
    """A QVAC client whose every call answers 503, buffered or streamed."""
    client = MagicMock()
    client.post = AsyncMock(return_value=_not_ready())
    client.stream.return_value.__aenter__ = AsyncMock(return_value=_not_ready("/stream"))
    client.stream.return_value.__aexit__ = AsyncMock(return_value=False)
    return client


# --- /health ---------------------------------------------------------------

@pytest.mark.parametrize("worker,expected", [
    (httpx.Response(200, json={"status": "ready"}), "connected"),
    (httpx.Response(503, json={"status": "loading"}), "loading"),
    (httpx.Response(503, json={"status": "failed"}), "failed"),
    (httpx.Response(502, text="bad gateway"), "unreachable"),
    (httpx.Response(503, json=["unexpected"]), "unreachable"),
    (httpx.ConnectError("refused"), "unreachable"),
])
def test_health_tells_loading_and_failed_models_from_an_outage(client, worker, expected):
    with patch("httpx.AsyncClient.get", side_effect=[worker, worker]):
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["qvac"] == expected
    assert response.json()["status"] == ("healthy" if expected == "connected" else "degraded")


def test_health_reports_the_worse_of_two_workers(client):
    async def resolve_async(task_type):
        url = "http://local" if task_type == "chat_fast" else "http://server"
        return qvac_router.Route(task_type=task_type, target="x", base_url=url, model="")

    async def get(self, url):
        return httpx.Response(503, json={"status": "loading" if "local" in url else "failed"})

    with patch.object(qvac_router, "resolve_async", side_effect=resolve_async), \
         patch("httpx.AsyncClient.get", get):
        body = client.get("/health").json()

    assert (body["qvac_local"], body["qvac_server"], body["qvac"]) == ("loading", "failed", "failed")


# --- study -----------------------------------------------------------------

@pytest.mark.parametrize("stage", ["retrieval", "generation"])
@pytest.mark.parametrize("path", ["study", "study/stream"])
def test_study_says_the_models_are_not_ready_and_caches_nothing(client, db, path, stage):
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)
    retrieval = (
        patch.object(study_service, "_qvac_client", _worker_not_ready())
        if stage == "retrieval"
        else patch.object(study_service, "_retrieve_multi", return_value=("", _make_pack()))
    )
    with retrieval, \
         patch.object(study_service, "_qvac_gen_client", _worker_not_ready()), \
         patch("app.rag.retriever._chroma_retrieve", return_value=[]), \
         patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as cache:
        response = client.post(
            f"/api/courses/{course.id}/{path}",
            json=_study_payload("explain", "What is Bitcoin?"), headers=_auth(user.id),
        )

    if path == "study":
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "MODELS_NOT_READY"
    else:
        frames = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
        assert json.loads(frames[0]).startswith("[ERROR] ")
        assert frames[1:] == ["[DONE]"]
    assert "models are not ready yet" in response.text
    cache.assert_not_called()


# --- chat ------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["retrieval", "generation"])
@pytest.mark.parametrize("stream", [False, True])
async def test_chat_says_the_models_are_not_ready_and_caches_nothing(stream, stage):
    retrieval = {"side_effect": httpx.HTTPStatusError("503", request=MagicMock(), response=_not_ready())} \
        if stage == "retrieval" else {"return_value": ([{"label": "a", "text": "source passage"}], [])}
    with patch.object(chat_service, "_retrieve_and_rank", **retrieval), \
         patch.object(chat_service, "_client", _worker_not_ready()), \
         patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as cache:
        if stream:
            text = "".join([t async for t in chat_service.stream_answer("What is Bitcoin?", "c1")])
        else:
            text = (await chat_service.answer("What is Bitcoin?", "c1")).answer

    assert text == chat_service._MODELS_NOT_READY_ANSWER
    cache.assert_not_called()


# --- ingestion and structured generation -----------------------------------

def test_ingest_while_loading_is_pending_not_rejected(tmp_path):
    with patch("httpx.Client.post", return_value=_not_ready("/ingest")):
        assert pipeline._qvac_ingest(tmp_path / "doc.jsonl", "c1") == "qvac_pending"


@pytest.mark.asyncio
async def test_structured_generation_while_loading_is_not_reported_as_llm_disabled():
    post = AsyncMock(return_value=_not_ready("/generate_json"))
    with patch.object(qvac_structured._client, "post", post):
        with pytest.raises(httpx.HTTPStatusError, match="still loading"):
            await qvac_structured.generate_json("x", {})
    post.assert_awaited_once()  # loading takes minutes: a quick retry cannot help
