"""The production stack as a browser sees it: every request goes to Caddy."""
import json
import os
import re
import secrets
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

SITE = os.environ.get("SITE_URL", "http://localhost")
ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "Lanterna&Valentino-42"
MIME = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
CITATIONS = "\x00CITATIONS\x00"


def compose(*args: str) -> str:
    """Run docker compose on the stack: for outages and restarts, which no user can cause."""
    command = ["docker", "compose", "-f", "infra/docker-compose.yml", *args]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert result.returncode == 0, f"{' '.join(command)}: {result.stderr[-2000:]}"
    return result.stdout


def wait_for(what: str, check: Callable[[], Any], minutes: float, every: float = 3) -> Any:
    """Return the first true value of check."""
    deadline = time.monotonic() + minutes * 60
    while True:
        if value := check():
            return value
        assert time.monotonic() < deadline, f"{what}: not after {minutes} minutes"
        time.sleep(every)


def health() -> dict[str, str]:
    try:
        return httpx.get(f"{SITE}/health", timeout=20).json()
    except (httpx.HTTPError, ValueError):
        return {}


@dataclass
class Answer:
    pieces: list[str] = field(default_factory=list)
    citations: list[dict] = field(default_factory=list)
    first: float = 0
    end: float = 0

    @property
    def text(self) -> str:
        return "".join(self.pieces)


class Browser:
    """One user: the cookies of NextAuth, and the access token that the pages send to the API."""

    def __init__(self) -> None:
        self.http = httpx.Client(base_url=SITE, timeout=60)
        self.email = f"release-{secrets.token_hex(6)}@example.com"
        self.token = ""

    @classmethod
    def signed_up(cls) -> "Browser":
        browser = cls()
        response = browser.http.post(
            "/api/auth/register",
            json={"email": browser.email, "password": PASSWORD, "display_name": "Release Test"},
        )
        assert response.status_code == 201, response.text
        browser.sign_in()
        return browser

    def _csrf(self) -> str:
        return self.http.get("/api/auth/csrf").json()["csrfToken"]

    def sign_in(self, password: str = PASSWORD) -> httpx.Response:
        response = self.http.post(
            "/api/auth/callback/credentials",
            data={
                "email": self.email,
                "password": password,
                "csrfToken": self._csrf(),
                "callbackUrl": f"{SITE}/dashboard",
                "json": "true",
            },
        )
        if response.status_code == 200:
            self.token = self.session()["user"]["accessToken"]
        return response

    def session(self) -> dict[str, Any]:
        response = self.http.get("/api/auth/session")
        assert response.status_code == 200, response.text
        return response.json()

    def sign_out(self) -> httpx.Response:
        return self.http.post(
            "/api/auth/signout",
            data={"csrfToken": self._csrf(), "callbackUrl": f"{SITE}/login", "json": "true"},
        )

    def send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Send one request to the API and, like the pages, renew an expired token once."""
        response = self.http.request(method, f"/api{path}", headers=self._bearer(), **kwargs)
        if response.status_code == 401:
            self.token = self.session()["user"]["accessToken"]
            response = self.http.request(method, f"/api{path}", headers=self._bearer(), **kwargs)
        return response

    def _bearer(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def get(self, path: str) -> Any:
        response = self.send("GET", path)
        assert response.status_code == 200, f"GET {path}: {response.status_code} {response.text}"
        return response.json()

    def post(self, path: str, body: Any = None, **kwargs: Any) -> Any:
        response = self.send("POST", path, json=body, **kwargs)
        assert response.is_success, f"POST {path}: {response.status_code} {response.text}"
        return response.json()

    def create_course(self, title: str) -> str:
        return self.post("/courses", {"title": title, "description": "Release test"})["id"]

    def upload(self, course: str, path: Path) -> str:
        file = (path.name, path.read_bytes(), MIME[path.suffix])
        response = self.send(
            "POST",
            f"/courses/{course}/documents",
            files={"file": file},
            data={"document_type": "lecture"},
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    def wait_until_processed(self, document: str, minutes: float = 15) -> dict[str, Any]:
        def ended() -> dict | None:
            detail = self.get(f"/documents/{document}")
            return detail if detail["status"] in ("ready", "error") else None

        return wait_for(f"document {document}", ended, minutes)

    def ask(self, course: str, action: str, query: str, stop_at_first: bool = False) -> Answer:
        """Read the stream of the study page. The connection may be silent for 60 s at most."""
        answer = Answer()
        start = time.monotonic()
        with self.http.stream(
            "POST",
            f"/api/courses/{course}/study/stream",
            json={"action": action, "query": query},
            headers=self._bearer(),
        ) as response:
            assert response.status_code == 200, response.read().decode()
            for line in response.iter_lines():
                if not line.startswith("data: "):
                    continue
                if line == "data: [DONE]":
                    answer.end = time.monotonic() - start
                    return answer
                piece = json.loads(line.removeprefix("data: "))
                assert not piece.startswith("[ERROR]"), piece
                if piece.startswith(CITATIONS):
                    answer.citations = json.loads(piece.removeprefix(CITATIONS))
                    continue
                answer.first = answer.first or time.monotonic() - start
                answer.pieces.append(piece)
                if stop_at_first:
                    return answer
        raise AssertionError(f"The answer ended without [DONE]: {answer.text}")


def api_address_in_pages() -> set[str]:
    """The addresses of the API in the scripts that the sign-up page loads."""
    page = httpx.get(f"{SITE}/signup", timeout=30).text
    scripts = set(re.findall(r'src="(/_next/static/[^"]+\.js)"', page))
    code = "".join(httpx.get(f"{SITE}{path}", timeout=30).text for path in scripts)
    # Not http://localhost:3000/api/auth, a default inside NextAuth.
    return set(re.findall(r"https?://[\w.:-]+/api\b(?!/auth)", code))
