"""Options of the RAG evaluation suite (tests/test_rag.py).

The technical set is the one run against the open corpus (baselines, CI); the
Bitcoin Standard set is local-only because the book is copyrighted. A
metrics-only report must never carry corpus text, since baselines are committed.
"""
import importlib
import os
from unittest.mock import patch

import pytest


@pytest.fixture(scope="module")
def suite():
    # test_rag sets RAG_* defaults in os.environ at import; keep them out of
    # the rest of the test session.
    with patch.dict(os.environ):
        return importlib.import_module("tests.test_rag")


@pytest.mark.unit
def test_query_sets_split_technical_from_bitcoin_standard(suite):
    technical = suite.QUERY_SETS["technical"]
    standard = suite.QUERY_SETS["bitcoin-standard"]

    assert len(technical) == 41
    assert {cat for cat, _ in technical} == {"technical"}
    assert len(standard) == 35
    assert "technical" not in {cat for cat, _ in standard}
    assert len(suite.QUERY_SETS["all"]) == len(technical) + len(standard)


@pytest.mark.unit
def test_metrics_only_report_carries_no_corpus_text(suite):
    result = suite.QueryResult(
        idx=1, category="technical", query="What is a UTXO?",
        answer="An answer quoting the corpus.",
        citations=[suite.CitationResult(
            label="p. 1", section="Transactions", page=1, score=0.8,
            snippet="Verbatim corpus passage.",
        )],
        retrieval_used=True,
    )

    full = suite._to_dict(result)
    metrics = suite._to_dict(result, metrics_only=True)

    assert full["answer"] and full["citations"][0]["snippet"]
    assert "answer" not in metrics
    assert "snippet" not in metrics["citations"][0]
    assert metrics["citations"][0]["section"] == "Transactions"
    assert metrics["num_citations"] == 1


@pytest.mark.unit
def test_keywords_match_ignoring_case_and_punctuation(suite):
    assert suite.is_relevant("Uses SHA256 (SHA-256) twice.", ["sha 256"])
    assert suite.is_relevant("Many UTXOs are spent.", ["UTXO"])
    assert not suite.is_relevant("A blockchain explorer", ["block height", "mempool"])


@pytest.mark.unit
async def test_run_query_marks_each_ranked_passage_as_relevant_or_not(suite):
    from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk
    from app.services import chat_service

    # The keyword sits past the 200-character snippet: the full text counts.
    texts = ["x " * 200 + "a Merkle root", "nothing useful"]
    chunks = [
        EvidenceChunk(chunk_id=str(i), text=t, score=0.5, anchor=CitationAnchor(
            doc_id="d", doc_name="b", chunk_id=str(i), chunk_type="paragraph",
        ))
        for i, t in enumerate(texts)
    ]

    async def retrieval(*args, **kwargs):
        return chunks, chunks

    with patch.object(chat_service, "unified_retrieval", retrieval):
        result = await suite.run_query(
            "What is the Merkle tree and why is it used in Bitcoin?", "course", 1, "technical"
        )

    assert result.error is None
    assert [c.relevant for c in result.citations] == [True, False]
    assert [c["relevant"] for c in suite._to_dict(result, metrics_only=True)["citations"]] == [True, False]


@pytest.mark.unit
def test_report_environment_records_models_versions_and_settings(suite):
    env = suite.environment()

    assert env["settings"]["RAG_RETRIEVE_K"] and env["settings"]["RAG_TOP_K"]
    assert env["models"]["reranker"] and env["models"]["embedding"]
    assert env["packages"]["flashrank"] and env["packages"]["@qvac/sdk"]
    assert len(env["corpus_commit"]) == 40
