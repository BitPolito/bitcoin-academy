"""Who shares a rate limit: one user has one quota, everybody else shares by address."""
import jwt
from starlette.requests import Request

from app.core.config import create_access_token
from app.core.rate_limit import _get_user_or_ip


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
