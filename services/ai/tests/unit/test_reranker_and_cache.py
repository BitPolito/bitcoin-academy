"""Reranker and answer cache — the two components that degrade silently.

Both are optional infrastructure: the reranker needs a model that may not be
installed, the cache needs Redis that may not be running. Neither may take a
study request down when absent — but equally, neither may silently corrupt
results when present. That is what is pinned here.

Model and Redis backends are patched throughout: these tests must run in CI
without downloading a cross-encoder or starting a Redis server.
"""
import sys
from unittest.mock import MagicMock, patch

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.schemas.evidence_pack import CitationAnchor, EvidenceChunk
from app.services import cache_service, reranker
from tests.unit.test_token_blacklist import FakeRedis


def _chunk(chunk_id: str, text: str, score: float = 0.5) -> EvidenceChunk:
    return EvidenceChunk(
        chunk_id=chunk_id,
        text=text,
        score=score,
        anchor=CitationAnchor(
            doc_id="doc-1", doc_name="d.pdf", section=None, page=1,
            slide=None, chunk_id=chunk_id, chunk_type="paragraph",
        ),
    )


@pytest.fixture(autouse=True)
def _reset_reranker_singletons():
    """The reranker memoises model loading in module globals; reset between tests
    so one test's patched backend does not leak into the next."""
    reranker._flashrank_ranker = None
    reranker._flashrank_attempted = False
    reranker._cross_encoder = None
    reranker._cross_encoder_attempted = False
    reranker._mmr_emb = None
    reranker._mmr_emb_attempted = False
    yield


# ---------------------------------------------------------------------------
# Reranker
# ---------------------------------------------------------------------------

def test_reranking_an_empty_list_returns_empty():
    assert reranker.rerank("query", []) == []


def test_chunks_are_returned_unchanged_when_no_backend_is_available():
    """Neither flashrank nor sentence-transformers installed is a supported
    configuration — retrieval must still work, in vector-score order."""
    chunks = [_chunk("c1", "first", 0.9), _chunk("c2", "second", 0.5)]

    with patch.object(reranker, "_get_flashrank", return_value=None), \
         patch.object(reranker, "_get_cross_encoder", return_value=None):
        result = reranker.rerank("query", chunks)

    assert [c.chunk_id for c in result] == ["c1", "c2"]
    assert all(c.rerank_score == 0.0 for c in result), (
        "With no backend, rerank_score must stay 0.0 so evidence_pack_service "
        "knows to sort by vector score instead."
    )


def test_flashrank_scores_are_applied_and_reorder_chunks():
    """The whole point of reranking: a chunk with a low vector score can be
    promoted when the cross-encoder judges it more relevant."""
    chunks = [_chunk("c1", "less relevant", 0.9), _chunk("c2", "more relevant", 0.4)]

    fake_ranker = MagicMock()
    fake_ranker.rerank.return_value = [{"id": 1, "score": 0.95}, {"id": 0, "score": 0.10}]

    with patch.object(reranker, "_get_flashrank", return_value=fake_ranker):
        result = reranker.rerank("query", chunks)

    assert [c.chunk_id for c in result] == ["c2", "c1"], (
        "Reranking did not reorder by cross-encoder score."
    )
    assert result[0].rerank_score == pytest.approx(0.95)


def test_the_ranking_models_read_one_passage_at_a_time():
    """They keep the memory of their largest batch: with 20 long passages in one
    batch, a single API process went over the memory limit of its container."""
    chunks = [_chunk(f"c{i}", f"text {i}") for i in range(20)]
    ranker, embedder = MagicMock(), MagicMock()
    ranker.rerank.side_effect = lambda request: [
        {**p, "score": p["id"] / 100} for p in request.passages
    ]
    embedder.embed.return_value = [[1.0, 0.0]] * 20

    with patch.object(reranker, "_get_flashrank", return_value=ranker), \
         patch.object(reranker, "_get_mmr_emb", return_value=embedder):
        ranked = reranker.rerank("query", chunks)
        reranker.mmr_select(ranked, top_k=5)

    assert [len(call.args[0].passages) for call in ranker.rerank.call_args_list] == [1] * 20
    assert [c.chunk_id for c in ranked] == [f"c{i}" for i in reversed(range(20))]
    assert embedder.embed.call_args.kwargs["batch_size"] == 1


def test_original_vector_score_is_preserved_through_reranking():
    """`score` and `rerank_score` are separate signals; the debug view compares them."""
    chunks = [_chunk("c1", "text", 0.42)]

    fake_ranker = MagicMock()
    fake_ranker.rerank.return_value = [{"id": 0, "score": 0.88}]

    with patch.object(reranker, "_get_flashrank", return_value=fake_ranker):
        result = reranker.rerank("query", chunks)

    assert result[0].score == pytest.approx(0.42)
    assert result[0].rerank_score == pytest.approx(0.88)


def test_flashrank_failure_falls_back_to_the_cross_encoder():
    chunks = [_chunk("c1", "a", 0.5), _chunk("c2", "b", 0.6)]

    failing_ranker = MagicMock()
    failing_ranker.rerank.side_effect = RuntimeError("inference exploded")

    fake_cross_encoder = MagicMock()
    fake_cross_encoder.predict.return_value = MagicMock(tolist=lambda: [0.2, 0.9])

    with patch.object(reranker, "_get_flashrank", return_value=failing_ranker), \
         patch.object(reranker, "_get_cross_encoder", return_value=fake_cross_encoder):
        result = reranker.rerank("query", chunks)

    assert [c.chunk_id for c in result] == ["c2", "c1"]


def test_both_backends_failing_preserves_the_input_order():
    """A double failure must degrade, not raise — a study request should not
    fail because an optional optimisation is broken."""
    chunks = [_chunk("c1", "a", 0.9), _chunk("c2", "b", 0.8)]

    failing_ranker = MagicMock()
    failing_ranker.rerank.side_effect = RuntimeError("boom")
    failing_cross = MagicMock()
    failing_cross.predict.side_effect = RuntimeError("also boom")

    with patch.object(reranker, "_get_flashrank", return_value=failing_ranker), \
         patch.object(reranker, "_get_cross_encoder", return_value=failing_cross):
        result = reranker.rerank("query", chunks)

    assert [c.chunk_id for c in result] == ["c1", "c2"]


def test_missing_flashrank_package_uses_the_cross_encoder(monkeypatch):
    cross_encoder = MagicMock()
    cross_encoder.predict.return_value = MagicMock(tolist=lambda: [0.2, 0.9])
    monkeypatch.setitem(sys.modules, "flashrank", None)
    monkeypatch.setitem(sys.modules, "sentence_transformers",
                        MagicMock(CrossEncoder=MagicMock(return_value=cross_encoder)))

    result = reranker.rerank("query", [_chunk("c1", "a"), _chunk("c2", "b")])

    assert [c.chunk_id for c in result] == ["c2", "c1"]


def test_missing_rerank_and_embedding_packages_keep_the_retrieval_order(monkeypatch):
    for package in ("flashrank", "sentence_transformers", "fastembed"):
        monkeypatch.setitem(sys.modules, package, None)
    chunks = [_chunk("c1", "a", 0.9), _chunk("c2", "b", 0.8), _chunk("c3", "c", 0.7)]

    result = reranker.mmr_select(reranker.rerank("query", chunks), top_k=2)

    assert [c.chunk_id for c in result] == ["c1", "c2"]


def test_equal_rerank_scores_keep_the_retrieval_order():
    ranker = MagicMock()
    ranker.rerank.return_value = [{"id": i, "score": 0.5} for i in (2, 0, 1)]
    with patch.object(reranker, "_get_flashrank", return_value=ranker):
        result = reranker.rerank("query", [_chunk(c, c) for c in ("c1", "c2", "c3")])
    assert [c.chunk_id for c in result] == ["c1", "c2", "c3"]


def test_backend_loading_is_attempted_only_once():
    """Model loading is expensive; a retry on every query would be crippling."""
    with patch("app.services.reranker.logger"):
        reranker._get_flashrank()
        reranker._get_flashrank()
    assert reranker._flashrank_attempted is True


# ---------------------------------------------------------------------------
# MMR diversification
# ---------------------------------------------------------------------------

def test_mmr_returns_everything_when_fewer_chunks_than_requested():
    chunks = [_chunk("c1", "a"), _chunk("c2", "b")]
    with patch.object(reranker, "_get_mmr_emb", return_value=None):
        result = reranker.mmr_select(chunks, top_k=5)
    assert len(result) == 2


def test_mmr_falls_back_to_top_k_without_an_embedding_model():
    chunks = [_chunk(f"c{i}", f"text {i}") for i in range(6)]
    with patch.object(reranker, "_get_mmr_emb", return_value=None):
        result = reranker.mmr_select(chunks, top_k=3)
    assert [c.chunk_id for c in result] == ["c0", "c1", "c2"]


def test_mmr_on_an_empty_list_returns_empty():
    with patch.object(reranker, "_get_mmr_emb", return_value=None):
        assert reranker.mmr_select([], top_k=3) == []


def _chunk_with_rerank(chunk_id: str, rerank_score: float) -> EvidenceChunk:
    c = _chunk(chunk_id, f"text for {chunk_id}", score=rerank_score)
    return c.model_copy(update={"rerank_score": rerank_score})


class _FakeEmbeddingModel:
    """Returns a fixed vector per input text, keyed by substring match, so a
    test can control which chunks look similar vs. diverse without a real
    embedding model."""

    def __init__(self, vectors_by_chunk_id: dict[str, list[float]]):
        self._vectors = vectors_by_chunk_id

    def embed(self, texts, batch_size):
        for text in texts:
            matched = next(cid for cid in self._vectors if cid in text)
            yield __import__("numpy").asarray(self._vectors[matched], dtype=float)


def test_mmr_prefers_a_diverse_lower_relevance_chunk_over_a_redundant_one():
    """The whole point of MMR: given a redundant near-duplicate of the top
    chunk and a diverse-but-lower-scored alternative, diversity should win the
    second slot rather than the raw relevance ranking alone."""
    a = _chunk_with_rerank("A", 0.9)  # most relevant
    b = _chunk_with_rerank("B", 0.8)  # second most relevant, near-duplicate of A
    c = _chunk_with_rerank("C", 0.5)  # least relevant, but semantically distinct

    fake_model = _FakeEmbeddingModel({"A": [1.0, 0.0], "B": [0.99, 0.01], "C": [0.0, 1.0]})

    with patch.object(reranker, "_get_mmr_emb", return_value=fake_model):
        result = reranker.mmr_select([a, b, c], top_k=2, lambda_=0.5)

    ids = [chunk.chunk_id for chunk in result]
    assert ids[0] == "A", "the single most relevant chunk must still be selected first"
    assert ids[1] == "C", (
        f"expected the diverse chunk C to beat the redundant chunk B for the "
        f"second slot; got {ids}. If B wins, MMR is not penalising redundancy."
    )


def test_mmr_with_lambda_one_ignores_diversity_and_matches_pure_relevance_order():
    """lambda_=1.0 is documented as 'pure relevance' — verifies the diversity
    term is actually gated by lambda rather than always contributing."""
    a = _chunk_with_rerank("A", 0.9)
    b = _chunk_with_rerank("B", 0.8)
    c = _chunk_with_rerank("C", 0.5)

    fake_model = _FakeEmbeddingModel({"A": [1.0, 0.0], "B": [0.99, 0.01], "C": [0.0, 1.0]})

    with patch.object(reranker, "_get_mmr_emb", return_value=fake_model):
        result = reranker.mmr_select([a, b, c], top_k=2, lambda_=1.0)

    assert [chunk.chunk_id for chunk in result] == ["A", "B"]


def test_mmr_falls_back_to_top_k_when_embedding_inference_fails():
    """A loaded-but-broken embedding model must degrade like a missing one,
    not propagate an exception into the study dispatch path."""
    chunks = [_chunk(f"c{i}", f"text {i}") for i in range(4)]
    broken_model = MagicMock()
    broken_model.embed.side_effect = RuntimeError("inference crashed")

    with patch.object(reranker, "_get_mmr_emb", return_value=broken_model):
        result = reranker.mmr_select(chunks, top_k=2)

    assert [c.chunk_id for c in result] == ["c0", "c1"]


# ---------------------------------------------------------------------------
# Answer cache
# ---------------------------------------------------------------------------

@pytest.fixture
def cache(monkeypatch):
    client = FakeRedis()
    monkeypatch.setattr(cache_service, "_ENABLED", True)
    monkeypatch.setattr(cache_service, "_redis_client", lambda *_: client)
    return cache_service


def test_the_same_question_gets_the_stored_answer(cache):
    cache.set_cached("Cos'è una chiave?", "course-1", {"answer": "è un numero"})
    assert cache.get_cached("Cos'è una chiave?", "course-1") == {"answer": "è un numero"}


@pytest.mark.parametrize(
    ("asked", "other"),
    [
        ("Why can a transaction be reversed?", "Why can't a transaction be reversed?"),
        ("Riassumi il capitolo 3", "Riassumi il capitolo 5"),
        ("What is a key? [action:explain]", "What is a key? [action:quiz]"),
    ],
)
def test_a_similar_question_does_not_get_the_answer_of_another(cache, asked, other):
    cache.set_cached(asked, "course-1", {"answer": "stored"})
    assert cache.get_cached(other, "course-1") is None


def test_courses_do_not_share_answers_and_are_invalidated_alone(cache):
    cache.set_cached("q", "course-a", {"answer": "a"})
    cache.set_cached("q", "course-b", {"answer": "b"})
    assert cache.get_cached("q", "course-a") == {"answer": "a"}

    cache.set_cached("another q", "course-a", {"answer": "a"})
    assert cache.invalidate_course("course-a") == 2
    assert cache.get_cached("q", "course-a") is None
    assert cache.get_cached("q", "course-b") == {"answer": "b"}


def test_an_answer_key_changes_with_the_material_and_the_kind_of_answer(cache):
    before = cache.answer_key("q", "course-a", "chat")
    other = cache.answer_key("q", "course-b", "chat")
    assert cache.answer_key("q", "course-a", "chat") == before != cache.answer_key("q", "course-a", "quiz")

    cache.invalidate_course("course-a")
    assert cache.answer_key("q", "course-a", "chat") != before
    assert cache.answer_key("q", "course-b", "chat") == other


def test_an_unknown_version_never_matches_a_stored_answer(cache, monkeypatch):
    monkeypatch.setattr(cache._redis_client(), "get", MagicMock(side_effect=RedisConnectionError("refused")), raising=False)
    assert cache.answer_key("q", "course-a", "chat") != cache.answer_key("q", "course-a", "chat")


def test_a_disabled_cache_stores_and_returns_nothing(cache, monkeypatch):
    cache.set_cached("q", "course-1", {"answer": "x"})
    monkeypatch.setattr(cache_service, "_ENABLED", False)
    assert cache.get_cached("q", "course-1") is None
    cache.set_cached("other", "course-1", {"answer": "x"})
    monkeypatch.setattr(cache_service, "_ENABLED", True)
    assert cache.get_cached("other", "course-1") is None


@pytest.mark.parametrize("client", [None, MagicMock(get=MagicMock(side_effect=RuntimeError),
                                                    set=MagicMock(side_effect=RuntimeError))])
def test_a_redis_outage_is_a_cache_miss_not_an_error(monkeypatch, client):
    """Redis down means cache miss, never an error surfaced to the student."""
    monkeypatch.setattr(cache_service, "_ENABLED", True)
    monkeypatch.setattr(cache_service, "_redis_client", lambda *_: client)
    cache_service.set_cached("q", "course-1", {"answer": "x"})
    assert cache_service.get_cached("q", "course-1") is None


def test_cached_answers_expire(cache):
    cache.set_cached("q", "course-1", {"answer": "x"})
    assert list(cache._redis_client().ttls.values()) == [cache._TTL]


def test_a_failed_invalidation_never_reaches_the_caller(cache, monkeypatch):
    """Course deletion calls invalidate_course after its commit: an error there
    would report a deletion that did happen as failed."""
    monkeypatch.setattr(cache._redis_client(), "keys", MagicMock(side_effect=RedisConnectionError("refused")))
    assert cache.invalidate_course("course-1") == 0


# ---------------------------------------------------------------------------
# Prompt construction (app/rag/chains.py)
# ---------------------------------------------------------------------------

def test_prompt_includes_delimited_context_and_question():
    from app.rag.chains import build_prompt

    prompt = build_prompt(context="Bitcoin uses PoW.", question="What is PoW?")

    assert "=== CONTEXT ===" in prompt
    assert "=== END CONTEXT ===" in prompt
    assert "=== QUESTION ===" in prompt
    assert "Bitcoin uses PoW." in prompt
    assert "What is PoW?" in prompt


def test_prompt_omits_the_context_section_when_empty():
    from app.rag.chains import build_prompt

    prompt = build_prompt(context="", question="What is PoW?")

    assert "=== CONTEXT ===" not in prompt
    assert "What is PoW?" in prompt


def test_prompt_includes_instructions_when_supplied():
    from app.rag.chains import build_prompt

    prompt = build_prompt(context="c", question="q", instructions="Answer in two sentences.")

    assert "=== INSTRUCTIONS ===" in prompt
    assert "Answer in two sentences." in prompt


def test_prompt_omits_instructions_when_not_supplied():
    from app.rag.chains import build_prompt

    assert "=== INSTRUCTIONS ===" not in build_prompt(context="c", question="q")


# ---------------------------------------------------------------------------
# Prompt templates (app/rag/prompts.py)
# ---------------------------------------------------------------------------

def test_every_prompt_template_accepts_query_and_context():
    """A template missing a placeholder raises KeyError at generation time —
    the worst moment to discover it."""
    from app.rag import prompts

    templates = [
        name for name in dir(prompts)
        if name.endswith("_PROMPT") and isinstance(getattr(prompts, name), str)
    ]
    assert templates, "No prompt templates found in app.rag.prompts"

    for name in templates:
        template = getattr(prompts, name)
        rendered = template.format(query="test query", context="test context")
        assert "test query" in rendered or "test context" in rendered, (
            f"{name} rendered without using either placeholder"
        )
