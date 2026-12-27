"""The benchmark starts when a file that retrieval uses changes (.github/rag-paths.txt)."""
import ast
import re
from pathlib import Path

import pytest

_REPO = Path(__file__).parents[4]
_PATTERNS = (_REPO / ".github/rag-paths.txt").read_text(encoding="utf-8").split()

# Imported by the retrieval code, but shared by the whole API: they do not decide which passages come back.
_NOT_RETRIEVAL = {
    "services/ai/app/core/config.py",
    "services/ai/app/db/models.py",
    "services/ai/app/db/session.py",
    "services/ai/app/repositories/__init__.py",
    "services/ai/app/services/__init__.py",
}


def _starts_the_benchmark(path: str) -> bool:
    return any(re.search(pattern, path) for pattern in _PATTERNS)


def _imported_files(path: str) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse((_REPO / path).read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            names |= {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
        elif isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
    modules = {f"services/ai/{name.replace('.', '/')}" for name in names if name.startswith("app.")}
    candidates = {file for module in modules for file in (f"{module}.py", f"{module}/__init__.py")}
    return {file for file in candidates if (_REPO / file).exists()}


def test_every_file_that_retrieval_imports_starts_the_benchmark():
    todo = [str(p.relative_to(_REPO).as_posix()) for p in (_REPO / "services/ai/app/rag").glob("*.py")]
    seen = set()
    while todo:
        path = todo.pop()
        if path not in seen | _NOT_RETRIEVAL:
            seen.add(path)
            todo += _imported_files(path)
    assert "services/ai/app/services/qvac_router.py" in seen
    assert sorted(path for path in seen if not _starts_the_benchmark(path)) == []


@pytest.mark.parametrize("path, expected", [
    ("services/ai/app/services/qvac_router.py", True),
    ("services/ai/app/workers/pipeline.py", True),
    ("workers/qvac-service/src/embedding-queue.js", True),
    ("workers/qvac-service/qvac.config.json", True),
    ("services/ai/app/services/chat_service.py", False),
    ("apps/web/src/app/page.tsx", False),
])
def test_only_retrieval_changes_start_the_benchmark(path, expected):
    assert (_REPO / path).exists()
    assert _starts_the_benchmark(path) == expected
