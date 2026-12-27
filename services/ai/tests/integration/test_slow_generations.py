"""Issue #367: a slow generation is not a failure, and an abandoned one stops.

The API runs under uvicorn and talks to a scripted QVAC worker over real
sockets, because timeouts and disconnects only exist there.
"""
import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import uvicorn

from app.main import app
from app.services import chat_service, qvac_router, qvac_structured, study_service
from tests.conftest import enrol, make_course_with_lessons, make_user
from tests.integration.test_study_api import _auth
from tests.unit.test_study_service import _make_pack

pytestmark = pytest.mark.integration

ANSWER = "Blocks are linked [ref_1]."


class Worker:
    """Speaks the protocol of workers/qvac-service/src/server.js.

    mode "slow" answers after a wait longer than the read timeout, "busy" never
    finishes, "mute" sends nothing at all and "stalled" gives up on the model.
    """

    def __init__(self, mode: str, first_token: str | None = None):
        self.mode = mode
        self.first_token = first_token
        self.paths: list[str] = []
        self.received = asyncio.Event()
        self.caller_left = asyncio.Event()

    async def handle(self, reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
        length = int(head.split("content-length: ")[1].split("\r\n")[0])
        await reader.readexactly(length)
        path = head.split()[1]
        self.paths.append(path)
        streaming = path == "/stream"

        async def send(text: str):
            writer.write(text.encode())
            await writer.drain()

        gone = asyncio.ensure_future(reader.read())
        try:
            if self.mode != "mute" and streaming:
                await send("HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
                if self.first_token:
                    await send(f"data: {json.dumps(self.first_token)}\n\n")
            self.received.set()
            if self.mode == "stalled":
                await send('data: "[ERROR] The model stopped responding."\n\n' if streaming else
                           "HTTP/1.1 504 Gateway Timeout\r\nConnection: close\r\n\r\n{}")
                return
            beats = 0
            while not gone.done() and not (self.mode == "slow" and beats == 8):
                await asyncio.wait({gone}, timeout=0.1)
                beats += 1
                if self.mode == "mute":
                    continue
                if streaming:
                    await send(": keepalive\n\n")
                elif "x-wait-for-model: true" in head:
                    await send("HTTP/1.1 102 Processing\r\n\r\n")
            if gone.done():
                self.caller_left.set()
                return
            await send(
                f"data: {json.dumps(ANSWER)}\n\ndata: [DONE]\n\n" if streaming else
                "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n" + json.dumps({"answer": ANSWER, "json": {"ok": 1}})
            )
        except ConnectionError:
            self.caller_left.set()
        finally:
            gone.cancel()
            writer.close()


@asynccontextmanager
async def _worker(mode: str, **kwargs):
    """Routes every generation to a scripted worker, with a short silence limit."""
    worker = Worker(mode, **kwargs)
    server = await asyncio.start_server(worker.handle, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    route = qvac_router.Route(task_type="x", target="server", base_url=url, model="")
    limits = httpx.Timeout(connect=5.0, read=0.4, write=5.0, pool=5.0)
    with patch.object(qvac_router, "resolve", return_value=route), \
         patch.object(qvac_router, "GENERATION_TIMEOUT", limits):
        try:
            yield worker
        finally:
            server.close()


@asynccontextmanager
async def _api():
    server = uvicorn.Server(uvicorn.Config(app, port=0, lifespan="off", log_level="warning", timeout_graceful_shutdown=1))
    serving = asyncio.ensure_future(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5) as http:
            yield http
    finally:
        server.should_exit = True
        await serving


@pytest.fixture
def post_to(client, db):
    """Arguments of a request to a study or chat endpoint, past retrieval and cache."""
    user = make_user(db)
    course, _ = make_course_with_lessons(db)
    enrol(db, user, course)

    def _args(path: str) -> dict:
        question = "What is a block?"
        body = {"message": question} if "chat" in path else {"query": question, "action": "explain"}
        return {"url": f"/api/courses/{course.id}/{path}", "json": body, "headers": _auth(user.id)}

    with patch.object(study_service, "_retrieve_multi", return_value=("", _make_pack())), \
         patch.object(chat_service, "_retrieve_and_rank", return_value=([{"label": "a", "text": "b"}], [])), \
         patch("app.rag.query_rewriter.expand_query", new=AsyncMock(side_effect=lambda q: q)), \
         patch("app.services.cache_service.get_cached", return_value=None), \
         patch("app.services.cache_service.set_cached") as cache:
        _args.cache = cache
        yield _args


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["study", "study/stream", "chat", "chat/stream"])
async def test_a_wait_longer_than_the_read_timeout_still_ends_in_the_answer(post_to, path):
    async with _worker("slow") as worker, _api() as http:
        response = await http.post(**post_to(path))

    assert "Blocks are linked" in response.text
    assert "ERROR" not in response.text
    assert worker.paths == ["/stream" if "stream" in path else "/generate"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["mute", "stalled"])
@pytest.mark.parametrize("path,message", [
    ("study/stream", "Answer interrupted. Please retry."),
    ("chat/stream", "The answer could not be generated."),
])
async def test_a_dead_generation_is_reported_once_and_not_started_again(post_to, mode, path, message):
    async with _worker(mode) as worker, _api() as http:
        response = await http.post(**post_to(path))

    assert response.text.split("\n\n") == [f'data: "[ERROR] {message}"', "data: [DONE]", ""]
    assert worker.paths == ["/stream"]
    post_to.cache.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("path,first_token", [
    ("study/stream", None),
    ("study/stream", "Blocks"),
    ("study", None),
    ("chat", None),
    ("chat/stream", None),
    ("chat/stream", "Blocks"),
])
async def test_generation_stops_when_the_reader_leaves(post_to, path, first_token):
    async with _worker("busy", first_token=first_token) as worker, _api() as http:
        request = asyncio.ensure_future(http.post(**post_to(path)))
        await asyncio.wait_for(worker.received.wait(), 5)
        await asyncio.sleep(0.2)
        assert not worker.caller_left.is_set()
        request.cancel()  # closes the connection, like a closed tab
        await asyncio.wait_for(worker.caller_left.wait(), 3)

    assert len(worker.paths) == 1
    post_to.cache.assert_not_called()


@pytest.mark.asyncio
async def test_structured_generation_waits_for_a_working_model():
    async with _worker("slow") as worker:
        assert await qvac_structured.generate_json("x", {}, task_type="judge") == {"ok": 1}
    assert worker.paths == ["/generate_json"]


@pytest.mark.asyncio
async def test_structured_generation_does_not_repeat_the_wait_for_a_hung_model():
    async with _worker("stalled") as worker:
        with pytest.raises(httpx.HTTPStatusError):
            await qvac_structured.generate_json("x", {}, task_type="judge")
    assert worker.paths == ["/generate_json"]
