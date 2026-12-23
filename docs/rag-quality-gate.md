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

## Why not the other numbers

Five runs of `master` at b718ea9 on GitHub
([run 51289598857](https://github.com/BitPolito/bitcoin-academy/actions/runs/51289598857)). Each one
indexed the corpus from scratch, then asked the questions with the normal pipeline and with degraded
versions of it.

| Pipeline | Relevance, five runs | Mean | Mean top score |
|---|---|---|---|
| Unchanged | 0.687, 0.648, 0.634, 0.618, 0.648 | 0.647 | 0.762 |
| Reranking off | 0.583, 0.523, 0.517, 0.528, 0.556 | 0.541 | 0.786 |
| Candidate pool of 5 (normally 20) | 0.468, 0.464, 0.435, 0.431, 0.455 | 0.451 | 0.668 |
| Candidate pool of 10 | 0.684, 0.663, 0.632, 0.630, 0.679 | 0.658 | 0.751 |
| Keyword search off | 0.681, 0.634, 0.614, 0.598, 0.645 | 0.634 | 0.773 |

- The top score is computed before reranking, so it goes up when reranking is off. The PASS / WARN /
  FAIL verdict depends on it and has the same defect.
- Comparing the cited sections with those of an earlier run does not work either. Two unchanged runs
  share only 39 to 47% of their sections. With reranking off the share is 33 to 38%, too close to tell
  them apart.

## Noise and threshold

Asking the same questions twice on one index gives identical passages. All the noise comes from
indexing: the vector index groups the passages differently each time.

The standard deviation between the five runs is 0.025. The mean of three runs therefore has a standard
error of about 0.015, and the threshold is three times that: the gate fails on a drop of more than
0.045. Five runs give only a rough estimate of the deviation, so review it at the next baseline update.

In the measurements, every group of three runs with reranking off, or with a pool of 5, fails. No group
of three unchanged runs does. One question that loses everything lowers the mean by at most 0.024 and
cannot fail the gate alone.

The gate does not see small losses. A pool of 10, or keyword search switched off, stays within the
noise.

## When it runs

`ci.yml` starts the benchmark on pull requests that change a file listed in `.github/rag-paths.txt`:
retrieval, chunking, parsing, the QVAC embedding code, the dependency files and the benchmark itself.
`Quality gate` waits for the result, so a regression blocks the merge with no change to the branch
protection. On any other pull request the benchmark is skipped, and `Quality gate` accepts that only
when no listed file changed. A path filter on a separate workflow could not do this: a workflow that
does not start never reports, and a required check would wait forever.

The three runs are parallel jobs of 15 to 45 minutes each, most of it indexing. The limit is 120 minutes.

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
