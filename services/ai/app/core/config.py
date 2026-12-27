import hashlib
import hmac
import os
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import uuid

import bcrypt as _bcrypt
import jwt
from dotenv import load_dotenv
from pydantic import BaseModel

# Load environment variables from .env file
BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / ".env")

logger = logging.getLogger(__name__)


def _normalize_database_url(url: str) -> str:
    """Normalize legacy postgresql:// schemes for SQLAlchemy 2.1+."""
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url[len("postgresql://"):]
    return url


class Settings:
    """Application settings and configuration with security validation."""

    # Database Configuration - MUST be provided via environment
    DATABASE_URL: str = _normalize_database_url(os.getenv("DATABASE_URL", ""))
    if not DATABASE_URL:
        raise ValueError(
            "❌ CRITICAL: DATABASE_URL environment variable must be set. "
            "Set it before starting the application."
        )

    # Mask sensitive data in logs
    _DATABASE_URL_DISPLAY = (
        DATABASE_URL.split("//")[0] + "//***:***@" + DATABASE_URL.split("@")[1]
        if "@" in DATABASE_URL
        else DATABASE_URL
    )
    logger.info(f"Database connected: {_DATABASE_URL_DISPLAY}")

    # JWT Configuration - MUST be provided via environment
    SECRET_KEY: str = os.getenv("SECRET_KEY", "")
    if not SECRET_KEY:
        raise ValueError(
            "❌ CRITICAL: SECRET_KEY environment variable must be set. "
            'Generate a secure key with: python -c "import secrets; print(secrets.token_urlsafe(32))"'
        )
    if len(SECRET_KEY) < 32:
        raise ValueError(
            f"❌ CRITICAL: SECRET_KEY must be at least 32 characters long. "
            f"Current length: {len(SECRET_KEY)} characters"
        )

    # Security: Reject obviously insecure SECRET_KEY values
    INSECURE_KEY_PATTERNS = [
        "change_me", "changeme", "secret", "password", "123456",
        "your-secret", "your_secret", "example", "test", "demo",
        "development", "placeholder", "fixme", "todo"
    ]
    SECRET_KEY_LOWER = SECRET_KEY.lower()
    for pattern in INSECURE_KEY_PATTERNS:
        if pattern in SECRET_KEY_LOWER:
            raise ValueError(
                f"❌ CRITICAL: SECRET_KEY contains insecure pattern '{pattern}'. "
                'Generate a secure key with: python -c "import secrets; print(secrets.token_urlsafe(32))"'
            )

    ALGORITHM = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES = int(
        os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))
    REFRESH_TOKEN_EXPIRE_DAYS = int(
        os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "7"))
    REFRESH_TOKEN_GRACE_SECONDS = int(
        os.getenv("REFRESH_TOKEN_GRACE_SECONDS", "10"))

    PASSWORD_RESET_EXPIRE_MINUTES = 30

    # Address of the web app, for the links in emails.
    WEB_URL: str = os.getenv("WEB_URL", "http://localhost:3000").rstrip("/")
    # Password recovery needs SMTP_HOST and SMTP_FROM; without them it is off.
    SMTP_HOST: str = os.getenv("SMTP_HOST", "")
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER: str = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM: str = os.getenv("SMTP_FROM", "")

    # Debug mode — enables /api/debug/* endpoints
    DEBUG_MODE: bool = os.getenv("DEBUG_MODE", "").lower() in ("true", "1", "yes")

    # Quiz — single source of truth for the passing threshold (was hardcoded
    # as 75 in quizzes_api.py and 70 in lesson_service.py; those conflicted).
    QUIZ_PASSING_SCORE: int = int(os.getenv("QUIZ_PASSING_SCORE", "70"))

    # QVAC inference ladder (docs/agent-memory-plan.md, Fase 0). Only one QVAC
    # worker is deployed today, so both default to the existing QVAC_SERVICE_URL —
    # set them independently once a separate local/server deploy exists. Every
    # call site resolves its endpoint through app.services.qvac_router.resolve()
    # (task_type -> Route), which reads QVAC_LOCAL_URL/QVAC_SERVER_URL below —
    # no module outside this file reads QVAC_SERVICE_URL directly.
    _QVAC_SERVICE_URL_DEFAULT = os.getenv("QVAC_SERVICE_URL", "http://localhost:3001")
    QVAC_SERVICE_URL: str = _QVAC_SERVICE_URL_DEFAULT
    QVAC_LOCAL_URL: str = os.getenv("QVAC_LOCAL_URL", _QVAC_SERVICE_URL_DEFAULT)
    QVAC_SERVER_URL: str = os.getenv("QVAC_SERVER_URL", _QVAC_SERVICE_URL_DEFAULT)
    # os.getenv only substitutes its default when the var is unset — if it's
    # SET but blank (e.g. an unfilled templated .env line), it stays "".
    # Fail fast here instead of booting with a client pointed at base_url=""
    # that only breaks at request time (httpx.UnsupportedProtocol).
    if not QVAC_LOCAL_URL:
        raise ValueError(
            "❌ INVALID: QVAC_LOCAL_URL is set but empty. Unset it to use the default, or provide a value."
        )
    if not QVAC_SERVER_URL:
        raise ValueError(
            "❌ INVALID: QVAC_SERVER_URL is set but empty. Unset it to use the default, or provide a value."
        )

    # Manual hardware-tier override ("A"|"B"|"C"|"D"); empty string = auto-detect
    # (see app.services.hardware_tier.detect_tier).
    HARDWARE_TIER: str = os.getenv("HARDWARE_TIER", "").strip().upper()
    if HARDWARE_TIER and HARDWARE_TIER not in ("A", "B", "C", "D"):
        raise ValueError(
            f"❌ INVALID: HARDWARE_TIER must be one of A, B, C, D (or unset). Got: {HARDWARE_TIER}"
        )

    # Environment validation
    ENVIRONMENT = os.getenv("ENVIRONMENT", "development")
    if ENVIRONMENT not in ["development", "staging", "production"]:
        raise ValueError(
            f"❌ INVALID: ENVIRONMENT must be one of: development, staging, production. "
            f"Got: {ENVIRONMENT}"
        )
    if ENVIRONMENT == "production" and DEBUG_MODE:
        raise ValueError(
            "❌ CRITICAL: DEBUG_MODE must be off in production: /api/debug/* shows how answers are built."
        )
    if ENVIRONMENT == "production" and "change-me" in SECRET_KEY_LOWER:
        raise ValueError(
            "❌ CRITICAL: SECRET_KEY is the published example value. Set your own in production."
        )
    if ENVIRONMENT == "production" and ":bitcoin_academy@" in DATABASE_URL:
        raise ValueError(
            "❌ CRITICAL: the database password is the published example value. "
            "Set your own in production, in both POSTGRES_PASSWORD and DATABASE_URL."
        )


settings = Settings()


class TokenPayload(BaseModel):
    """JWT token payload structure."""

    sub: str  # User ID
    email: str
    role: str
    exp: datetime
    iat: datetime
    type: str  # 'access' or 'refresh'
    jti: str = ""  # JWT ID — empty string for tokens issued before this field was added
    family_id: str = ""  # Refresh-token lineage; empty for legacy access tokens


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return _bcrypt.checkpw(
            plain_password.encode("utf-8")[:72],
            hashed_password.encode("utf-8"),
        )
    except ValueError:
        return False


def get_password_hash(password: str) -> str:
    return _bcrypt.hashpw(
        password.encode("utf-8")[:72],
        _bcrypt.gensalt(),
    ).decode("utf-8")


def create_access_token(
    user_id: str,
    email: str,
    role: str,
    expires_delta: Optional[timedelta] = None,
    family_id: Optional[str] = None,
    issued_at: Optional[datetime] = None,
) -> str:
    """
    Create a JWT access token.

    Args:
        user_id: The user's unique identifier.
        email: The user's email address.
        role: The user's role (student, instructor, admin).
        expires_delta: Optional custom expiration time.

    Returns:
        The encoded JWT access token.
    """
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "exp": expire,
        "iat": (issued_at or now).timestamp(),  # with fractions, for revoke_user
        "type": "access",
        "jti": str(uuid.uuid4()),
        "family_id": family_id or "",
    }

    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_refresh_token(
    user_id: str,
    email: str,
    role: str,
    expires_delta: Optional[timedelta] = None,
    family_id: Optional[str] = None,
    issued_at: Optional[datetime] = None,
) -> str:
    """
    Create a JWT refresh token.

    Args:
        user_id: The user's unique identifier.
        email: The user's email address.
        role: The user's role.
        expires_delta: Optional custom expiration time.

    Returns:
        The encoded JWT refresh token.
    """
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "exp": expire,
        "iat": (issued_at or now).timestamp(),  # with fractions, for revoke_user
        "type": "refresh",
        "jti": str(uuid.uuid4()),
        "family_id": family_id or str(uuid.uuid4()),
    }

    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def _password_fingerprint(password_hash: Optional[str]) -> str:
    return hashlib.sha256((password_hash or "").encode()).hexdigest()


def create_password_reset_token(user_id: str, password_hash: Optional[str]) -> str:
    """Token that allows one password change: it is tied to the password it replaces."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "exp": now + timedelta(minutes=settings.PASSWORD_RESET_EXPIRE_MINUTES),
        "iat": now,
        "type": "password_reset",
        "password": _password_fingerprint(password_hash),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def is_password_reset_payload(payload: dict[str, Any], password_hash: Optional[str]) -> bool:
    """Whether a decoded token can still replace the password with this hash."""
    return payload.get("type") == "password_reset" and hmac.compare_digest(
        str(payload.get("password")), _password_fingerprint(password_hash)
    )


def decode_token(token: str) -> Optional[dict[str, Any]]:
    """
    Decode and validate a JWT token.

    Args:
        token: The JWT token to decode.

    Returns:
        The decoded payload if valid, None otherwise.
    """
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM]
        )
        return payload
    except jwt.PyJWTError:
        return None


def validate_access_token(token: str) -> Optional[TokenPayload]:
    """
    Validate an access token and return the payload.

    Args:
        token: The JWT access token to validate.

    Returns:
        TokenPayload if valid access token, None otherwise.
    """
    payload = decode_token(token)
    if payload is None:
        return None

    # Verify it's an access token
    if payload.get("type") != "access":
        return None

    try:
        return TokenPayload(
            sub=payload["sub"],
            email=payload["email"],
            role=payload["role"],
            exp=datetime.fromtimestamp(payload["exp"], tz=timezone.utc),
            iat=datetime.fromtimestamp(payload["iat"], tz=timezone.utc),
            type=payload["type"],
            jti=payload.get("jti", ""),
            family_id=payload.get("family_id", ""),
        )
    except (KeyError, ValueError):
        return None


def validate_refresh_token(token: str) -> Optional[TokenPayload]:
    """
    Validate a refresh token and return the payload.

    Args:
        token: The JWT refresh token to validate.

    Returns:
        TokenPayload if valid refresh token, None otherwise.
    """
    payload = decode_token(token)
    if payload is None:
        return None

    # Verify it's a refresh token
    if payload.get("type") != "refresh":
        return None

    try:
        return TokenPayload(
            sub=payload["sub"],
            email=payload["email"],
            role=payload["role"],
            exp=datetime.fromtimestamp(payload["exp"], tz=timezone.utc),
            iat=datetime.fromtimestamp(payload["iat"], tz=timezone.utc),
            type=payload["type"],
            jti=payload.get("jti", ""),
            family_id=payload.get("family_id", ""),
        )
    except (KeyError, ValueError):
        return None
