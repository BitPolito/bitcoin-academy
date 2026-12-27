"""scripts/seed_demo.sh uses its published password on this computer only."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "seed_demo.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not (shutil.which("jq") and shutil.which("curl")),
    reason="needs bash, jq and curl",
)


@pytest.mark.parametrize(
    "address", ["https://academy.invalid", "http://localhost.invalid", "http://localhost:8000@academy.invalid"]
)
def test_asks_for_the_password_outside_this_computer(address):
    result = subprocess.run(
        ["bash", str(SCRIPT), address], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30
    )

    assert result.returncode == 1
    assert "A password is needed" in result.stderr
    assert "Attempting registration" not in result.stdout  # nothing was sent
