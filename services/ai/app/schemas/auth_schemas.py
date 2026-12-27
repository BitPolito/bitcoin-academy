"""Pydantic schemas for authentication DTOs."""
import re
from typing import Optional, Any

import bleach
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator
from zxcvbn import zxcvbn

# Sequential patterns to detect
SEQUENTIAL_PATTERNS = [
    "123456789", "987654321", "abcdefgh", "hgfedcba",
    "qwertyuiop", "asdfghjkl", "zxcvbnm",
]


def plain_text(value: str) -> str:
    """Undo the escaping of bleach. Dropping < and > keeps the result free of tags."""
    return value.replace("&lt;", "").replace("&gt;", "").replace("&amp;", "&")


def sanitize_string(value: str, max_length: int = 1000) -> str:
    """
    Sanitize a string input to prevent XSS and injection attacks.

    Args:
        value: The string to sanitize
        max_length: Maximum allowed length

    Returns:
        Sanitized string
    """
    if not value:
        return value
    # Truncate to max length
    value = value[:max_length]
    # Remove HTML tags. bleach also escapes the rest, but the pages that show it do that.
    value = plain_text(bleach.clean(value, tags=[], strip=True))
    # Remove null bytes and other control characters
    value = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', value)
    return value.strip()


class LoginRequest(BaseModel):
    """Request schema for user login."""

    email: EmailStr = Field(..., description="User email address")
    password: str = Field(..., min_length=1, max_length=128,
                          description="User password")

    @field_validator("password")
    @classmethod
    def sanitize_password_input(cls, v: str) -> str:
        """Basic sanitization for password - no HTML allowed."""
        # Remove null bytes
        return re.sub(r'[\x00]', '', v)


def password_contains_email(password: str, email: str) -> bool:
    """Whether the part of the address before the @ is in the password."""
    email_local = email.split('@')[0].lower()
    return len(email_local) >= 3 and email_local in password.lower()


class NewPassword(BaseModel):
    """A password the user is choosing, checked for strength."""

    password: str = Field(
        ...,
        min_length=12,  # NIST recommends 12+ characters
        max_length=128,
        description="User password (min 12 characters, must be strong)"
    )

    @field_validator("password")
    @classmethod
    def validate_password_strength(cls, v: str) -> str:
        """
        Validate password meets strength requirements.

        Implements NIST SP 800-63B guidelines:
        - Minimum 12 characters (Field above)
        - Check for sequential patterns
        - Use zxcvbn for common passwords and entropy analysis
        """
        # Check for uppercase
        if not re.search(r"[A-Z]", v):
            raise ValueError(
                "Password must contain at least one uppercase letter")

        # Check for lowercase
        if not re.search(r"[a-z]", v):
            raise ValueError(
                "Password must contain at least one lowercase letter")

        # Check for digit
        if not re.search(r"\d", v):
            raise ValueError("Password must contain at least one digit")

        # Check for special character
        if not re.search(r"[!@#$%^&*(),.?\":{}|<>_\-+=\[\]\\;'/`~]", v):
            raise ValueError(
                "Password must contain at least one special character")

        # Check for sequential patterns
        v_lower = v.lower()
        for pattern in SEQUENTIAL_PATTERNS:
            if pattern in v_lower or pattern[::-1] in v_lower:
                raise ValueError(
                    "Password contains sequential characters. Please choose a more complex password")

        # Check for repeated characters (e.g., "aaa", "111")
        if re.search(r'(.)\1{2,}', v):
            raise ValueError(
                "Password contains too many repeated characters")

        # Use zxcvbn for entropy analysis
        result = zxcvbn(v)
        if result['score'] < 2:  # Score 0-4, require at least 2 (fair)
            feedback = result.get('feedback', {})
            suggestions = feedback.get('suggestions', [])
            warning = feedback.get('warning', '')

            error_msg = "Password is too weak"
            if warning:
                error_msg += f": {warning}"
            elif suggestions:
                error_msg += f". {suggestions[0]}"

            raise ValueError(error_msg)

        return v


class RegisterRequest(NewPassword):
    """Request schema for user registration."""

    email: EmailStr = Field(..., description="User email address")
    display_name: Optional[str] = Field(
        None,
        min_length=2,
        max_length=100,
        description="User display name"
    )

    @field_validator("display_name")
    @classmethod
    def sanitize_display_name(cls, v: Optional[str]) -> Optional[str]:
        """Sanitize display name to prevent XSS."""
        if v is None:
            return v
        v = sanitize_string(v, max_length=100)
        if len(v) < 2:
            raise ValueError("Display name must have at least 2 characters")
        return v

    @model_validator(mode='after')
    def check_password_not_contains_email(self) -> 'RegisterRequest':
        """Ensure password doesn't contain parts of the email."""
        if password_contains_email(self.password, self.email):
            raise ValueError(
                "Password should not contain your email address")

        return self


class ChangePasswordRequest(NewPassword):
    """Request schema for changing the password of the signed-in user."""

    current_password: str = Field(..., min_length=1, max_length=128)


class ForgotPasswordRequest(BaseModel):
    """Request schema for the email that recovers a password."""

    email: EmailStr


class ResetPasswordRequest(NewPassword):
    """Request schema for choosing a new password with an emailed token."""

    token: str = Field(..., max_length=1000)


class DeleteAccountRequest(BaseModel):
    """Request schema for deleting the signed-in user's account."""

    password: str = Field(..., min_length=1, max_length=128)


class TokenResponse(BaseModel):
    """Response schema for authentication tokens."""

    access_token: str = Field(..., description="JWT access token")
    refresh_token: str = Field(..., description="JWT refresh token")
    token_type: str = Field(default="bearer", description="Token type")
    expires_in: int = Field(...,
                            description="Access token expiration in seconds")


class UserResponse(BaseModel):
    """Response schema for user information."""

    id: str = Field(..., description="User ID")
    email: str = Field(..., description="User email")
    display_name: Optional[str] = Field(None, description="User display name")
    role: str = Field(..., description="User role")

    @field_validator("display_name")
    @classmethod
    def show_plain_display_name(cls, v: Optional[str]) -> Optional[str]:
        """Names stored by earlier versions are HTML-escaped."""
        return plain_text(v) if v else v

    class Config:
        from_attributes = True


class AuthResponse(BaseModel):
    """Response schema for successful authentication."""

    user: UserResponse
    tokens: TokenResponse


class RefreshTokenRequest(BaseModel):
    """Request schema for token refresh."""

    refresh_token: str = Field(..., description="JWT refresh token")


class LogoutRequest(BaseModel):
    """Request schema for logout."""

    refresh_token: Optional[str] = Field(
        None,
        description="Optional refresh token to invalidate"
    )


class ErrorResponse(BaseModel):
    """Response schema for error messages."""

    detail: str = Field(..., description="Error message")
    code: Optional[str] = Field(None, description="Error code")


class MessageResponse(BaseModel):
    """Response schema for simple messages."""

    message: str = Field(..., description="Response message")
