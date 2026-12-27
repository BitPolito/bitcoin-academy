"""The retrieval quality gate (scripts/compare_rag_reports.py)."""
import importlib.util
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "compare_rag_reports.py"
QUERIES = [f"q{i}" for i in range(20)]


@pytest.fixture(scope="module")
def gate():
    spec = importlib.util.spec_from_file_location("compare_rag_reports", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def result(query, relevant=(True,) * 10, **overrides):
    row = {
        "query": query, "error": None, "retrieval_used": True,
        "citations": [{"section": "S", "relevant": r} for r in relevant],
    }
    return {**row, **overrides}


def report(relevant=(True,) * 10, **by_query):
    return {
        "environment": {"commit": "abc"},
        "results": [by_query.get(q) or result(q, relevant) for q in QUERIES],
    }


@pytest.fixture
def run(gate, tmp_path, capsys):
    """Write a baseline from one set of reports, then gate another set on it."""
    def save(name, data):
        path = tmp_path / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def _run(baseline_reports, reports):
        baseline = str(tmp_path / "baseline.json")
        before = [save(f"b{i}.json", r) for i, r in enumerate(baseline_reports)]
        after = [save(f"r{i}.json", r) for i, r in enumerate(reports)]
        assert gate.main([*before, "--baseline", baseline, "--write-baseline", "master @ abc"]) == 0
        capsys.readouterr()
        code = gate.main([*after, "--baseline", baseline])
        return code, capsys.readouterr().out

    return _run


def test_relevance_is_one_when_every_passage_is_relevant_and_zero_when_none_is(gate):
    assert gate.relevance(result("q")) == pytest.approx(1.0)
    assert gate.relevance(result("q", [False] * 10)) == 0
    assert gate.relevance(result("q", [])) == 0


def test_relevance_falls_when_the_same_passages_are_ranked_worse(gate):
    good_first = gate.relevance(result("q", [True, True] + [False] * 8))
    good_last = gate.relevance(result("q", [False] * 8 + [True, True]))
    assert good_first > good_last


def test_relevance_falls_when_fewer_passages_come_back(gate):
    assert gate.relevance(result("q", [True] * 5)) < gate.relevance(result("q", [True] * 10))


def test_unchanged_quality_passes(run):
    code, out = run([report()], [report()])
    assert code == 0
    assert "PASS" in out


def test_a_change_within_the_threshold_passes(run):
    # One of 20 queries loses the last of its ten passages: 0.003 on the mean.
    code, _ = run([report()], [report(q3=result("q3", [True] * 9 + [False]))])
    assert code == 0


def test_a_question_that_loses_every_passage_fails(run):
    code, out = run([report()], [report(q3=result("q3", [False] * 10))])
    assert code == 1
    assert "| q3 | 1.000 | 0.000 |" in out


def test_several_runs_are_averaged(run):
    # The same loss in one run of three: 0.017 on the mean, and 0.008 with one run in six.
    lost = report(q3=result("q3", [False] * 10))
    assert run([report()], [report(), report(), lost])[0] == 1
    assert run([report()], [report()] * 5 + [lost])[0] == 0


def test_a_small_drop_spread_over_the_questions_fails(run):
    # Losing only the last of ten relevant passages costs about 0.06 per question.
    code, _ = run([report()], [report([True] * 9 + [False])])
    assert code == 1


def test_an_aggregate_drop_beyond_the_threshold_fails(run):
    code, out = run([report()], [report([False] + [True] * 9)])
    assert code == 1
    assert "FAIL" in out


def test_an_improvement_passes(run):
    code, _ = run([report([False, True])], [report()])
    assert code == 0


def test_a_missing_query_fails_as_incomplete(run):
    partial = report()
    partial["results"] = partial["results"][:-1]
    code, out = run([report()], [partial])
    assert code == 1
    assert "q19" in out


@pytest.mark.parametrize("broken", [
    result("q3", error="connection reset"),
    result("q3", [], retrieval_used=False),
])
def test_a_query_that_did_not_run_fails_as_incomplete(run, broken):
    code, out = run([report()], [report(q3=broken)])
    assert code == 1
    assert "q3" in out


def test_a_query_absent_from_the_baseline_fails_as_incomplete(run):
    extra = report()
    extra["results"].append(result("new query"))
    code, out = run([report()], [extra])
    assert code == 1
    assert "new query" in out


def test_an_incomplete_report_never_becomes_the_baseline(gate, tmp_path):
    path = tmp_path / "r.json"
    path.write_text(json.dumps(report(q3=result("q3", error="boom"))), encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    code = gate.main([str(path), "--baseline", str(baseline), "--write-baseline", "x"])
    assert code == 1
    assert not baseline.exists()


def test_the_summary_shows_before_after_and_the_queries_that_moved_most(run):
    code, out = run([report()], [report(q3=result("q3", [False] * 10))])
    assert "| Baseline | 1.000 |" in out
    assert "| This run | 0.950 |" in out
    assert "q3" in out
    assert "q4" not in out


def test_the_committed_baseline_covers_the_whole_technical_set(gate):
    data = Path(__file__).resolve().parents[1] / "data"
    golden = json.loads((data / "rag_golden_technical.json").read_text(encoding="utf-8"))
    baseline = json.loads(gate.BASELINE.read_text(encoding="utf-8"))
    assert set(baseline["relevance"]) == {q["query"] for q in golden["queries"]}
    assert baseline["environment"]
