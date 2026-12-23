"""Unit tests for app.services.hybrid_search — BM25, RRF fusion, and index loading.

Tests that require rank_bm25 are skipped automatically when the library is absent.
"""
import json
import pickle
from pathlib import Path
from unittest.mock import patch

import pytest

from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk
from app.services.hybrid_search import (
    TOKENIZER_VERSION,
    bm25_search,
    load_bm25_index,
    normalized_hybrid_fuse,
    rrf_fuse,
)
from app.workers import pipeline


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_evidence_chunk(chunk_id: str, score: float = 0.9) -> EvidenceChunk:
    return EvidenceChunk(
        chunk_id=chunk_id,
        text=f"Text for {chunk_id}.",
        score=score,
        anchor=CitationAnchor(
            doc_id="DOC1",
            doc_name="Bitcoin Whitepaper",
            section="Intro",
            page=1,
            slide=None,
            chunk_id=chunk_id,
            chunk_type="paragraph",
        ),
    )


def _write_bm25_index(tmp_path: Path, ids: list, tokenized: list) -> None:
    """Build and persist a BM25 index + corpus to tmp_path."""
    pytest.importorskip("rank_bm25")
    from rank_bm25 import BM25Okapi

    bm25 = BM25Okapi(tokenized)
    corpus = {
        cid: {"text": " ".join(toks), "doc_id": "DOC1", "label": f"p. {i+1}",
              "page": i + 1, "section": "Intro"}
        for i, (cid, toks) in enumerate(zip(ids, tokenized))
    }
    with (tmp_path / "COURSE1_bm25.pkl").open("wb") as f:
        pickle.dump({"bm25": bm25, "ids": ids, "tokenizer": TOKENIZER_VERSION}, f)
    with (tmp_path / "COURSE1_corpus.json").open("w", encoding="utf-8") as f:
        json.dump(corpus, f)


# ---------------------------------------------------------------------------
# load_bm25_index
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_load_bm25_index_returns_none_when_files_missing(tmp_path):
    with patch("app.services.hybrid_search._QVAC_INGEST_DIR", tmp_path):
        result = load_bm25_index("NO_SUCH_COURSE")
    assert result is None


@pytest.mark.unit
def test_load_bm25_index_returns_tuple_when_present(tmp_path):
    pytest.importorskip("rank_bm25")
    ids = ["c1", "c2"]
    tokenized = [["bitcoin", "utxo"], ["proof", "work"]]
    _write_bm25_index(tmp_path, ids, tokenized)

    with patch("app.services.hybrid_search._QVAC_INGEST_DIR", tmp_path):
        result = load_bm25_index("COURSE1")

    assert result is not None
    bm25_obj, returned_ids, corpus = result
    assert returned_ids == ids
    assert isinstance(corpus, dict)
    assert "c1" in corpus


@pytest.mark.unit
def test_load_bm25_index_returns_none_on_corrupt_pickle(tmp_path):
    (tmp_path / "COURSE1_bm25.pkl").write_bytes(b"not a valid pickle")
    (tmp_path / "COURSE1_corpus.json").write_text("{}", encoding="utf-8")
    with patch("app.services.hybrid_search._QVAC_INGEST_DIR", tmp_path):
        result = load_bm25_index("COURSE1")
    assert result is None


# ---------------------------------------------------------------------------
# bm25_search
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_bm25_search_returns_empty_when_index_missing(tmp_path):
    with patch("app.services.hybrid_search._QVAC_INGEST_DIR", tmp_path):
        result = bm25_search("bitcoin", "NO_COURSE", top_k=5)
    assert result == []


@pytest.mark.unit
def test_bm25_search_returns_ranked_tuples(tmp_path):
    pytest.importorskip("rank_bm25")
    ids = ["chunk_bitcoin", "chunk_mining", "chunk_unrelated"]
    tokenized = [["bitcoin", "utxo", "transaction"], ["proof", "work", "mining"], ["astronomy", "stars"]]
    _write_bm25_index(tmp_path, ids, tokenized)

    with patch("app.services.hybrid_search._QVAC_INGEST_DIR", tmp_path):
        results = bm25_search("bitcoin utxo", "COURSE1", top_k=5)

    assert len(results) > 0
    assert all(isinstance(r, tuple) and len(r) == 2 for r in results)
    # Most relevant chunk for "bitcoin utxo" should rank first
    assert results[0][0] == "chunk_bitcoin"


@pytest.mark.unit
def test_bm25_search_excludes_zero_scores(tmp_path):
    pytest.importorskip("rank_bm25")
    ids = ["relevant", "irrelevant", "extra"]
    tokenized = [["bitcoin", "utxo"], ["astronomy", "stars"], ["proof", "work"]]
    _write_bm25_index(tmp_path, ids, tokenized)

    with patch("app.services.hybrid_search._QVAC_INGEST_DIR", tmp_path):
        results = bm25_search("bitcoin", "COURSE1", top_k=10)

    chunk_ids = [r[0] for r in results]
    assert "irrelevant" not in chunk_ids
    assert "relevant" in chunk_ids


@pytest.mark.unit
@pytest.mark.parametrize("texts", [
    ["mining secures blocks"],
    ["mining secures blocks", "wallets hold keys"],
    ["mining secures blocks", "mining needs energy", "wallets hold keys"],
])
def test_bm25_search_finds_words_in_a_very_small_course(tmp_path, texts):
    """BM25Okapi weighs a word at zero or below when half of the chunks or more contain it."""
    pytest.importorskip("rank_bm25")
    _write_bm25_index(tmp_path, [f"c{i}" for i in range(len(texts))], [t.split() for t in texts])

    with patch("app.services.hybrid_search._QVAC_INGEST_DIR", tmp_path):
        found = {cid for cid, _ in bm25_search("mining", "COURSE1", top_k=5)}
        unrelated = bm25_search("lightning", "COURSE1", top_k=5)

    assert found == {f"c{i}" for i, text in enumerate(texts) if "mining" in text}
    assert unrelated == []


@pytest.mark.unit
def test_bm25_search_respects_top_k(tmp_path):
    pytest.importorskip("rank_bm25")
    ids = [f"c{i}" for i in range(10)]
    tokenized = [["bitcoin", f"token{i}"] for i in range(10)]
    _write_bm25_index(tmp_path, ids, tokenized)

    with patch("app.services.hybrid_search._QVAC_INGEST_DIR", tmp_path):
        results = bm25_search("bitcoin", "COURSE1", top_k=3)

    assert len(results) <= 3


# ---------------------------------------------------------------------------
# Punctuation: chunks indexed by the pipeline, then searched
# ---------------------------------------------------------------------------

_FILLER = ["Blocks hold a header.", "Miners look for a nonce.", "Peers relay messages."]


@pytest.fixture
def index(tmp_path, monkeypatch):
    """Index the texts the way an ingest does; chunk ids are their positions."""
    monkeypatch.setattr("app.services.hybrid_search._QVAC_INGEST_DIR", tmp_path)
    monkeypatch.setattr(pipeline, "QVAC_INGEST_DIR", tmp_path)

    def build(*texts: str) -> None:
        pipeline._build_bm25_index([
            {"id": str(i), "text": text, "doc_id": "DOC1", "citation_label": "p. 1",
             "citation_page": 1, "citation_section": ""}
            for i, text in enumerate([*texts, *_FILLER])
        ], "COURSE1", "DOC1")

    return build


def _found(query: str) -> list[str]:
    return [chunk_id for chunk_id, _ in bm25_search(query, "COURSE1", top_k=5)]


@pytest.mark.unit
@pytest.mark.parametrize("text, query", [
    ("Coins live in the UTXO set", "What is a UTXO?"),
    ("Every output (UTXO), once spent, disappears", "utxo"),
    ("It is an unspent amount", "UTXO?"),  # through the synonym table
    ("Data goes after OP_RETURN.", "What does OP_RETURN do?"),
    ("Wallets derive keys as in BIP-32, a standard", "Explain BIP-32!"),
    ("A P2PKH: the classic address", "P2PKH?"),
    ("Version 4.5, released later", "What changed in 4.5?"),
    ("The cap is 21,000,000.", "Why 21,000,000?"),
    ("Paying 12 sat/vB.", "How much is a sat/vB?"),
    ("La difficolt\u00e0, spiegata", "Cos'\u00e8 la difficolt\u00e0?"),
    ("La velocita\u0300 di propagazione", "Quale velocit\u00e0?"),  # PDFs may split letter and accent
    ("Il valore dell\u2019UTXO", "utxo"),
    ("Keys\u2014unlike addresses\u2014stay secret", "keys?"),
])
def test_search_ignores_punctuation_around_a_term(index, text, query):
    index(text)
    assert _found(query)[:1] == ["0"]


@pytest.mark.unit
@pytest.mark.parametrize("query", ["4.6", "45", "21"])
def test_a_number_is_searched_as_a_whole(index, query):
    index("Version 4.5 and 21,000,000 coins")
    assert _found(query) == []


@pytest.mark.unit
def test_an_index_built_with_other_token_rules_is_not_searched_as_is(index, tmp_path):
    """Courses indexed before a tokenizer change must match new queries without a reindex."""
    from rank_bm25 import BM25Okapi

    index("Refunds (timelock), then payments")
    corpus = json.loads((tmp_path / "COURSE1_corpus.json").read_text(encoding="utf-8"))
    old = {"ids": list(corpus), "bm25": BM25Okapi([c["text"].lower().split() for c in corpus.values()])}
    (tmp_path / "COURSE1_bm25.pkl").write_bytes(pickle.dumps(old))

    assert _found("timelock") == ["0"]

    index("The document was replaced by one about halving.")
    assert _found("halving?") == ["0"]


# ---------------------------------------------------------------------------
# rrf_fuse
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_rrf_fuse_empty_inputs_return_empty():
    result = rrf_fuse([], [], {}, top_k=5)
    assert result == []


@pytest.mark.unit
def test_rrf_fuse_dense_only_returns_all():
    dense = [_make_evidence_chunk("c1"), _make_evidence_chunk("c2")]
    result = rrf_fuse(dense, [], {}, top_k=10)
    ids = [c.chunk_id for c in result]
    assert "c1" in ids
    assert "c2" in ids


@pytest.mark.unit
def test_rrf_fuse_shared_id_ranks_first():
    dense = [_make_evidence_chunk("shared", 0.9), _make_evidence_chunk("dense_only", 0.5)]
    bm25_hits = [("shared", 2.5), ("bm25_only", 1.0)]
    corpus = {
        "bm25_only": {"text": "BM25 text", "doc_id": "D", "label": "p.1",
                      "page": 1, "section": ""}
    }
    result = rrf_fuse(dense, bm25_hits, corpus, top_k=10)
    assert result[0].chunk_id == "shared"


@pytest.mark.unit
def test_rrf_fuse_respects_top_k():
    dense = [_make_evidence_chunk(f"d{i}") for i in range(10)]
    bm25_hits = [(f"b{i}", float(10 - i)) for i in range(10)]
    corpus = {
        f"b{i}": {"text": f"BM25 text {i}", "doc_id": "D", "label": "p.1",
                  "page": 1, "section": ""}
        for i in range(10)
    }
    result = rrf_fuse(dense, bm25_hits, corpus, top_k=5)
    assert len(result) == 5


@pytest.mark.unit
def test_rrf_fuse_bm25_only_chunks_reconstructed_from_corpus():
    # Only BM25 hit, not in dense_chunks
    bm25_hits = [("bm25_only", 3.0)]
    corpus = {
        "bm25_only": {
            "text": "BM25-only content",
            "doc_id": "DOC1",
            "label": "p. 5",
            "page": 5,
            "section": "Mining",
        }
    }
    result = rrf_fuse([], bm25_hits, corpus, top_k=5)
    assert len(result) == 1
    assert result[0].chunk_id == "bm25_only"
    assert result[0].text == "BM25-only content"
    assert result[0].anchor.page == 5


@pytest.mark.unit
def test_rrf_fuse_scores_updated_to_rrf_value():
    dense = [_make_evidence_chunk("c1", score=0.99)]
    result = rrf_fuse(dense, [], {}, top_k=5)
    # RRF score is much smaller than cosine similarity
    assert result[0].score < 0.1


@pytest.mark.unit
def test_rrf_fuse_bm25_rank_order_preserved():
    bm25_hits = [("b1", 5.0), ("b2", 3.0)]
    corpus = {
        "b1": {"text": "B1", "doc_id": "D", "label": "p.1", "page": 1, "section": ""},
        "b2": {"text": "B2", "doc_id": "D", "label": "p.2", "page": 2, "section": ""},
    }
    result = rrf_fuse([], bm25_hits, corpus, top_k=10)
    ids = [c.chunk_id for c in result]
    assert ids.index("b1") < ids.index("b2")


# ---------------------------------------------------------------------------
# normalized_hybrid_fuse — the fusion used to answer questions
# ---------------------------------------------------------------------------

def _corpus(*ids: str) -> dict:
    return {cid: {"text": f"Text of {cid}", "doc_id": "D", "label": "notes.pdf", "page": "3",
                  "section": "Fees"} for cid in ids}


@pytest.mark.unit
def test_fusion_ranks_a_chunk_found_by_both_searches_first():
    dense = [_make_evidence_chunk("dense", 0.8), _make_evidence_chunk("both", 0.7)]
    hits = [("both", 12.0), ("keyword", 6.0)]
    result = normalized_hybrid_fuse(dense, hits, _corpus("both", "keyword"), top_k=5)
    assert [(c.chunk_id, c.score) for c in result] == [
        ("both", pytest.approx(0.82)), ("dense", pytest.approx(0.48)), ("keyword", pytest.approx(0.2))]


@pytest.mark.unit
def test_fusion_gives_keyword_only_chunks_a_complete_citation():
    [chunk] = normalized_hybrid_fuse([], [("k", 3.0)], _corpus("k"), top_k=5)
    assert chunk.text == "Text of k"
    assert (chunk.anchor.doc_id, chunk.anchor.doc_name, chunk.anchor.section, chunk.anchor.page) == (
        "D", "notes.pdf", "Fees", 3)


@pytest.mark.unit
def test_fusion_drops_keyword_hits_that_have_no_text():
    result = normalized_hybrid_fuse([], [("gone", 3.0), ("k", 1.0)], _corpus("k"), top_k=5)
    assert [c.chunk_id for c in result] == ["k"]


@pytest.mark.unit
def test_fusion_of_an_empty_course_is_empty():
    assert normalized_hybrid_fuse([], [], {}, top_k=5) == []


@pytest.mark.unit
def test_tied_chunks_keep_the_same_order_in_every_process():
    """String hashes differ between processes: the same question must not get
    different sources from one API worker to the next."""
    ids = [f"chunk-{n}" for n in range(20)]
    result = normalized_hybrid_fuse([], [(cid, 1.0) for cid in ids], _corpus(*ids), top_k=20)
    assert [c.chunk_id for c in result] == ids
