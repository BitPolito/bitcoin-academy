"""Contract stability — shapes other components depend on must not drift silently.

These are deliberately rigid. A failure here is not necessarily a bug: it means
a contract changed, and the change must be acknowledged by updating the test in
the same pull request. That is the point — the alternative is a field quietly
disappearing and breaking the frontend, the citation UI, or the debug surface
with no signal at review time.
"""
import os
import re
from pathlib import Path

import pytest

from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk, EvidencePack
from app.schemas.study_schemas import STUDY_ACTION_REGISTRY, StudyAction

_SERVICES_AI = Path(__file__).resolve().parents[2]
_REPO_ROOT = _SERVICES_AI.parents[1]


# ---------------------------------------------------------------------------
# Study action registry — the frontend renders its UI from this.
# ---------------------------------------------------------------------------

EXPECTED_ACTIONS = {
    "explain",
    "summarize",
    "retrieve",
    "open_questions",
    "quiz",
    "oral",
    "derive",
    "compare",
}


def test_study_action_set_is_stable():
    """Removing or renaming an action breaks the frontend and stored history."""
    actual = {a.value for a in StudyAction}
    assert actual == EXPECTED_ACTIONS, (
        "The study action set changed. Update EXPECTED_ACTIONS and the frontend "
        f"action bar together.\nAdded: {actual - EXPECTED_ACTIONS}\n"
        f"Removed: {EXPECTED_ACTIONS - actual}"
    )


def test_every_action_has_registry_metadata():
    """The dispatcher routes by registry metadata; a missing entry is a KeyError at runtime."""
    for action in StudyAction:
        assert action in STUDY_ACTION_REGISTRY, (
            f"StudyAction.{action.name} has no STUDY_ACTION_REGISTRY entry. "
            f"study_service._route would raise KeyError on this action."
        )


@pytest.mark.parametrize("action", list(StudyAction))
def test_registry_entries_are_fully_populated(action: StudyAction):
    """Every declared field must carry a usable value."""
    meta = STUDY_ACTION_REGISTRY[action]
    assert meta.name, f"{action.value}: empty display name"
    assert meta.description, f"{action.value}: empty description"
    assert meta.example_query, f"{action.value}: empty example query"
    assert meta.output_type in {"prose", "list", "chunks", "qa_pairs"}, (
        f"{action.value}: unexpected output_type {meta.output_type!r} — the "
        f"frontend switches on this value"
    )
    assert isinstance(meta.retrieval_required, bool)
    assert isinstance(meta.generation_required, bool)
    assert isinstance(meta.source_grounding_required, bool)


def test_retrieve_action_stays_generation_free():
    """`retrieve` returns raw passages; enabling generation would change its contract."""
    meta = STUDY_ACTION_REGISTRY[StudyAction.RETRIEVE]
    assert meta.retrieval_required is True
    assert meta.generation_required is False


def test_every_action_requires_retrieval():
    """The product is retrieval-first: no action may generate without evidence."""
    for action, meta in STUDY_ACTION_REGISTRY.items():
        assert meta.retrieval_required is True, (
            f"{action.value} does not require retrieval. This violates the "
            f"retrieval-first principle in docs/overview.md."
        )


# ---------------------------------------------------------------------------
# Evidence pack — the contract between retrieval and generation.
# ---------------------------------------------------------------------------

EXPECTED_PACK_FIELDS = {
    "query",
    "action",
    "chunks",
    "total_candidates",
    "ordering",
    "deduped_passages",
    "total_tokens_estimate",
    "truncated",
    "sources",
}

EXPECTED_ANCHOR_FIELDS = {
    "doc_id",
    "doc_name",
    "section",
    "page",
    "slide",
    "chunk_id",
    "chunk_type",
}


def test_evidence_pack_fields_are_stable():
    actual = set(EvidencePack.model_fields)
    assert actual == EXPECTED_PACK_FIELDS, (
        "EvidencePack changed shape. It is consumed by generation, the citation "
        f"UI and the debug endpoints.\nAdded: {actual - EXPECTED_PACK_FIELDS}\n"
        f"Removed: {EXPECTED_PACK_FIELDS - actual}"
    )


def test_citation_anchor_fields_are_stable():
    """Anchors are how a generated claim traces back to a page or slide."""
    actual = set(CitationAnchor.model_fields)
    assert actual == EXPECTED_ANCHOR_FIELDS, (
        f"CitationAnchor changed shape.\nAdded: {actual - EXPECTED_ANCHOR_FIELDS}\n"
        f"Removed: {EXPECTED_ANCHOR_FIELDS - actual}"
    )


def _anchor(chunk_id: str = "c1") -> CitationAnchor:
    return CitationAnchor(
        doc_id="doc-1",
        doc_name="lecture.pdf",
        section="Consensus",
        page=3,
        slide=None,
        chunk_id=chunk_id,
        chunk_type="paragraph",
    )


def test_context_block_emits_sequential_ref_markers():
    """Generation prompts instruct the model to cite [ref_N]; N must be 1-based
    and sequential, because study_service parses those markers back into citations."""
    pack = EvidencePack(
        query="q",
        action="explain",
        chunks=[],
        total_candidates=0,
        ordering=[],
        deduped_passages=["first passage", "second passage", "third passage"],
    )
    block = pack.context_block()

    markers = re.findall(r"\[ref_(\d+)\]", block)
    assert markers == ["1", "2", "3"], (
        f"context_block must number passages 1..N in order; got {markers}. "
        f"study_service._parse_citations maps [ref_N] to chunks[N-1]."
    )
    assert "first passage" in block


def test_context_block_is_empty_without_passages():
    """An empty pack must produce an empty context, not a stray separator."""
    pack = EvidencePack(
        query="q", action="explain", chunks=[],
        total_candidates=0, ordering=[], deduped_passages=[],
    )
    assert pack.context_block() == ""


def test_evidence_chunk_similarity_score_mirrors_score():
    chunk = EvidenceChunk(chunk_id="c1", text="t", score=0.87, anchor=_anchor())
    assert chunk.similarity_score == 0.87


def test_rerank_score_defaults_to_zero_meaning_not_reranked():
    """evidence_pack_service branches on rerank_score != 0.0 to decide the sort key."""
    chunk = EvidenceChunk(chunk_id="c1", text="t", score=0.5, anchor=_anchor())
    assert chunk.rerank_score == 0.0


# ---------------------------------------------------------------------------
# Configuration integrity — documented defaults must match code defaults.
# ---------------------------------------------------------------------------

def _env_example_defaults() -> dict[str, str]:
    defaults = {}
    for line in (_SERVICES_AI / ".env.example").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        defaults[name.strip()] = value.strip()
    return defaults


def _env_example_keys() -> set[str]:
    return set(_env_example_defaults())


def _readme_rag_defaults() -> dict[str, str]:
    """Defaults from the README '### RAG variables' table only — the table is
    scoped to services/ai, so matching the whole file would drag in unrelated
    config rows added elsewhere in the README."""
    readme = (_REPO_ROOT / "README.md").read_text(encoding="utf-8")
    section = re.search(
        r"^### RAG variables$(.*?)^(?:#|---)",
        readme,
        re.MULTILINE | re.DOTALL,
    )
    body = section.group(1) if section else ""
    return dict(re.findall(
        r"^\|\s*`([A-Z][A-Z0-9_]+)`\s*\|\s*`([^`]+)`\s*\|",
        body,
        re.MULTILINE,
    ))


def test_env_example_exists_and_is_populated():
    keys = _env_example_keys()
    assert len(keys) > 10, f"services/ai/.env.example looks empty: {keys}"


def test_required_settings_are_documented_in_env_example():
    """A setting with no default must be discoverable, or first boot fails cryptically."""
    keys = _env_example_keys()
    for required in ("DATABASE_URL", "SECRET_KEY", "ENVIRONMENT"):
        assert required in keys, (
            f"{required} is required at startup but absent from .env.example. "
            f"A new contributor cannot start the service."
        )


def test_readme_documents_the_rag_variables_that_exist():
    """Assert that documented variables are used by the API, QVAC, or Compose."""
    readme = (_REPO_ROOT / "README.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"^\|\s*`([A-Z][A-Z0-9_]+)`\s*\|", readme, re.MULTILINE))
    assert documented, "No configuration variables found in the README table"

    python_sources = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (_SERVICES_AI / "app").rglob("*.py")
    )
    qvac_sources = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (_REPO_ROOT / "workers" / "qvac-service" / "src").rglob("*.js")
    )
    qvac_variables = set(re.findall(r"\bprocess\.env\.([A-Z][A-Z0-9_]*)\b", qvac_sources))
    compose = (_REPO_ROOT / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
    compose_variables = set(re.findall(r"\$\{([A-Z][A-Z0-9_]+)[:}]", compose))
    for name in sorted(documented):
        assert name in python_sources or name in qvac_variables | compose_variables, (
            f"README documents `{name}` but no module reads it. Either the "
            f"variable was removed and the README is stale, or it is misspelled."
        )


def test_unpatched_chromadb_is_not_installed():
    """ChromaDB 0.4.17–1.5.9 has unpatched code-injection vulnerabilities."""
    manifests = [
        _SERVICES_AI / "pyproject.toml",
        _SERVICES_AI / "uv.lock",
        _REPO_ROOT / "workers" / "requirements.txt",
    ]
    for manifest in manifests:
        assert "chromadb" not in manifest.read_text(encoding="utf-8").lower(), (
            f"{manifest.relative_to(_REPO_ROOT)} reintroduced vulnerable ChromaDB"
        )


def test_python_dependencies_are_installed_from_uv_lock_everywhere():
    """CI (Linux) and developer setup must share one locked resolution.

    Two installs are deliberately not on uv.lock yet: the backend image keeps
    pip with the CPU-only torch build (uv.lock resolves the CUDA wheels on
    Linux, ~3 GB of NVIDIA libraries), and the Windows unit-test job still
    installs with pip. Both are tracked in #175.
    """
    ci = (_REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()
    dockerfile = (_SERVICES_AI / "Dockerfile").read_text()
    dockerignore = (_SERVICES_AI / ".dockerignore").read_text()
    setup_script = (_SERVICES_AI / "setup-dev.sh").read_text()

    assert "cache-dependency-glob: services/ai/uv.lock" in ci
    assert "uv sync --locked --extra dev" in ci
    assert "uv run --no-sync pytest" in ci
    assert "uv run --no-sync mypy" in ci

    assert "https://download.pytorch.org/whl/cpu torch" in dockerfile
    assert ".venv/" in dockerignore

    assert "uv sync --locked --extra dev" in setup_script
    assert "uv run --no-sync" in setup_script


def test_documented_rag_defaults_match_env_example_and_code():
    """Fail when a documented default drifts from the runnable configuration."""
    documented = _readme_rag_defaults()
    assert documented, "No defaults parsed from the README '### RAG variables' table"
    env_defaults = _env_example_defaults()
    sources = "\n".join(p.read_text(encoding="utf-8") for p in (_SERVICES_AI / "app").rglob("*.py"))

    for name, documented_default in sorted(documented.items()):
        assert name in env_defaults, f"{name} is documented but absent from .env.example"
        assert env_defaults[name] == documented_default, (
            f"{name}: README says {documented_default!r}, but .env.example uses "
            f"{env_defaults[name]!r}"
        )

        literal_defaults = set(re.findall(
            rf'os\.getenv\("{re.escape(name)}",\s*"([^"]*)"\)',
            sources,
        ))
        if literal_defaults:
            assert literal_defaults == {documented_default}, (
                f"{name}: README says {documented_default!r}, but code defaults are "
                f"{sorted(literal_defaults)!r}"
            )


def test_debug_mode_is_off_by_default():
    """Debug endpoints carry no authentication, so they must never be on by default."""
    from app.core.config import Settings

    saved = os.environ.pop("DEBUG_MODE", None)
    try:
        assert Settings.DEBUG_MODE is False or os.getenv("DEBUG_MODE"), (
            "DEBUG_MODE defaults to true. The debug router exposes unauthenticated "
            "retrieval and document inspection endpoints."
        )
    finally:
        if saved is not None:
            os.environ["DEBUG_MODE"] = saved
