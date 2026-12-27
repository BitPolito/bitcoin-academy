"""Authentication security behaviour — lockout, revocation, and dev seeding.

These are the paths an attacker exercises, and the ones least likely to be hit
by ordinary manual testing: nobody logs in wrong five times by accident, and
nobody checks that a logged-out token really stopped working.

Follows the conventions in test_auth_api.py: module-level client, per-test
in-memory schema, rate limiting disabled so the lockout logic is what is under
test rather than the IP rate limiter.
"""
from unittest.mock import MagicMock

import jwt
import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError
from sqlalchemy.orm import Session

from app.core.rate_limit import limiter
from app.core.config import decode_token, settings
from app.core.token_blacklist import token_blacklist
from app.main import app
from app.middleware.security import lockout_manager
from app.repositories.user_repo import UserRepository
from app.services.auth_service import InvalidCredentialsError

client = TestClient(app)

VALID_PASSWORD = "SecureP@ss123!"


@pytest.fixture(autouse=True)
def setup_database(client):
    """Use tests/conftest.py client. Its engine is in-memory, not DATABASE_URL."""
    limiter.enabled = False
    token_blacklist.clear()
    yield
    token_blacklist.clear()
    limiter.enabled = True


@pytest.fixture(autouse=True)
def clear_lockout_state():
    """Lockout state is process-global; leaking it between tests would make
    results depend on execution order."""
    lockout_manager.clear_attempts("locktest@example.com")
    lockout_manager.clear_attempts("other@example.com")
    yield
    lockout_manager.clear_attempts("locktest@example.com")
    lockout_manager.clear_attempts("other@example.com")


def _register(email: str, password: str = VALID_PASSWORD) -> dict:
    response = client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "display_name": "Test User"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _login(email: str, password: str, headers: dict | None = None):
    return client.post(
        "/api/auth/login", json={"email": email, "password": password}, headers=headers
    )


# ---------------------------------------------------------------------------
# Account lockout — brute-force resistance
# ---------------------------------------------------------------------------

class TestAccountLockout:

    def test_wrong_password_is_rejected(self):
        _register("locktest@example.com")
        assert _login("locktest@example.com", "WrongP@ssword1!").status_code >= 400

    def test_account_locks_after_repeated_failures(self):
        """Without this, an attacker can try passwords indefinitely."""
        _register("locktest@example.com")

        statuses = [
            _login("locktest@example.com", "WrongP@ssword1!").status_code
            for _ in range(lockout_manager.MAX_FAILED_ATTEMPTS + 1)
        ]

        assert 429 in statuses, (
            f"Account was never locked after {len(statuses)} failed logins. "
            f"Statuses: {statuses}"
        )

    def test_the_lockout_does_not_depend_on_the_words_of_the_error(self, monkeypatch):
        class Reworded(InvalidCredentialsError):
            def __init__(self):
                super().__init__()
                self.detail = "Email o password errati"

        monkeypatch.setattr("app.services.auth_service.InvalidCredentialsError", Reworded)
        _register("locktest@example.com")
        for _ in range(lockout_manager.MAX_FAILED_ATTEMPTS):
            _login("locktest@example.com", "WrongP@ssword1!")

        assert lockout_manager.is_locked("locktest@example.com")[0] is True

    def test_lockout_blocks_even_the_correct_password(self):
        """A lockout that the real password bypasses protects nothing: the
        attacker's eventual correct guess would still succeed."""
        _register("locktest@example.com")

        for _ in range(lockout_manager.MAX_FAILED_ATTEMPTS + 1):
            _login("locktest@example.com", "WrongP@ssword1!")

        response = _login("locktest@example.com", VALID_PASSWORD)
        assert response.status_code == 429, (
            f"Correct password succeeded ({response.status_code}) while the "
            f"account was locked."
        )

    def test_lockout_response_tells_the_user_when_to_retry(self):
        _register("locktest@example.com")
        for _ in range(lockout_manager.MAX_FAILED_ATTEMPTS + 1):
            _login("locktest@example.com", "WrongP@ssword1!")

        body = _login("locktest@example.com", VALID_PASSWORD).json()
        assert "minute" in str(body).lower(), (
            f"Lockout response gives the user no idea how long to wait: {body}"
        )

    def test_a_successful_login_clears_the_failure_count(self):
        """Otherwise occasional typos accumulate across weeks and lock out a
        legitimate user for no reason."""
        _register("locktest@example.com")

        for _ in range(lockout_manager.MAX_FAILED_ATTEMPTS - 1):
            _login("locktest@example.com", "WrongP@ssword1!")

        assert _login("locktest@example.com", VALID_PASSWORD).status_code == 200

        for _ in range(lockout_manager.MAX_FAILED_ATTEMPTS - 1):
            _login("locktest@example.com", "WrongP@ssword1!")
        assert _login("locktest@example.com", VALID_PASSWORD).status_code == 200

    def test_locking_one_account_does_not_lock_another(self):
        """Otherwise one attacker locks out every user in the system."""
        _register("locktest@example.com")
        _register("other@example.com")

        for _ in range(lockout_manager.MAX_FAILED_ATTEMPTS + 1):
            _login("locktest@example.com", "WrongP@ssword1!")

        assert _login("other@example.com", VALID_PASSWORD).status_code == 200


# ---------------------------------------------------------------------------
# Credential disclosure
# ---------------------------------------------------------------------------

class TestCredentialDisclosure:

    def test_login_failure_does_not_reveal_whether_the_account_exists(self):
        """Differing responses let an attacker enumerate registered emails."""
        _register("locktest@example.com")

        same_id = {"X-Request-ID": "same"}
        wrong_password = _login("locktest@example.com", "WrongP@ssword1!", same_id)
        unknown_account = _login("nosuchuser@example.com", "WrongP@ssword1!", same_id)

        assert wrong_password.status_code == unknown_account.status_code, (
            f"Status differs for existing vs unknown account "
            f"({wrong_password.status_code} vs {unknown_account.status_code}) — "
            f"this enables account enumeration."
        )
        assert wrong_password.json() == unknown_account.json(), (
            f"Response body differs for existing vs unknown account:\n"
            f"  existing: {wrong_password.json()}\n"
            f"  unknown:  {unknown_account.json()}"
        )

    def test_password_hash_is_never_returned(self):
        """A leaked hash is offline-crackable."""
        registered = _register("locktest@example.com")
        assert "password" not in str(registered).lower() or "password_hash" not in str(registered)

        token = registered["tokens"]["access_token"]
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        body = str(me.json())
        assert "password_hash" not in body
        assert VALID_PASSWORD not in body

    def test_validation_errors_do_not_send_the_password_back(self):
        weak = "WeakPassword-without-digit"
        response = client.post(
            "/api/auth/register", json={"email": "weak@example.com", "password": weak}
        )
        assert response.status_code == 422
        assert weak not in response.text
        # The sign-up form shows these messages to the user.
        assert "digit" in response.json()["detail"][0]["msg"]

    def test_two_simultaneous_registrations_report_a_conflict(self, monkeypatch):
        """Both requests pass the existence check; the unique index stops the second."""
        _register("race@example.com")
        monkeypatch.setattr(UserRepository, "email_exists", lambda self, email: False)

        response = client.post(
            "/api/auth/register", json={"email": "race@example.com", "password": VALID_PASSWORD}
        )

        assert response.status_code == 409, response.text

    def test_registering_a_duplicate_email_is_rejected(self):
        _register("locktest@example.com")
        duplicate = client.post(
            "/api/auth/register",
            json={
                "email": "locktest@example.com",
                "password": VALID_PASSWORD,
                "display_name": "Impostor",
            },
        )
        assert duplicate.status_code >= 400
        assert duplicate.status_code != 201


# ---------------------------------------------------------------------------
# Token lifecycle
# ---------------------------------------------------------------------------

class TestTokenLifecycle:

    def test_me_identifies_the_token_holder(self):
        registered = _register("locktest@example.com")
        token = registered["tokens"]["access_token"]

        response = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})

        assert response.status_code == 200
        assert response.json()["email"] == "locktest@example.com"

    def test_refresh_issues_a_usable_access_token(self):
        registered = _register("locktest@example.com")
        refresh_token = registered["tokens"]["refresh_token"]

        refreshed = client.post("/api/auth/refresh", json={"refresh_token": refresh_token})
        assert refreshed.status_code == 200, refreshed.text

        new_access = refreshed.json()["access_token"]
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {new_access}"})
        assert me.status_code == 200

    def test_refresh_rotates_and_concurrent_retry_returns_same_tokens(self):
        registered = _register("locktest@example.com")
        original = registered["tokens"]["refresh_token"]

        first = client.post("/api/auth/refresh", json={"refresh_token": original})
        concurrent = client.post("/api/auth/refresh", json={"refresh_token": original})

        assert first.status_code == concurrent.status_code == 200
        assert concurrent.json() == first.json()
        assert first.json()["refresh_token"] != original

    def test_reuse_after_grace_revokes_the_entire_family(self, monkeypatch):
        registered = _register("locktest@example.com")
        original = registered["tokens"]["refresh_token"]
        first = client.post("/api/auth/refresh", json={"refresh_token": original})
        replacement = first.json()["refresh_token"]
        replacement_access = first.json()["access_token"]
        monkeypatch.setattr(settings, "REFRESH_TOKEN_GRACE_SECONDS", -1)

        reused = client.post("/api/auth/refresh", json={"refresh_token": original})
        family_member = client.post(
            "/api/auth/refresh", json={"refresh_token": replacement}
        )
        protected_request = client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {replacement_access}"}
        )

        assert reused.status_code == 401
        assert family_member.status_code == 401
        assert protected_request.status_code == 401

    def test_refresh_tokens_without_an_id_never_mix_sessions(self):
        """Every JWT starts with the same characters, so a token without a jti
        cannot be told apart from another user's by its prefix."""
        legacy = []
        for email in ("first@example.com", "second@example.com"):
            token = _register(email)["tokens"]["refresh_token"]
            payload = decode_token(token)
            del payload["jti"], payload["family_id"]
            legacy.append(jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM))

        responses = [client.post("/api/auth/refresh", json={"refresh_token": t}) for t in legacy]

        assert [r.status_code for r in responses] == [401, 401]

    def test_redis_outage_is_a_retryable_error_not_a_crash(self, monkeypatch):
        """Login and refresh cannot check lockout or revocation without Redis:
        they must refuse, and say that the service is unavailable."""
        refresh_token = _register("locktest@example.com")["tokens"]["refresh_token"]
        down = MagicMock()
        down.ttl.side_effect = RedisConnectionError("redis:6379 refused")
        down.exists.side_effect = RedisTimeoutError("redis:6379 timed out")
        monkeypatch.setattr(lockout_manager, "_redis", down)
        monkeypatch.setattr(token_blacklist, "_redis", down)
        safe_client = TestClient(app, raise_server_exceptions=False)

        login = safe_client.post(
            "/api/auth/login", json={"email": "locktest@example.com", "password": VALID_PASSWORD}
        )
        refresh = safe_client.post("/api/auth/refresh", json={"refresh_token": refresh_token})
        monkeypatch.undo()

        for response in (login, refresh):
            assert response.status_code == 503, response.text
            assert "redis:6379" not in response.text

    def test_an_access_token_cannot_be_used_to_refresh(self):
        """Token types must not be interchangeable: an access token leaked from
        a log would otherwise mint unlimited new sessions."""
        registered = _register("locktest@example.com")
        access_token = registered["tokens"]["access_token"]

        response = client.post("/api/auth/refresh", json={"refresh_token": access_token})

        assert response.status_code >= 400, (
            f"An access token was accepted at the refresh endpoint "
            f"(status {response.status_code})."
        )

    def test_logout_ends_the_whole_session_and_no_other(self):
        first = _register("locktest@example.com")["tokens"]
        other = client.post(
            "/api/auth/login",
            json={"email": "locktest@example.com", "password": VALID_PASSWORD},
        ).json()["tokens"]
        renewed = client.post(
            "/api/auth/refresh", json={"refresh_token": first["refresh_token"]}
        ).json()

        def me(tokens: dict) -> int:
            headers = {"Authorization": f"Bearer {tokens['access_token']}"}
            return client.get("/api/auth/me", headers=headers).status_code

        logout = client.post(
            "/api/auth/logout",
            headers={"Authorization": f"Bearer {renewed['access_token']}"},
        )

        assert logout.status_code == 200, logout.text
        assert (me(first), me(renewed), me(other)) == (401, 401, 200)
        for tokens, expected in ((first, 401), (renewed, 401), (other, 200)):
            refreshed = client.post(
                "/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
            )
            assert refreshed.status_code == expected

    def test_logout_revokes_the_refresh_token(self):
        """The point of logout: the refresh token must stop working."""
        registered = _register("locktest@example.com")
        access_token = registered["tokens"]["access_token"]
        refresh_token = registered["tokens"]["refresh_token"]

        logout = client.post(
            "/api/auth/logout",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"refresh_token": refresh_token},
        )
        assert logout.status_code == 200, logout.text

        reused = client.post("/api/auth/refresh", json={"refresh_token": refresh_token})
        assert reused.status_code >= 400, (
            f"A refresh token revoked by logout was still accepted "
            f"(status {reused.status_code})."
        )

    def test_logout_with_unsigned_token_does_not_revoke_other_sessions(self):
        """Logout must only revoke tokens it can verify, never a shared prefix."""
        victim_access = _register("victim@example.com")["tokens"]["access_token"]
        caller_access = _register("caller@example.com")["tokens"]["access_token"]
        unsigned = victim_access.split(".")[0] + ".e30.invalid-signature"

        logout = client.post(
            "/api/auth/logout",
            headers={"Authorization": f"Bearer {caller_access}"},
            json={"refresh_token": unsigned},
        )
        assert logout.status_code == 200, logout.text

        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {victim_access}"})
        assert me.status_code == 200, me.text

    def test_garbage_refresh_token_is_rejected(self):
        assert client.post(
            "/api/auth/refresh", json={"refresh_token": "not-a-jwt"}
        ).status_code >= 400


# ---------------------------------------------------------------------------
# Registration input validation
# ---------------------------------------------------------------------------

class TestRegistrationValidation:

    @pytest.mark.parametrize(
        "password,reason",
        [
            ("short", "too short"),
            ("alllowercase123!", "no uppercase"),
            ("ALLUPPERCASE123!", "no lowercase"),
            ("NoDigitsHere!!!!", "no digit"),
            ("NoSpecialChar123", "no special character"),
            ("password", "common password"),
        ],
    )
    def test_weak_passwords_are_rejected(self, password: str, reason: str):
        response = client.post(
            "/api/auth/register",
            json={
                "email": "weakpass@example.com",
                "password": password,
                "display_name": "Test",
            },
        )
        assert response.status_code >= 400, (
            f"A password with {reason} was accepted: {password!r}"
        )

    @pytest.mark.parametrize(
        "email",
        ["not-an-email", "@example.com", "user@", "", "user example@test.com"],
    )
    def test_malformed_emails_are_rejected(self, email: str):
        response = client.post(
            "/api/auth/register",
            json={"email": email, "password": VALID_PASSWORD, "display_name": "Test"},
        )
        assert response.status_code >= 400, f"Malformed email accepted: {email!r}"

    def test_registration_requires_every_field(self):
        assert client.post("/api/auth/register", json={}).status_code == 422


# ---------------------------------------------------------------------------
# Development seeding must never run in production
# ---------------------------------------------------------------------------

class TestDevelopmentSeeding:

    @pytest.mark.parametrize("environment", ["production", "staging"])
    def test_seeding_is_refused_outside_development(self, monkeypatch, engine, environment):
        """The dev accounts have published passwords (they are in the README).
        Seeding them into a production database would be a critical hole."""
        from app.core import config as config_module
        from app.db import init_db as init_db_module

        monkeypatch.setattr(config_module.settings, "ENVIRONMENT", environment, raising=False)

        created = init_db_module.seed_test_users(engine)

        session = Session(engine)
        try:
            from app.db.models import User

            seeded = (
                session.query(User)
                .filter(User.email.in_(["admin@bitpolito.it", "student@bitpolito.it"]))
                .all()
            )
        finally:
            session.close()

        assert seeded == [], (
            "Development accounts with known passwords were seeded while "
            f"ENVIRONMENT={environment}: {[u.email for u in seeded]}"
        )
        assert created is None

    def test_seeding_creates_the_dev_accounts_in_development(self, monkeypatch, engine):
        from app.core import config as config_module
        from app.db import init_db as init_db_module
        from app.db.models import User

        monkeypatch.setattr(config_module.settings, "ENVIRONMENT", "development", raising=False)

        init_db_module.seed_test_users(engine)

        session = Session(engine)
        try:
            emails = {
                u.email
                for u in session.query(User)
                .filter(User.email.in_(["admin@bitpolito.it", "student@bitpolito.it"]))
                .all()
            }
        finally:
            session.close()

        assert emails == {"admin@bitpolito.it", "student@bitpolito.it"}

    def test_seeding_twice_does_not_duplicate_accounts(self, monkeypatch, engine):
        """setup-dev.sh may be run repeatedly; a unique-constraint crash on the
        second run would be a poor first experience."""
        from app.core import config as config_module
        from app.db import init_db as init_db_module
        from app.db.models import User

        monkeypatch.setattr(config_module.settings, "ENVIRONMENT", "development", raising=False)

        init_db_module.seed_test_users(engine)
        init_db_module.seed_test_users(engine)

        session = Session(engine)
        try:
            count = (
                session.query(User).filter(User.email == "admin@bitpolito.it").count()
            )
        finally:
            session.close()

        assert count == 1, f"Seeding twice produced {count} admin accounts"
