"""What the sign-up form accepts."""
import pytest
from pydantic import ValidationError

from app.schemas.auth_schemas import LoginRequest, RegisterRequest, UserResponse

GOOD_PASSWORD = "Vexing-Otter-42-Lamp"


def _register(**fields) -> RegisterRequest:
    return RegisterRequest(**{"email": "luca@example.com", "password": GOOD_PASSWORD, **fields})


@pytest.mark.parametrize("password,reason", [
    ("Vex-Otter-4", "at least 12"),
    ("vexing-otter-42-lamp", "uppercase"),
    ("VEXING-OTTER-42-LAMP", "lowercase"),
    ("Vexing-Otter-Lamp", "digit"),
    ("VexingOtter42Lamp", "special character"),
    ("Password123!", "commonly used"),
    ("Qwertyuiop-9-!", "sequential"),
    ("Poiuytrewq-9-!", "sequential"),
    ("Vexxx-Otter-42-Lamp", "repeated"),
    ("My-Luca-Otter-42", "email"),
])
def test_weak_password_is_refused_with_the_reason(password, reason):
    with pytest.raises(ValidationError, match=reason):
        _register(password=password)


def test_strong_password_is_kept_unchanged():
    assert _register().password == GOOD_PASSWORD


@pytest.mark.parametrize("sent,stored", [
    (None, None),
    ("Renè O'Brien", "Renè O'Brien"),
    ("<b>Luca</b> ", "Luca"),
    ("Lu\x00ca", "Luca"),
    ("Rossi & Figli", "Rossi & Figli"),
    ("Sole&notte", "Sole&notte"),  # "&not" is an HTML entity too
    ("<script>alert(1)</script>", "alert(1)"),
    ("&lt;img src=x onerror=alert(1)&gt;", "img src=x onerror=alert(1)"),  # escaped by the sender
])
def test_display_name_is_cleaned(sent, stored):
    assert _register(display_name=sent).display_name == stored


@pytest.mark.parametrize("name", ["L", "    ", "<b></b>", "<i>L</i>"])
def test_display_name_without_two_visible_characters_is_refused(name):
    with pytest.raises(ValidationError, match="2 characters"):
        _register(display_name=name)


@pytest.mark.parametrize("stored,shown", [
    (None, None),
    ("Rossi & Figli", "Rossi & Figli"),
    ("Sole&notte", "Sole&notte"),  # "&not" is an HTML entity too
    ("Rossi &amp; Figli", "Rossi & Figli"),  # stored before names were kept as plain text
    ("&lt;b&gt;Luca", "bLuca"),
])
def test_display_name_is_shown_as_plain_text(stored, shown):
    assert UserResponse(id="u", email="luca@example.com", role="student", display_name=stored).display_name == shown


def test_login_does_not_apply_the_sign_up_rules():
    """An account made under older rules must still be able to log in."""
    assert LoginRequest(email="luca@example.com", password="old").password == "old"
