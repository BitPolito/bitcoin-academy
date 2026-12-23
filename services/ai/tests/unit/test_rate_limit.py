"""Who shares a rate limit: one user has one quota, everybody else shares by address."""
from collections import Counter

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from limits.storage import RedisStorage
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.requests import Request

from app.core.config import create_access_token
from app.core.rate_limit import _create_limiter, _get_user_or_ip


def _bucket(token: str | None = None, address: str = "10.0.0.1") -> str:
    headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
    return _get_user_or_ip(Request({"type": "http", "headers": headers, "client": (address, 1)}))


def test_students_behind_one_address_have_separate_quotas():
    ada, bob = (create_access_token(name, f"{name}@example.com", "student") for name in ("ada", "bob"))
    assert _bucket(ada) != _bucket(bob)
    assert _bucket(ada, "10.0.0.1") == _bucket(ada, "10.0.0.2")


def test_a_forged_token_gets_no_quota_of_its_own():
    """Otherwise a new forged token per request would lift every limit, and one
    naming another user would use up that user's quota."""
    forged = jwt.encode({"sub": "ada"}, "k" * 32, algorithm="HS256")
    assert _bucket(forged) == _bucket("not-a-jwt") == _bucket(None) == "10.0.0.1"


def _worker(redis_url: str | None) -> TestClient:
    """One API process with a route limited to two requests a minute."""
    app = FastAPI()
    app.state.limiter = limiter = _create_limiter(redis_url)
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

    @app.get("/")
    @limiter.limit("2/minute")
    async def route(request: Request):
        return {}

    return TestClient(app)


def test_workers_count_together_in_redis(monkeypatch):
    redis: Counter = Counter()

    def incr(_storage, key, _expiry, amount=1):
        redis[key] += amount
        return redis[key]

    monkeypatch.setattr(RedisStorage, "incr", incr)
    first, second = _worker("redis://cache:6379/0"), _worker("redis://cache:6379/0")

    assert [worker.get("/").status_code for worker in (first, second, first)] == [200, 200, 429]


@pytest.mark.parametrize("redis_url", [
    pytest.param(None, id="no redis"),
    pytest.param("redis://127.0.0.1:1/0", id="redis down"),
])
def test_each_worker_still_limits_without_redis(redis_url):
    worker = _worker(redis_url)
    assert [worker.get("/").status_code for _ in range(3)] == [200, 200, 429]
