"""Authentication service - business logic for user authentication."""
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import (
    create_access_token,
    create_password_reset_token,
    create_refresh_token,
    decode_token,
    get_password_hash,
    is_password_reset_payload,
    settings,
    validate_refresh_token,
    verify_password,
)
from app.core.token_blacklist import (
    consume_refresh_token,
    is_refresh_token_consumed,
    is_token_blacklisted,
    is_token_family_revoked,
    token_blacklist,
)
from app.db.models import User, UserRole
from app.repositories.user_repo import UserRepository
from app.schemas.auth_schemas import (
    AuthResponse,
    LoginRequest,
    RegisterRequest,
    TokenResponse,
    UserResponse,
    password_contains_email,
)


class InvalidCredentialsError(HTTPException):
    """Wrong email or password. The sign-in route counts it for the account lockout."""

    def __init__(self) -> None:
        super().__init__(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )


class AuthService:
    """Service for handling user authentication operations."""

    def __init__(self, db: Session):
        """
        Initialize the auth service with a database session.

        Args:
            db: SQLAlchemy database session.
        """
        self.db = db
        self.user_repo = UserRepository(db)

    def register(self, request: RegisterRequest) -> AuthResponse:
        """
        Register a new user.

        Args:
            request: The registration request containing email, password, and optional display name.

        Returns:
            AuthResponse containing user info and tokens.

        Raises:
            HTTPException: 409 if email already exists, 400 for invalid input.
        """
        # Check if email already exists
        if self.user_repo.email_exists(request.email):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A user with this email already exists",
            )

        # Hash the password
        hashed_password = get_password_hash(request.password)

        # Create the user
        try:
            user = self.user_repo.create(
                email=request.email,
                hashed_password=hashed_password,
                display_name=request.display_name,
                role=UserRole.STUDENT,
            )
        except IntegrityError as exc:
            # A simultaneous registration took the email after the check above.
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A user with this email already exists",
            ) from exc

        # Generate tokens
        tokens = self._create_tokens(user)

        return AuthResponse(
            user=UserResponse(
                id=user.id,
                email=user.email,  # type: ignore[arg-type]
                display_name=user.display_name,
                role=user.role.value if isinstance(
                    user.role, UserRole) else user.role,
            ),
            tokens=tokens,
        )

    def login(self, request: LoginRequest) -> AuthResponse:
        """
        Authenticate a user and return tokens.

        Args:
            request: The login request containing email and password.

        Returns:
            AuthResponse containing user info and tokens.

        Raises:
            InvalidCredentialsError: 401 if credentials are invalid.
        """
        # Before the password is read: if it changes meanwhile, these tokens are refused.
        issued_at = datetime.now(timezone.utc)
        user = self.user_repo.get_by_email(request.email)

        if user is None:
            raise InvalidCredentialsError()

        # Verify password
        if not verify_password(request.password, user.password_hash):  # type: ignore[arg-type]
            raise InvalidCredentialsError()

        # Generate tokens
        tokens = self._create_tokens(user, issued_at=issued_at)

        return AuthResponse(
            user=UserResponse(
                id=user.id,
                email=user.email,  # type: ignore[arg-type]
                display_name=user.display_name,
                role=user.role.value if isinstance(
                    user.role, UserRole) else user.role,
            ),
            tokens=tokens,
        )

    def refresh_tokens(self, refresh_token: str) -> TokenResponse:
        """
        Refresh access and refresh tokens using a valid refresh token.

        Args:
            refresh_token: The refresh token to validate.

        Returns:
            New TokenResponse with fresh tokens.

        Raises:
            HTTPException: 401 if refresh token is invalid.
        """
        # Before the revocation is read: if the sessions end meanwhile, the new tokens are refused.
        issued_at = datetime.now(timezone.utc)
        payload = validate_refresh_token(refresh_token)

        # Without a jti the token cannot be told apart from other sessions.
        if payload is None or not payload.jti:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired refresh token",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Reject tokens revoked by logout. The blacklist was previously consulted
        # only by get_current_user (access tokens), so a refresh token invalidated
        # at logout kept minting new access tokens until it expired naturally —
        # meaning a stolen refresh token could not be revoked at all.
        token_id = payload.jti
        family_id = payload.family_id or token_id
        if is_token_family_revoked(family_id):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token family has been revoked",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if token_blacklist.is_user_revoked(payload.sub, payload.iat, family_id):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token has been revoked",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if is_token_blacklisted(token_id) and not is_refresh_token_consumed(token_id):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token has been revoked",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Verify the user still exists
        user = self.user_repo.get_by_id(payload.sub)

        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User not found",
                headers={"WWW-Authenticate": "Bearer"},
            )

        replacement = self._create_tokens(user, family_id=family_id, issued_at=issued_at)
        family_expires_at = max(
            payload.exp,
            datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        )
        rotation_status, stored = consume_refresh_token(
            token_id=token_id,
            family_id=family_id,
            expires_at=family_expires_at,
            replacement=replacement.model_dump(),
            grace_seconds=settings.REFRESH_TOKEN_GRACE_SECONDS,
        )
        if rotation_status == "reused" or stored is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token reuse detected; token family revoked",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return TokenResponse.model_validate(stored)

    def get_user_by_id(self, user_id: str) -> Optional[User]:
        """
        Get a user by their ID.

        Args:
            user_id: The user's unique identifier.

        Returns:
            The User if found, None otherwise.
        """
        return self.user_repo.get_by_id(user_id)

    def password_reset_token(self, email: str) -> Optional[Tuple[str, str]]:
        """Address and reset token of the account with this email, or None without one."""
        user = self.user_repo.get_by_email(email)
        if user is None or user.email is None:
            return None
        return user.email, create_password_reset_token(user.id, user.password_hash)

    def reset_password(self, token: str, new_password: str) -> User:
        """Replace a forgotten password and end every session of the user."""
        payload = decode_token(token) or {}
        user = self.user_repo.get_by_id(str(payload.get("sub")))
        if user is None or not is_password_reset_payload(payload, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This link has expired or was already used. Ask for a new one.",
            )
        self.set_password(user, new_password)
        return user

    def set_password(self, user: User, new_password: str, keep_family: str = "") -> None:
        """Store a new password and end the user's sessions, except the *keep_family* one."""
        if password_contains_email(new_password, user.email or ""):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Password should not contain your email address",
            )
        if not self.user_repo.replace_password(user, get_password_hash(new_password)):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The password was changed in the meantime. Please try again.",
            )
        self._commit_and_end_sessions(user.id, keep_family)

    def delete_account(self, user: User) -> None:
        """Delete the user with their personal data and end their sessions."""
        if self.user_repo.is_only_admin(user):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="You are the only administrator: give the role to someone else first",
            )
        user_id = user.id
        self.user_repo.delete(user)
        self._commit_and_end_sessions(user_id)

    def _commit_and_end_sessions(self, user_id: str, keep_family: str = "") -> None:
        lifetime = timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
        # First, so that nothing changes when Redis is down.
        token_blacklist.revoke_user(user_id, lifetime, keep_family)
        self.db.commit()
        # Again, for who signed in with the old password before the commit.
        token_blacklist.revoke_user(user_id, lifetime, keep_family)

    def _create_tokens(
        self, user: User, family_id: str | None = None, issued_at: datetime | None = None
    ) -> TokenResponse:
        """
        Create access and refresh tokens for a user.

        Args:
            user: The user to create tokens for.

        Returns:
            TokenResponse with access and refresh tokens.
        """
        role = user.role.value if isinstance(
            user.role, UserRole) else user.role

        effective_family_id = family_id or str(uuid.uuid4())
        access_token = create_access_token(
            user_id=user.id,
            email=user.email,  # type: ignore[arg-type]
            role=role,
            family_id=effective_family_id,
            issued_at=issued_at,
        )

        refresh_token = create_refresh_token(
            user_id=user.id,
            email=user.email,  # type: ignore[arg-type]
            role=role,
            family_id=effective_family_id,
            issued_at=issued_at,
        )

        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            token_type="bearer",
            expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        )


def get_auth_service(db: Session) -> AuthService:
    """
    Factory function to create an AuthService instance.

    Args:
        db: SQLAlchemy database session.

    Returns:
        A new AuthService instance.
    """
    return AuthService(db)
