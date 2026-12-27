# RAG quality gate

A pull request that makes retrieval clearly worse fails CI. This page says what is measured, how the
threshold was chosen, when the gate runs and how to change the baseline.

## What is measured

The suite (`services/ai/tests/test_rag.py`) asks 41 technical questions about *Mastering Bitcoin*.
Each question has expected keywords in `services/ai/tests/data/rag_golden_technical.json`. A retrieved
passage is relevant when its full text contains at least one of them.

Each question scores the share of relevant passages in the top 10, with more weight on the first
positions (weight `1 / log2(position + 1)`, as in nDCG). The score goes from 0 to 1. The gate looks at
the mean over all questions, and `scripts/compare_rag_reports.py` compares it with
`services/ai/tests/data/rag_baseline_technical.json`.

A question that is missing, or that did not run, fails the gate with its own message, because an
incomplete measurement proves nothing.

## The measurements

Two runs on the code of v1.0 (`master` at 0ddccd8,
[run 52120890219](https://github.com/BitPolito/bitcoin-academy/actions/runs/52120890219)). Each one
indexed the corpus from scratch, then asked the questions with the normal pipeline and with degraded
versions of it. The two runs gave the same numbers in every row.

| Pipeline | Relevance | Drop | Mean top score |
|---|---|---|---|
| Unchanged | 0.769 | | 0.854 |
| Unchanged, asked a second time | 0.769 | 0 | 0.854 |
| Reranking off | 0.718 | 0.051 | 0.860 |
| Candidate pool of 5 (normally 20) | 0.509 | 0.261 | 0.801 |
| Candidate pool of 10 | 0.751 | 0.018 | 0.845 |
| Keyword search off | 0.769 | 0 | 0.792 |

The top score cannot be used for the gate. It is computed before reranking, so it does not fall when
reranking is off. The PASS / WARN / FAIL verdict depends on it and has the same defect.

## The noise

The same code gives the same result. The three runs that made the baseline
([run 52116454218](https://github.com/BitPolito/bitcoin-academy/actions/runs/52116454218)) and the two
above indexed the corpus five times, and all have a relevance of 0.7694. In the first three the passages
are identical for 39 questions of 41. The other two questions differ by one or two passages, which moves
the mean by less than 0.0001. So one run is enough.

Up to #408 it was different. The QVAC library searched only some groups of vectors, chosen from a random
starting point, and five unchanged runs went from 0.689 to 0.721. The vectors are now in TurboVec, which
compares the question with all of them. If the index changes again, measure the noise again.

## The threshold

The gate fails on a drop of more than 0.010. That is about a hundred times the noise and about half of
the smallest drop in the table, so it catches a pool of 10, a pool of 5 and reranking switched off.

One question of 41 weighs up to 0.024, so a single question that loses its passages can fail the gate.
Without noise that is a real change of the code. The summary lists the questions that moved most. If
the loss is acceptable, update the baseline and say why.

Switching keyword search off is not seen: on these questions it does not change how many relevant
passages come back.

## When it runs

`ci.yml` starts the benchmark on pull requests that change a file listed in `.github/rag-paths.txt`:
retrieval, chunking, parsing, the QVAC embedding code, the dependency files and the benchmark itself.
`Quality gate` waits for the result, so a regression blocks the merge with no change to the branch
protection. On any other pull request the benchmark is skipped, and `Quality gate` accepts that only
when no listed file changed. A path filter on a separate workflow could not do this: a workflow that
does not start never reports, and a required check would wait forever.

The benchmark takes 14 to 45 minutes, most of it indexing. The limit is 120 minutes.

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

1. Run the benchmark on the branch and download the report:
   `gh run download <run-id> --name rag-report --dir reports`
2. Write the new baseline:
   `python scripts/compare_rag_reports.py reports/rag_report.json --write-baseline "<branch> @ <commit>, <run link>"`
3. Commit the file in the same pull request. The description must give the old and new relevance and
   the reason for the change. A lower baseline needs an explicit approval from the reviewer.

With more than one report the command also prints the largest difference between the runs. If it is not
close to zero any more, update `MAX_DROP` in the script and this page.

The baseline records the commit, corpus version, models, package versions and settings it was measured
with.
