"""Settings the service must refuse to start with.

Settings are read at import time, so each case starts a new interpreter.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

_SERVICE_DIR = Path(__file__).resolve().parents[2]
_PRODUCTION = {
    "ENVIRONMENT": "production",
    "DATABASE_URL": "sqlite:///./never_opened.db",
    "SECRET_KEY": "k3Vq9-Zt7Lw2_Xb8Nf5Rj1Hc6Yp4Gm0Us",
    "CORS_ORIGINS": "https://academy.example.com",
    "ALLOWED_HOSTS": "academy.example.com",
    "DEBUG_MODE": "",
    "HARDWARE_TIER": "",
    "REDIS_URL": "",
}


def _run(*args: str, **overrides: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *args],
        cwd=_SERVICE_DIR,
        env={**os.environ, **_PRODUCTION, **overrides, "PYTHONUTF8": "1"},
        capture_output=True,
        encoding="utf-8",
        timeout=120,
    )


def test_production_starts_without_docs_or_debug_routes():
    result = _run("-c", "from app.main import app; print(*[r.path for r in app.routes if hasattr(r, 'path')])")

    assert result.returncode == 0, result.stderr
    for path in ("/docs", "/redoc", "/openapi.json", "/api/debug"):
        assert path not in result.stdout


@pytest.mark.parametrize("overrides,named", [
    ({"DATABASE_URL": ""}, "DATABASE_URL"),
    ({"SECRET_KEY": ""}, "SECRET_KEY"),
    ({"SECRET_KEY": "too-short"}, "SECRET_KEY"),
    ({"SECRET_KEY": "my-password-is-long-enough-to-pass"}, "SECRET_KEY"),
    # The values published in docker-compose.yml and .env.example.
    ({"SECRET_KEY": "CHANGE-ME-INSECURE-DEFAULT-32-CHARS!!"}, "SECRET_KEY"),
    ({"SECRET_KEY": "change-me-must-be-at-least-32-chars-long"}, "SECRET_KEY"),
    # The password published in docker-compose.yml and .env.example.
    ({"DATABASE_URL": "postgresql+psycopg2://bitcoin_academy:bitcoin_academy@postgres:5432/bitcoin_academy"},
     "POSTGRES_PASSWORD"),
    # /api/debug/* has no login check.
    ({"DEBUG_MODE": "true"}, "DEBUG_MODE"),
    ({"ENVIRONMENT": "prod"}, "ENVIRONMENT"),
    ({"HARDWARE_TIER": "Z"}, "HARDWARE_TIER"),
    ({"QVAC_LOCAL_URL": ""}, "QVAC_LOCAL_URL"),
    ({"QVAC_SERVER_URL": ""}, "QVAC_SERVER_URL"),
])
def test_unsafe_settings_are_refused(overrides, named):
    result = _run("-c", "import app.core.config", **overrides)
    assert result.returncode != 0
    assert named in result.stderr.splitlines()[-1]


@pytest.mark.parametrize("missing", ["CORS_ORIGINS", "ALLOWED_HOSTS"])
def test_production_requires_the_public_hosts(missing):
    result = _run("-c", "import app.main", **{missing: ""})
    assert result.returncode != 0
    assert missing in result.stderr


def test_example_settings_still_work_in_development():
    result = _run(
        "-c", "import app.core.config",
        ENVIRONMENT="development",
        SECRET_KEY="change-me-must-be-at-least-32-chars-long",
        DATABASE_URL="postgresql://bitcoin_academy:bitcoin_academy@localhost:5432/bitcoin_academy",
        DEBUG_MODE="true",
    )
    assert result.returncode == 0, result.stderr


def test_the_seed_script_does_not_print_the_database_password():
    result = _run("-m", "app.db.init_db", DATABASE_URL="postgresql://user:db-pass-word@db:5432/academy")
    assert result.returncode == 0, result.stderr
    assert "db-pass-word" not in result.stdout + result.stderr
