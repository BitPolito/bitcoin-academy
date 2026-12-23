# RAG quality gate

A pull request that makes retrieval clearly worse fails CI. This page says what is measured, how the
threshold was chosen, when the gate runs and how to change the baseline.

## What is measured

The suite (`services/ai/tests/test_rag.py`) asks 41 technical questions about *Mastering Bitcoin*.
Each question has expected keywords in `services/ai/tests/data/rag_golden_technical.json`. A retrieved
passage is relevant when its full text contains at least one of them.

Each question scores the share of relevant passages in the top 10, with more weight on the first
positions (weight `1 / log2(position + 1)`, as in nDCG). The score goes from 0 to 1. The gate looks at
the mean over all questions and three independent runs, and `scripts/compare_rag_reports.py` compares it
with `services/ai/tests/data/rag_baseline_technical.json`.

A question that is missing, or that did not run, fails the gate with its own message, because an
incomplete measurement proves nothing.

## The measurements

Five runs on `integration/mvp` at 6fda875, the code of #401
([run 51381165262](https://github.com/BitPolito/bitcoin-academy/actions/runs/51381165262)). Each one
indexed the corpus from scratch, then asked the questions with the normal pipeline and with degraded
versions of it.

| Pipeline | Relevance, five runs | Mean | Mean top score |
|---|---|---|---|
| Unchanged | 0.711, 0.721, 0.717, 0.689, 0.710 | 0.710 | 0.835 |
| Reranking off | 0.679, 0.665, 0.680, 0.629, 0.669 | 0.665 | 0.839 |
| Candidate pool of 5 (normally 20) | 0.470, 0.473, 0.467, 0.455, 0.469 | 0.467 | 0.763 |
| Candidate pool of 10 | 0.703, 0.703, 0.689, 0.664, 0.687 | 0.689 | 0.817 |
| Keyword search off | 0.711, 0.715, 0.717, 0.689, 0.709 | 0.708 | 0.788 |

The other numbers in the report cannot be used for the gate:

- The top score is computed before reranking, so it does not fall when reranking is off. The PASS /
  WARN / FAIL verdict depends on it and has the same defect.
- The cited sections change too much between unchanged runs. On `master` at b718ea9 two of them share 39
  to 47% of their sections, and 33 to 38% with reranking off.

## Where the noise comes from

Asking the same questions twice on one index gives identical passages. The noise comes from building the
index. The QVAC library splits the vectors into 16 groups starting from a random point, with no option
to set a seed, and a search looks only at the 3 groups nearest to the question. Every ingestion makes
different groups, so different passages are left out.

Searching all 16 groups (`n: 16` in the `ragSearch` call of `workers/qvac-service/src/query.js`) makes the
search exact. In three independent ingestions it gave a relevance of 0.714 every time
([run 51386609849](https://github.com/BitPolito/bitcoin-academy/actions/runs/51386609849)). That is a
change to the application and is not made here. Once it is in, one run is enough and the threshold can
be much lower.

## The threshold

The standard deviation between the five runs is 0.012. The mean of three runs has a standard error of
0.007, and three times that is 0.021. One question weighs 1/41, or 0.024. The threshold is above both:
the gate fails on a drop of more than 0.025, so noise rarely trips it and one question never can.

No question has a threshold of its own. A single one moves by up to 0.44 between two unchanged runs, so
any useful limit would fail at random. The summary lists the questions that moved most, as a hint on
where to look.

How large a regression must be, estimated from the same deviation and counting the error of the
baseline too:

| Real drop in relevance | Chance that the gate fails |
|---|---|
| 0 | below 1% |
| 0.025 | about 50% |
| 0.040 (like two questions of 41 losing every relevant passage) | about 95% |

Five runs give only a rough estimate of the deviation, so these chances are approximate. In the
measurements all ten groups of three runs with reranking off fail, and so do all ten with a pool of 5.
None of the ten unchanged groups fails. A pool of 10 fails in one group of ten, and switching keyword
search off is never seen: on these questions it barely changes the passages.

## When it runs

`ci.yml` starts the benchmark on pull requests that change a file listed in `.github/rag-paths.txt`:
retrieval, chunking, parsing, the QVAC embedding code, the dependency files and the benchmark itself.
`Quality gate` waits for the result, so a regression blocks the merge with no change to the branch
protection. On any other pull request the benchmark is skipped, and `Quality gate` accepts that only
when no listed file changed. A path filter on a separate workflow could not do this: a workflow that
does not start never reports, and a required check would wait forever.

The three runs are parallel jobs of 14 to 45 minutes each, most of it indexing. The limit is 120 minutes.

These changes do not start it:

- Prompts. The benchmark runs without the LLM, so a prompt cannot change its result. Checking prompts
  needs a benchmark of the answers, which does not exist yet.
- `chat_service.py`, which changes often for reasons unrelated to retrieval. If you change how it calls
  retrieval, start the benchmark by hand.

To start it by hand on a branch:

```bash
gh workflow run rag-eval.yml --ref <branch>
```

## Updating the baseline

Only a drop fails, so an improvement passes with the old baseline. Update the baseline when retrieval
improves, otherwise a later regression could hide behind the gain. Update it also when a drop is
accepted on purpose, or when the questions change.

1. Run the benchmark on the branch and download the reports:
   `gh run download <run-id> --pattern 'rag-report-*' --dir reports`
2. Write the new baseline:
   `python scripts/compare_rag_reports.py reports/*/*.json --write-baseline "<branch> @ <commit>, <run link>"`
3. Commit the file in the same pull request. The description must give the old and new relevance and
   the reason for the change. A lower baseline needs an explicit approval from the reviewer.

The command also prints the deviation between the runs. If it has clearly changed, update `MAX_DROP` in
the script and this page.

The baseline records the commit, corpus version, models, package versions and settings it was measured
with.
