"""An open page renews its session. Run this file late: the session has to be 29 minutes old."""
import base64
import json
import time


def _expiry(token: str) -> int:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"]


def test_a_session_is_renewed_before_it_ends(early_user):
    old = early_user.token
    # The web app renews a token in its last minute.
    time.sleep(max(0, _expiry(old) - 50 - time.time()))

    new = early_user.session()["user"]["accessToken"]

    assert _expiry(new) > _expiry(old)
    early_user.token = new
    assert early_user.get("/auth/me")["email"] == early_user.email


def test_a_page_open_for_longer_than_the_token_keeps_working(early_user):
    time.sleep(max(0, _expiry(early_user.token) + 5 - time.time()))

    # The API refuses the old token, and the page renews it and asks again.
    assert early_user.get("/auth/me")["email"] == early_user.email
