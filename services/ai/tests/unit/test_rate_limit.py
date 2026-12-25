"""Who shares a rate limit: one user has one quota, everybody else shares by address."""
from collections import Counter
from pathlib import Path

import jwt
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from limits.storage import RedisStorage
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.requests import Request
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.api import auth_api
from app.core.config import create_access_token
from app.core.rate_limit import _create_limiter, _get_user_or_ip, limiter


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


# ---------------------------------------------------------------------------
# Behind Caddy and the web server, with the addresses set in infra/
# ---------------------------------------------------------------------------

_INFRA = Path(__file__).resolve().parents[4] / "infra"
_SERVICES = yaml.safe_load((_INFRA / "docker-compose.yml").read_text())["services"]
_OVERRIDE = yaml.safe_load((_INFRA / "docker-compose.override.yml").read_text())["services"]
CADDY, WEB = (_SERVICES[name]["networks"]["default"]["ipv4_address"] for name in ("caddy", "web"))
DIRECT = CADDY.rsplit(".", 1)[0] + ".1"  # a request to a published API port arrives from the gateway


@pytest.fixture
def status(monkeypatch):
    """Send one request to a route limited to two a minute, as uvicorn passes it on."""
    def start(services=_SERVICES):
        env = dict(line.split("=", 1) for line in services["api"]["environment"])
        app = _worker(None).app
        trusting = ProxyHeadersMiddleware(app, trusted_hosts=env["FORWARDED_ALLOW_IPS"])

        def send(sender: str, forwarded: str | None = None) -> int:
            headers = {"X-Forwarded-For": forwarded} if forwarded else {}
            return TestClient(trusting, client=(sender, 1)).get("/", headers=headers).status_code

        return send
    return start


def test_clients_behind_the_proxy_have_separate_limits(status):
    send = status()
    assert [send(CADDY, "203.0.113.1") for _ in range(3)] == [200, 200, 429]
    assert send(CADDY, "203.0.113.2") == 200


def test_the_web_server_and_the_proxy_count_the_same_client(status):
    """Logins and token refreshes reach the API through the web server."""
    send = status()
    assert [send(sender, "203.0.113.1") for sender in (CADDY, WEB, WEB)] == [200, 200, 429]
    assert send(WEB, "203.0.113.2") == 200


def test_an_invented_address_gains_nothing_through_the_proxy(status):
    """Caddy drops the header of a client. Even a proxy that only adds to it is safe."""
    send = status()
    assert [send(CADDY, f"198.51.100.{n}, 203.0.113.1") for n in range(3)] == [200, 200, 429]


@pytest.mark.parametrize("sender", [DIRECT, "203.0.113.1"])
def test_an_invented_address_gains_nothing_on_a_published_api_port(status, sender):
    send = status()
    assert [send(sender, f"198.51.100.{n}") for n in range(3)] == [200, 200, 429]


def test_development_does_not_trust_the_web_server(status):
    """Its port is published there, so its clients can invent an address."""
    assert "ports" in _OVERRIDE["web"] and "ports" not in _SERVICES["web"]
    send = status(_OVERRIDE)
    assert [send(WEB, f"198.51.100.{n}") for n in range(3)] == [200, 200, 429]
    assert send(CADDY, "203.0.113.1") == 200


@pytest.mark.parametrize("endpoint", ["register", "login", "refresh_tokens"])
def test_a_class_behind_one_address_can_sign_in_together(endpoint):
    limit, = limiter._route_limits[f"{auth_api.__name__}.{endpoint}"]
    assert (limit.limit.amount, limit.limit.get_expiry()) == (120, 60)
    # Per address even with a token: each account would add another 120 requests.
    assert limit.key_func is get_remote_address
