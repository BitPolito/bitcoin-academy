"""Sign up, sign in through NextAuth and sign out. test_renewal.py renews the session."""
import httpx

from stack import SITE, Browser, api_address_in_pages


def test_the_pages_call_the_api_at_the_address_of_the_site():
    assert api_address_in_pages() == {f"{SITE}/api"}


def test_sign_up_and_sign_in(early_user):
    session = early_user.session()

    assert session["user"]["email"] == early_user.email
    assert session["user"]["role"] == "student"
    assert early_user.get("/auth/me")["email"] == early_user.email
    assert early_user.http.get("/dashboard").status_code == 200


def test_a_wrong_password_does_not_sign_in():
    user = Browser.signed_up()
    user.http.cookies.clear()

    response = user.sign_in("Wrong&Password-42")

    assert response.status_code == 401
    assert "error=CredentialsSignin" in response.json()["url"]
    assert user.session() == {}


def test_after_sign_in_and_sign_out_the_user_stays_on_the_site():
    user = Browser.signed_up()

    assert user.sign_in().json()["url"] == f"{SITE}/dashboard"
    assert user.sign_out().json()["url"] == f"{SITE}/login"


def test_after_sign_out_the_old_session_is_refused():
    user = Browser.signed_up()
    old_cookies = httpx.Cookies(user.http.cookies)
    assert user.http.get("/dashboard").status_code == 200

    user.sign_out()

    assert user.session() == {}
    page = user.http.get("/dashboard")
    assert page.status_code == 307 and "/login" in page.headers["location"]
    # Someone who copied the cookie gets no data with it.
    copy = Browser()
    copy.http.cookies = old_cookies
    copy.token = user.token
    assert copy.send("GET", "/auth/me").status_code == 401
    assert copy.send("GET", "/courses").status_code == 401
