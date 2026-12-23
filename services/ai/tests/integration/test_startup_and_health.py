"""Startup, shutdown and /health with Redis or QVAC present and missing."""
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main


@pytest.fixture(autouse=True)
def no_side_effects(monkeypatch):
    monkeypatch.setattr(main, "init_db", lambda: None)
    monkeypatch.setattr("app.services.qvac_router.log_startup_routes", lambda: None)
    monkeypatch.setattr(main.app.state, "arq_pool", None, raising=False)


def test_starts_without_redis_and_ingests_in_process(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    with TestClient(main.app) as client:
        assert main.app.state.arq_pool is None
        assert client.get("/").status_code == 200


def test_queue_is_opened_at_startup_and_closed_at_shutdown(monkeypatch, caplog):
    pool = SimpleNamespace(close=AsyncMock())
    create_pool = AsyncMock(return_value=pool)
    monkeypatch.setattr("arq.connections.create_pool", create_pool)
    monkeypatch.setenv("REDIS_URL", "redis://:redis-pass-word@cache:6379/0")

    with caplog.at_level(logging.INFO), TestClient(main.app):
        assert main.app.state.arq_pool is pool
        pool.close.assert_not_awaited()

    pool.close.assert_awaited_once()
    assert create_pool.await_args.args[0].host == "cache"
    assert "cache:6379" in caplog.text
    assert "redis-pass-word" not in caplog.text


@pytest.mark.parametrize("broken", ["database", "redis"])
def test_startup_stops_when_a_configured_store_is_unreachable(monkeypatch, broken):
    """Starting anyway would accept uploads that are never processed."""
    failure = AsyncMock(side_effect=ConnectionError("refused"))
    if broken == "database":
        def init_db():
            raise ConnectionError("refused")
        monkeypatch.setattr(main, "init_db", init_db)
    else:
        monkeypatch.setattr("arq.connections.create_pool", failure)
        monkeypatch.setenv("REDIS_URL", "redis://cache:6379/0")

    with pytest.raises(ConnectionError):
        with TestClient(main.app):
            pass


@pytest.mark.parametrize("qvac_status,expected,overall", [
    (200, "connected", "healthy"),
    (503, "unreachable", "degraded"),
])
def test_health_follows_the_qvac_answer(client, monkeypatch, qvac_status, expected, overall):
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(qvac_status))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=transport, **kw))

    body = client.get("/health").json()

    assert body["qvac"] == expected
    assert body["status"] == overall
