import os
from collections.abc import Callable, Iterator

import pytest

from stack import Browser

SUMMARY = os.environ.get("GITHUB_STEP_SUMMARY", os.devnull)
_notes: list[str] = []


@pytest.fixture(scope="session")
def note() -> Callable[[str], None]:
    """Add a measurement to the summary of the run."""

    def add(text: str) -> None:
        _notes.append(text)
        print(text)

    return add


@pytest.fixture(scope="session")
def early_user() -> Browser:
    """A user who signs in at the start of the run and leaves the page open."""
    return Browser.signed_up()


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    def rows() -> Iterator[str]:
        yield "| Test | Result | Seconds |"
        yield "|---|---|---|"
        for outcome in ("passed", "failed", "error"):
            for report in terminalreporter.stats.get(outcome, []):
                if report.when == "call" or outcome == "error":
                    yield f"| {report.nodeid} | {outcome} | {report.duration:.0f} |"
        yield ""
        yield from (f"- {text}" for text in _notes)

    lines = list(rows())
    terminalreporter.write_line("\n".join(lines))
    with open(SUMMARY, "a", encoding="utf-8") as summary:
        summary.write("\n".join(lines) + "\n")
