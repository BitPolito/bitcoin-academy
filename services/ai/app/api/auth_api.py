"""Authentication API controller - HTTP endpoints for auth operations."""
from datetime import datetime, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, BackgroundTasks, Depends, Request, status
from pydantic import ValidationError
from slowapi.util import get_remote_address
from sqlalchemy.orm import Session
from app.core.rate_limit import SIGN_IN_LIMIT, limiter
from app.db.session import get_db
from app.middleware.auth import CurrentUser, get_current_user
from app.middleware.security import lockout_manager
from app.core.config import TokenPayload, decode_token, settings, verify_password
from app.core.token_blacklist import blacklist_token, token_blacklist
from app.core.errors import (
    AuthorizationError,
    ExternalServiceError,
    NotFoundError,
    RateLimitError,
)
from app.schemas.auth_schemas import (
    AuthResponse,
    ChangePasswordRequest,
    DeleteAccountRequest,
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    MessageResponse,
    RefreshTokenRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserResponse,
)
from app.db.models import User
from app.services import email_service
from app.services.auth_service import AuthService, get_auth_service

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


def _require_not_locked(email: str) -> None:
    is_locked, seconds_remaining = lockout_manager.is_locked(email)
    if is_locked:
        minutes_remaining = (seconds_remaining or 0) // 60 + 1
        raise RateLimitError(
            message=f"Account temporarily locked. Try again in {minutes_remaining} minutes.",
            code="ACCOUNT_LOCKED",
            retry_after=seconds_remaining
        )


def _record_failed_attempt(email: str) -> None:
    is_now_locked, attempts, lockout_seconds = lockout_manager.record_failed_attempt(email)
    if is_now_locked:
        raise RateLimitError(
            message=f"Account locked after {attempts} failed attempts. Try again in 15 minutes.",
            code="ACCOUNT_LOCKED",
            retry_after=lockout_seconds
        )


def _confirm_password(auth_service: AuthService, user_id: str, password: str) -> User:
    """The signed-in user, once they gave their password. Wrong ones count for the lockout."""
    user = auth_service.get_user_by_id(user_id)
    if user is None:
        raise NotFoundError(resource="User", identifier=user_id)
    email = user.email or ""
    _require_not_locked(email)
    if not verify_password(password, user.password_hash or ""):
        _record_failed_attempt(email)
        # Not 401, which tells the web app that the session has ended.
        raise AuthorizationError("The current password is not correct")
    lockout_manager.clear_attempts(email)
    return user


@router.post(
    "/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        201: {"description": "User successfully registered"},
        400: {"description": "Invalid input data"},
        409: {"description": "User with this email already exists"},
        429: {"description": "Too many registration attempts"},
    },
)
@limiter.limit(SIGN_IN_LIMIT, key_func=get_remote_address)
def register(
    request: Request,
    data: RegisterRequest,
    db: Session = Depends(get_db),
) -> AuthResponse:
    """
    Register a new user account.

    Creates a new user with the provided email, password, and optional display name.
    Returns the user information along with access and refresh tokens.

    - **email**: Valid email address (must be unique)
    - **password**: Strong password (min 12 chars, must contain uppercase, lowercase, digit, and special character)
    - **display_name**: Optional display name (sanitized for security)

    Rate limited per client address (SIGN_IN_LIMIT).
    """
    auth_service = get_auth_service(db)
    return auth_service.register(data)


@router.post(
    "/login",
    response_model=AuthResponse,
    status_code=status.HTTP_200_OK,
    responses={
        200: {"description": "Login successful"},
        400: {"description": "Invalid input data"},
        401: {"description": "Invalid email or password"},
        423: {"description": "Account temporarily locked"},
        429: {"description": "Too many login attempts"},
    },
)
@limiter.limit(SIGN_IN_LIMIT, key_func=get_remote_address)
def login(
    request: Request,
    data: LoginRequest,
    db: Session = Depends(get_db),
) -> AuthResponse:
    """
    Authenticate a user and obtain tokens.

    Validates the user's email and password, then returns user information
    along with access and refresh tokens.

    - **email**: Registered email address
    - **password**: User's password

    Rate limited per client address (SIGN_IN_LIMIT).
    Account will be locked after 5 failed attempts for 15 minutes.
    """
    _require_not_locked(data.email)
    auth_service = get_auth_service(db)

    try:
        result = auth_service.login(data)
        # Clear failed attempts on successful login
        lockout_manager.clear_attempts(data.email)
        return result
    except Exception as e:
        # Record failed attempt on authentication failure
        if "Invalid email or password" in str(e):
            _record_failed_attempt(data.email)
        raise


@router.post(
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    responses={
        200: {"description": "Tokens refreshed successfully"},
        401: {"description": "Invalid or expired refresh token"},
        429: {"description": "Too many refresh attempts"},
    },
)
@limiter.limit(SIGN_IN_LIMIT, key_func=get_remote_address)
def refresh_tokens(
    request: Request,
    data: RefreshTokenRequest,
    db: Session = Depends(get_db),
) -> TokenResponse:
    """
    Refresh access and refresh tokens.

    Uses a valid refresh token to obtain new access and refresh tokens.
    The old refresh token should be discarded after this call.

    - **refresh_token**: Valid refresh token

    Rate limited per client address (SIGN_IN_LIMIT).
    """
    auth_service = get_auth_service(db)
    return auth_service.refresh_tokens(data.refresh_token)


@router.get(
    "/me",
    response_model=UserResponse,
    status_code=status.HTTP_200_OK,
    responses={
        200: {"description": "Current user information"},
        401: {"description": "Not authenticated"},
    },
)
def get_current_user_info(
    current_user: TokenPayload = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserResponse:
    """
    Get the current authenticated user's information.

    Requires a valid access token in the Authorization header.
    """
    auth_service = get_auth_service(db)
    user = auth_service.get_user_by_id(current_user.sub)

    if user is None:
        raise NotFoundError(resource="User", identifier=current_user.sub)

    from app.db.models import UserRole
    return UserResponse(
        id=user.id,
        email=user.email,  # type: ignore[arg-type]
        display_name=user.display_name,
        role=user.role.value if isinstance(user.role, UserRole) else user.role,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_200_OK,
    responses={
        200: {"description": "Logout successful"},
        401: {"description": "Not authenticated"},
    },
)
def logout(
    data: Optional[LogoutRequest] = None,
    current_user: TokenPayload = Depends(get_current_user),
) -> dict:
    """
    End the session of the access token: neither it nor any refresh token of
    the same sign-in is accepted again. Other sessions of the user stay open.

    If a refresh_token is provided, it will be added to the blacklist
    to prevent further use.

    - **refresh_token**: Optional refresh token to invalidate
    """
    if current_user.family_id:
        token_blacklist.revoke_family(
            current_user.family_id,
            datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        )
    if data and data.refresh_token:
        # Only revoke a token whose signature verifies and that carries its own jti.
        token_data = decode_token(data.refresh_token)
        jti = token_data.get("jti") if token_data else None
        if token_data and jti:
            exp_ts = token_data.get("exp")
            expires_at = (
                datetime.fromtimestamp(exp_ts, tz=timezone.utc) if exp_ts else current_user.exp
            )
            blacklist_token(token_id=jti, expires_at=expires_at)

    return {"message": "Successfully logged out"}


@router.post("/password", response_model=MessageResponse)
def change_password(
    data: ChangePasswordRequest,
    current_user: TokenPayload = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Change the password, giving the current one. The user's other sessions end."""
    auth_service = get_auth_service(db)
    user = _confirm_password(auth_service, current_user.sub, data.current_password)
    auth_service.set_password(user, data.password, keep_family=current_user.family_id)
    return MessageResponse(message="Password changed")


@router.post("/password/forgot", response_model=MessageResponse)
@limiter.limit(SIGN_IN_LIMIT)
def forgot_password(
    request: Request,
    data: ForgotPasswordRequest,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Email a link that sets a new password. The answer does not tell if the account exists."""
    if not email_service.is_configured():
        raise ExternalServiceError(
            message="Password recovery is not available on this server. Contact an administrator.",
            code="PASSWORD_RECOVERY_UNAVAILABLE",
        )
    reset = get_auth_service(db).password_reset_token(data.email)
    if reset is not None:
        background.add_task(email_service.send_password_reset, *reset)
    return MessageResponse(
        message="If an account has this address, it will receive a link to choose a new password."
    )


@router.post("/password/reset", response_model=MessageResponse)
@limiter.limit(SIGN_IN_LIMIT)
def reset_password(
    request: Request,
    data: ResetPasswordRequest,
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Choose a new password with the emailed token, which works once. Every session ends."""
    user = get_auth_service(db).reset_password(data.token, data.password)
    lockout_manager.clear_attempts(user.email or "")
    return MessageResponse(message="Password changed")


@router.delete("/me", response_model=MessageResponse)
def delete_account(
    data: DeleteAccountRequest,
    current_user: TokenPayload = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Delete the account and its personal data, giving the password. It cannot be undone."""
    auth_service = get_auth_service(db)
    user = _confirm_password(auth_service, current_user.sub, data.password)
    auth_service.delete_account(user)
    return MessageResponse(message="Account deleted")
