"""Sends emails through the SMTP server in the settings."""
import logging
import smtplib
import ssl
from email.message import EmailMessage

import limits

from app.core.config import settings
from app.core.rate_limit import limiter

logger = logging.getLogger(__name__)

# Anyone can ask for an email to any account: do not let them fill its inbox.
# The links live as long, so the owner is never left without one that works.
_RESET_EMAILS_PER_ADDRESS = limits.parse("3/30 minutes")


def is_configured() -> bool:
    return bool(settings.SMTP_HOST and settings.SMTP_FROM)


def _send(to: str, subject: str, body: str) -> None:
    message = EmailMessage()
    message["From"] = settings.SMTP_FROM
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)

    tls = ssl.create_default_context()
    smtp: smtplib.SMTP
    if settings.SMTP_PORT == 465:
        smtp = smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15, context=tls)
    else:
        smtp = smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15)
    with smtp:
        if settings.SMTP_PORT != 465:
            smtp.starttls(context=tls)
        if settings.SMTP_USER:
            smtp.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
        smtp.send_message(message)


def send_password_reset(to: str, token: str) -> None:
    """Email the link that sets a new password. Runs after the response, so it only logs errors."""
    try:
        if not limiter.limiter.hit(_RESET_EMAILS_PER_ADDRESS, "password-reset", to.lower()):
            logger.warning("Password reset email not sent: too many for the same address")
            return
        # After the # the browser keeps the token to itself: it reaches no server log.
        link = f"{settings.WEB_URL}/reset-password#{token}"
        _send(
            to,
            "Reset your BitPolito Academy password",
            "Someone asked to reset the password of your BitPolito Academy account.\n\n"
            f"To choose a new password, open this link within "
            f"{settings.PASSWORD_RESET_EXPIRE_MINUTES} minutes:\n\n{link}\n\n"
            "If it was not you, ignore this email: your password does not change.\n",
        )
    except Exception:
        logger.exception("Password reset email not sent")
