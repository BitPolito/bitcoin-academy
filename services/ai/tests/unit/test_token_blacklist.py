"""Token blacklist — JWT revocation.

Exercised against the in-memory fallback, which is the path taken whenever
REDIS_URL is unset. That is also the dev default, so this is the behaviour most
contributors actually run.

Revocation is a security control: a failure here means a logged-out token keeps
working.
"""
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError

from app.core.token_blacklist import TokenBlacklist


class FakeRedis:
    def __init__(self):
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    def set(self, key, value, ex=None, nx=False):
        if nx and key in self.values:
            return False
        self.values[key] = value
        self.ttls[key] = ex
        return True

    def setex(self, key, ttl, value):
        self.set(key, value, ex=ttl)

    def incr(self, key):
        self.values[key] = str(int(self.values.get(key, 0)) + 1)
        return int(self.values[key])

    def expire(self, key, seconds):
        self.ttls[key] = seconds

    def ttl(self, key):
        return self.ttls.get(key, -1) if key in self.values else -2

    def get(self, key):
        return self.values.get(key)

    def exists(self, key):
        return key in self.values

    def scan_iter(self, pattern):
        return (key for key in list(self.values) if fnmatchcase(key, pattern))

    def keys(self, pattern):
        return list(self.scan_iter(pattern))

    def delete(self, *keys):
        return sum(self.values.pop(key, None) is not None for key in keys)


@pytest.fixture
def blacklist(monkeypatch) -> TokenBlacklist:
    """A blacklist with no Redis configured, so the in-memory path is used."""
    monkeypatch.delenv("REDIS_URL", raising=False)
    return TokenBlacklist()


@pytest.fixture
def redis_blacklist(blacklist) -> TokenBlacklist:
    blacklist._redis = FakeRedis()
    return blacklist


def _future(minutes: int = 30) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def _past(minutes: int = 5) -> datetime:
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


def test_unknown_token_is_not_blacklisted(blacklist):
    assert blacklist.is_blacklisted("never-seen") is False


def test_added_token_is_blacklisted(blacklist):
    blacklist.add("token-1", _future())
    assert blacklist.is_blacklisted("token-1") is True


def test_blacklisting_one_token_does_not_affect_another(blacklist):
    blacklist.add("token-1", _future())
    assert blacklist.is_blacklisted("token-2") is False


def test_expired_entry_stops_being_blacklisted(blacklist):
    """Entries expire with the token itself; keeping them forever would leak memory."""
    blacklist.add("expired", _past())
    assert blacklist.is_blacklisted("expired") is False


def test_expired_entry_is_purged_on_lookup(blacklist):
    blacklist.add("expired", _past())
    blacklist.is_blacklisted("expired")
    assert blacklist.size() == 0


def test_remove_returns_true_for_a_known_token(blacklist):
    blacklist.add("token-1", _future())
    assert blacklist.remove("token-1") is True
    assert blacklist.is_blacklisted("token-1") is False


def test_remove_returns_false_for_an_unknown_token(blacklist):
    assert blacklist.remove("never-added") is False


def test_size_counts_only_unexpired_entries(blacklist):
    blacklist.add("live-1", _future())
    blacklist.add("live-2", _future())
    blacklist.add("dead", _past())
    assert blacklist.size() == 2


def test_clear_empties_the_blacklist(blacklist):
    blacklist.add("token-1", _future())
    blacklist.add("token-2", _future())
    blacklist.clear()
    assert blacklist.size() == 0
    assert blacklist.is_blacklisted("token-1") is False


def test_readding_a_token_refreshes_its_expiry(blacklist):
    blacklist.add("token-1", _past())
    blacklist.add("token-1", _future())
    assert blacklist.is_blacklisted("token-1") is True


def test_a_redis_that_is_down_at_startup_is_not_replaced_by_memory(monkeypatch):
    """Each API process would otherwise keep its own list until its next restart."""
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:9/0")
    blacklist = TokenBlacklist()
    with pytest.raises((RedisConnectionError, RedisTimeoutError)):  # Windows waits for the port
        blacklist.is_blacklisted("token")


def test_rotation_state_survives_store_restart(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    redis = FakeRedis()
    first_process = TokenBlacklist()
    first_process._redis = redis
    replacement = {"access_token": "a", "refresh_token": "r"}

    status, _ = first_process.consume_refresh_token(
        "token-1", "family-1", _future(), replacement, grace_seconds=10
    )

    restarted_process = TokenBlacklist()
    restarted_process._redis = redis
    replay_status, replay = restarted_process.consume_refresh_token(
        "token-1", "family-1", _future(), {"different": True}, grace_seconds=10
    )
    restarted_process.revoke_family("family-1", _future())
    third_process = TokenBlacklist()
    third_process._redis = redis

    assert status == "rotated"
    assert replay_status == "grace"
    assert replay == replacement
    assert third_process.is_family_revoked("family-1")


def test_redis_revocation_lasts_as_long_as_the_token(redis_blacklist):
    """A shorter key life would bring a revoked token back; no expiry would
    fill Redis."""
    redis_blacklist.add("token-1", _future(minutes=30))

    assert redis_blacklist.is_blacklisted("token-1") is True
    assert redis_blacklist.is_blacklisted("token-2") is False
    assert 29 * 60 < redis_blacklist._redis.ttl("bl:token-1") <= 30 * 60


def test_reuse_after_the_grace_period_revokes_the_family_in_redis(redis_blacklist):
    args = ("token-1", "family-1", _future(), {"refresh_token": "r"})
    redis_blacklist.consume_refresh_token(*args, grace_seconds=10)

    assert redis_blacklist.consume_refresh_token(*args, grace_seconds=-1) == ("reused", None)
    assert redis_blacklist.is_family_revoked("family-1") is True


def test_family_revocation_expires(blacklist):
    blacklist.revoke_family("old", _past())
    blacklist.revoke_family("current", _future())
    assert blacklist.is_family_revoked("old") is False
    assert blacklist.is_family_revoked("current") is True


@pytest.mark.parametrize("use_redis", [False, True])
def test_revoking_a_user_spares_later_tokens_and_the_kept_session(blacklist, use_redis):
    if use_redis:
        blacklist._redis = FakeRedis()
    before = datetime.now(timezone.utc)
    blacklist.revoke_user("u1", timedelta(days=7), keep_family="here")
    after = datetime.now(timezone.utc) + timedelta(seconds=1)

    assert blacklist.is_user_revoked("u1", before, "elsewhere")
    assert blacklist.is_user_revoked("u1", before, "")
    assert not blacklist.is_user_revoked("u1", before, "here")
    assert not blacklist.is_user_revoked("u1", after, "elsewhere")
    assert not blacklist.is_user_revoked("u2", before, "elsewhere")
