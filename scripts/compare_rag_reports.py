"""Retrieval quality gate: compare RAG evaluation reports with the baseline.

A cited passage is relevant when its text contains one of the query's expected
keywords (tests/data/rag_golden_technical.json). Each query scores the
rank-discounted share of relevant passages in the top 10 (0 to 1). The gate
compares the mean over all queries and runs with the baseline mean, so no single
query decides. Every run indexes the corpus again, which is where the noise is.

Usage (from the repository root, standard library only):
    python scripts/compare_rag_reports.py run1.json run2.json run3.json
    python scripts/compare_rag_reports.py run1.json run2.json run3.json \\
        --write-baseline "master @ <commit>, <run link>"

Prints a Markdown summary. Exits 1 on a drop beyond MAX_DROP, or when a query is
missing or did not run: an incomplete measurement is not a pass.
"""
import argparse
import json
import sys
from math import log2, sqrt
from pathlib import Path
from statistics import mean, stdev

BASELINE = Path(__file__).resolve().parents[1] / "services/ai/tests/data/rag_baseline_technical.json"

# Above three standard errors of a three-run mean (0.021, from five unchanged
# runs) and above the weight of one question (1/41). See docs/rag-quality-gate.md.
MAX_DROP = 0.025
TOP_K = 10
SHOWN_QUERIES = 10

_WEIGHTS = [1 / log2(rank + 2) for rank in range(TOP_K)]


def relevance(result: dict) -> float:
    """Rank-discounted share of relevant passages among the top TOP_K (0 to 1)."""
    gained = sum(w for w, c in zip(_WEIGHTS, result["citations"]) if c["relevant"])
    return gained / sum(_WEIGHTS)


def load_runs(paths: list[Path]) -> tuple[list[dict], list[dict[str, float]], list[str]]:
    """Return the reports, each run's relevance by query, and the queries that did not run."""
    reports = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    runs, problems = [], []
    for path, report in zip(paths, reports):
        scores = {}
        for result in report["results"]:
            if result["error"] or not result["retrieval_used"]:
                reason = result["error"] or "retrieval returned nothing"
                problems.append(f"{path}: {result['query']}: {reason}")
            else:
                scores[result["query"]] = relevance(result)
        runs.append(scores)
    return reports, runs, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("reports", type=Path, nargs="+", help="JSON written by tests/test_rag.py")
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument(
        "--write-baseline", metavar="MEASURED_ON",
        help="Replace the baseline with these reports instead of comparing them",
    )
    args = parser.parse_args(argv)

    reports, runs, problems = load_runs(args.reports)
    baseline = None
    if not args.write_baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    expected = set(baseline["relevance"]) if baseline else set().union(*runs)
    ran = [{r["query"] for r in report["results"]} for report in reports]
    for path, queries in zip(args.reports, ran):
        problems += [f"{path}: {q}: missing from the report" for q in sorted(expected - queries)]
        problems += [f"{path}: {q}: missing from the baseline" for q in sorted(queries - expected)]

    print("### RAG retrieval quality\n")
    if problems:
        print("**FAIL**: the measurement is incomplete.\n")
        print("\n".join(f"- {p}" for p in problems))
        return 1

    run_means = [mean(run.values()) for run in runs]
    after = {q: mean(run[q] for run in runs) for q in expected}

    if baseline is None:
        data = {
            "measured_on": args.write_baseline,
            "environment": reports[0]["environment"],
            "run_means": [round(m, 4) for m in run_means],
            "relevance": {r["query"]: round(after[r["query"]], 4) for r in reports[0]["results"]},
        }
        args.baseline.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Baseline written: {mean(run_means):.3f} over {len(runs)} runs.")
        if len(runs) > 1:
            print(f"Standard deviation between runs: {stdev(run_means):.3f}; "
                  f"three standard errors of a three-run mean: {3 * stdev(run_means) / sqrt(3):.3f}.")
        return 0

    before = baseline["relevance"]
    before_mean, after_mean = mean(before.values()), mean(after.values())
    drop = before_mean - after_mean
    failed = drop > MAX_DROP
    print(f"**{'FAIL' if failed else 'PASS'}**: relevance changed by {-drop:+.3f}; "
          f"the largest drop allowed is {MAX_DROP}.\n")
    print("| | Relevance | Each run |")
    print("|---|---|---|")
    for name, value, each in (
        ("Baseline", before_mean, baseline["run_means"]), ("This run", after_mean, run_means),
    ):
        print(f"| {name} | {value:.3f} | {', '.join(f'{m:.3f}' for m in each)} |")
    print(f"\nBaseline measured on {baseline['measured_on']}.")

    moved = [q for q in sorted(before, key=lambda q: -abs(after[q] - before[q])) if after[q] != before[q]]
    if moved:
        print("\nQueries that moved most (a single query never decides the result):\n")
        print("| Query | Baseline | This run |")
        print("|---|---|---|")
        for q in moved[:SHOWN_QUERIES]:
            print(f"| {q} | {before[q]:.3f} | {after[q]:.3f} |")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
