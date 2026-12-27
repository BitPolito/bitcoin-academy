"""Integration tests for authentication API endpoints."""
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.core.config import get_password_hash, settings
from app.core.rate_limit import limiter
from app.repositories.user_repo import UserRepository

# Create test client
client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_database(client):
    """Use tests/conftest.py client. Its engine is in-memory, not DATABASE_URL."""
    limiter.enabled = False
    yield
    limiter.enabled = True


class TestRegistration:
    """Tests for user registration endpoint."""

    def test_register_success(self):
        """Test successful user registration."""
        response = client.post(
            "/api/auth/register",
            json={
                "email": "newuser@example.com",
                "password": "SecureP@ss123!",
                "display_name": "New User"
            }
        )

        assert response.status_code == 201
        data = response.json()

        # Check user data
        assert data["user"]["email"] == "newuser@example.com"
        assert data["user"]["display_name"] == "New User"
        assert data["user"]["role"] == "student"
        assert "id" in data["user"]

        # Check tokens
        assert "access_token" in data["tokens"]
        assert "refresh_token" in data["tokens"]
        assert data["tokens"]["token_type"] == "bearer"
        assert data["tokens"]["expires_in"] > 0

    def test_register_without_display_name(self):
        """Test registration without optional display name."""
        response = client.post(
            "/api/auth/register",
            json={
                "email": "noname@example.com",
                "password": "SecureP@ss123!"
            }
        )

        assert response.status_code == 201
        data = response.json()
        assert data["user"]["email"] == "noname@example.com"
        assert data["user"]["display_name"] is None

    def test_register_duplicate_email(self):
        """Test registration with duplicate email returns 409."""
        # First registration
        client.post(
            "/api/auth/register",
            json={
                "email": "duplicate@example.com",
                "password": "SecureP@ss123!"
            }
        )

        # Second registration with same email
        response = client.post(
            "/api/auth/register",
            json={
                "email": "duplicate@example.com",
                "password": "Diff3rentP@ss456!"
            }
        )

        assert response.status_code == 409
        assert "already exists" in response.json()["error"]["message"]

    def test_register_invalid_email(self):
        """Test registration with invalid email returns 400."""
        response = client.post(
            "/api/auth/register",
            json={
                "email": "not-an-email",
                "password": "SecureP@ss123!"
            }
        )

        assert response.status_code == 422  # Pydantic validation error

    def test_register_weak_password_too_short(self):
        """Test registration with short password returns 400."""
        response = client.post(
            "/api/auth/register",
            json={
                "email": "weak@example.com",
                "password": "Short1"
            }
        )

        assert response.status_code == 422

    def test_register_weak_password_no_uppercase(self):
        """Test registration with password missing uppercase returns 400."""
        response = client.post(
            "/api/auth/register",
            json={
                "email": "weak@example.com",
                "password": "nouppercase123"
            }
        )

        assert response.status_code == 422

    def test_register_weak_password_no_lowercase(self):
        """Test registration with password missing lowercase returns 400."""
        response = client.post(
            "/api/auth/register",
            json={
                "email": "weak@example.com",
                "password": "NOLOWERCASE123"
            }
        )

        assert response.status_code == 422

    def test_register_weak_password_no_digit(self):
        """Test registration with password missing digit returns 400."""
        response = client.post(
            "/api/auth/register",
            json={
                "email": "weak@example.com",
                "password": "NoDigitsHere"
            }
        )

        assert response.status_code == 422


class TestLogin:
    """Tests for user login endpoint."""

    def test_login_success(self):
        """Test successful login."""
        # First register a user
        client.post(
            "/api/auth/register",
            json={
                "email": "login@example.com",
                "password": "SecureP@ss123!",
                "display_name": "Login User"
            }
        )

        # Then login
        response = client.post(
            "/api/auth/login",
            json={
                "email": "login@example.com",
                "password": "SecureP@ss123!"
            }
        )

        assert response.status_code == 200
        data = response.json()

        # Check user data
        assert data["user"]["email"] == "login@example.com"
        assert data["user"]["display_name"] == "Login User"

        # Check tokens
        assert "access_token" in data["tokens"]
        assert "refresh_token" in data["tokens"]

    def test_login_wrong_password(self):
        """Test login with wrong password returns 401."""
        # Register a user
        client.post(
            "/api/auth/register",
            json={
                "email": "wrongpass@example.com",
                "password": "SecureP@ss123!"
            }
        )

        # Try to login with wrong password
        response = client.post(
            "/api/auth/login",
            json={
                "email": "wrongpass@example.com",
                "password": "Wr0ngP@ssword456!"
            }
        )

        assert response.status_code == 401
        assert "Invalid email or password" in response.json()["error"]["message"]

    def test_login_nonexistent_user(self):
        """Test login with non-existent user returns 401."""
        response = client.post(
            "/api/auth/login",
            json={
                "email": "nonexistent@example.com",
                "password": "SomePassword123"
            }
        )

        assert response.status_code == 401
        assert "Invalid email or password" in response.json()["error"]["message"]

    def test_login_missing_email(self):
        """Test login with missing email returns 422."""
        response = client.post(
            "/api/auth/login",
            json={
                "password": "SomePassword123"
            }
        )

        assert response.status_code == 422

    def test_login_missing_password(self):
        """Test login with missing password returns 422."""
        response = client.post(
            "/api/auth/login",
            json={
                "email": "user@example.com"
            }
        )

        assert response.status_code == 422


class TestTokenRefresh:
    """Tests for token refresh endpoint."""

    def test_refresh_success(self):
        """Test successful token refresh."""
        # Register and get tokens
        register_response = client.post(
            "/api/auth/register",
            json={
                "email": "refresh@example.com",
                "password": "SecureP@ss123!"
            }
        )
        tokens = register_response.json()["tokens"]

        # Refresh tokens
        response = client.post(
            "/api/auth/refresh",
            json={
                "refresh_token": tokens["refresh_token"]
            }
        )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "refresh_token" in data
        assert data["expires_in"] == settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60

    def test_refresh_invalid_token(self):
        """Test refresh with invalid token returns 401."""
        response = client.post(
            "/api/auth/refresh",
            json={
                "refresh_token": "invalid-token"
            }
        )

        assert response.status_code == 401

    def test_refresh_with_access_token(self):
        """Test refresh with access token returns 401."""
        # Register and get tokens
        register_response = client.post(
            "/api/auth/register",
            json={
                "email": "refresh2@example.com",
                "password": "SecureP@ss123!"
            }
        )
        tokens = register_response.json()["tokens"]

        # Try to refresh with access token
        response = client.post(
            "/api/auth/refresh",
            json={
                "refresh_token": tokens["access_token"]
            }
        )

        assert response.status_code == 401


class TestGetCurrentUser:
    """Tests for get current user endpoint."""

    def test_get_me_success(self):
        """Test getting current user info with valid token."""
        # Register and get tokens
        register_response = client.post(
            "/api/auth/register",
            json={
                "email": "me@example.com",
                "password": "SecureP@ss123!",
                "display_name": "Current User"
            }
        )
        tokens = register_response.json()["tokens"]

        # Get current user
        response = client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {tokens['access_token']}"}
        )

        assert response.status_code == 200
        data = response.json()
        assert data["email"] == "me@example.com"
        assert data["display_name"] == "Current User"
        assert data["role"] == "student"

    def test_get_me_no_token(self):
        """Test getting current user without token returns 401."""
        response = client.get("/api/auth/me")

        assert response.status_code == 401

    def test_get_me_invalid_token(self):
        """Test getting current user with invalid token returns 401."""
        response = client.get(
            "/api/auth/me",
            headers={"Authorization": "Bearer invalid-token"}
        )

        assert response.status_code == 401


class TestLogout:
    """Tests for logout endpoint."""

    def test_logout_success(self):
        """Test successful logout with a valid token."""
        reg = client.post(
            "/api/auth/register",
            json={"email": "logout@example.com", "password": "S1gN0ff$T3st321!"},
        )
        token = reg.json()["tokens"]["access_token"]

        response = client.post(
            "/api/auth/logout",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200
        assert "logged out" in response.json()["message"].lower()


class TestProtectedRoutes:
    """Tests for accessing protected routes with auth tokens."""

    def test_access_protected_with_valid_token(self):
        """Test accessing protected route with valid token."""
        # Register and get tokens
        register_response = client.post(
            "/api/auth/register",
            json={
                "email": "protected@example.com",
                "password": "SecureP@ss123!"
            }
        )
        tokens = register_response.json()["tokens"]

        # Access protected route (e.g., /api/auth/me)
        response = client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {tokens['access_token']}"}
        )

        assert response.status_code == 200

    def test_access_protected_without_token(self):
        """Test accessing protected route without token returns 401."""
        response = client.get("/api/auth/me")

        assert response.status_code == 401

    def test_access_protected_with_expired_token(self):
        """Test accessing protected route with expired token returns 401."""
        from app.core.config import create_access_token
        from datetime import timedelta

        # Create expired token
        expired_token = create_access_token(
            "test-id", "test@example.com", "student",
            expires_delta=timedelta(seconds=-10)
        )

        response = client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {expired_token}"}
        )

        assert response.status_code == 401


class TestEmailCase:
    """Luca@x.com and luca@x.com are the same person. Older data may hold both as accounts."""

    PASSWORD = "Vexing-Otter-42-Lamp"

    @pytest.fixture
    def account(self, db):
        def create(email: str, password: str = self.PASSWORD) -> str:
            return UserRepository(db).create(email=email, hashed_password=get_password_hash(password)).id
        return create

    def _post(self, client, action: str, email: str, password: str = PASSWORD):
        return client.post(f"/api/auth/{action}", json={"email": email, "password": password})

    def test_an_address_that_differs_only_in_case_is_taken(self, client, account):
        account("Ada@example.com")
        exact, other_case = (self._post(client, "register", email) for email in ("Ada@example.com", "ada@example.com"))
        assert other_case.status_code == 409
        assert other_case.json()["error"]["message"] == exact.json()["error"]["message"]

    @pytest.mark.parametrize("typed", ["Ada@example.com", "ada@example.com", "ADA@EXAMPLE.COM"])
    def test_login_finds_the_account_in_any_case(self, client, account, typed):
        user_id = account("Ada@example.com")
        response = self._post(client, "login", typed)
        assert response.status_code == 200
        assert response.json()["user"] | {"id": user_id, "email": "Ada@example.com"} == response.json()["user"]

    def test_each_of_two_old_accounts_opens_with_its_exact_address(self, client, account):
        ids = {email: account(email) for email in ("Ada@example.com", "ada@example.com")}
        assert {email: self._post(client, "login", email).json()["user"]["id"] for email in ids} == ids

    def test_login_does_not_choose_between_two_old_accounts(self, client, account):
        """Nor does it say that they exist: the answer is that of an unknown address."""
        account("Ada@example.com")
        account("ada@example.com")
        ambiguous, unknown = (self._post(client, "login", email) for email in ("ADA@example.com", "eve@example.com"))
        assert ambiguous.status_code == unknown.status_code == 401
        assert ambiguous.json()["error"]["message"] == unknown.json()["error"]["message"]

    def test_the_password_of_the_other_old_account_is_refused(self, client, account):
        account("Ada@example.com")
        account("ada@example.com", "Humming-Badger-77-Lamp")
        assert self._post(client, "login", "Ada@example.com", "Humming-Badger-77-Lamp").status_code == 401

    def test_a_wildcard_character_is_not_a_pattern(self, client, account):
        account("ada_1@example.com")
        assert self._post(client, "login", "adax1@example.com").status_code == 401
        assert self._post(client, "login", "a%@example.com").status_code == 401
