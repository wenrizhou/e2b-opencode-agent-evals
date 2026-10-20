# Report-level loser-reason categories

The generic prompt is `prompts/reason_report_taxonomy_v1.md`. It proposes explicit
failure descriptions (for example, “交付物不完整或不可用”), definitions, boundaries
and traceable examples. It accepts raw reasons or extracted labels and can use an
existing taxonomy as optional input. Its category count is a presentation target,
not a fixed ontology.

`summarize_reason_taxonomy.py` runs prepared label requests through the configured
judge, then synthesizes a candidate taxonomy and reviews every label against it.
This stage is separate from synonym merging and the legacy seven categories. It
does not update the leaderboard, behavior metrics or report percentages.

## Prepared direct7 inputs

`out/direct7_first300_20260928/reason_taxonomy_input_v1` contains:

- `labels.jsonl`: all 2,890 candidate labels, original label names, existing
  example quotes and IDs. Each example includes the battle's loser side.
- `batches/batch_001.txt` through `batch_020.txt`: whole-label requests, each with
  the generic prompt and explicit partial-batch scope. The approximately 40,000
  data-character budget is not a token guarantee.
- `batch_manifest.json`: membership, request hashes and prompt hash.
- `manifest.json`: original source hashes and verification metadata.

These labels originated from 1,459 screened decisive judge reasons. The 3,675
example quotes match their source reasons verbatim, but are not exhaustive
evidence for every battle assigned to each label. All label IDs are local to this
input snapshot; use battle IDs for eventual battle-level statistics.

The runner validates prompt hashes, batch membership and embedded label data.
For future datasets, prepare the same manifest/JSONL format or extend the input
preparation step; the runner is not a new raw-reason extractor. Do not reuse this
snapshot's IDs or original-source counts for different data.

## Run and resume

From the repository root:

```bash
python3 -u arena/summarize_reason_taxonomy.py \
  --input-dir arena/out/direct7_first300_20260928/reason_taxonomy_input_v1 \
  --out-dir arena/out/direct7_first300_20260928/reason_taxonomy_deepseek_v2 \
  --stage all --workers 4 --run
```

The command reads the same `judge` configuration as other arena scripts,
including `config.local.json` overrides and ignored `arena/.env`. It does not
print the API URL or key. The direct7 run uses `deepseek-v4.1-flash`.
The default output allowance is 32,768 tokens, including any provider reasoning
budget. A pilot with 16,384 tokens is retained separately in
`reason_taxonomy_deepseek_v1`; its accepted first-batch response nearly exhausted
that allowance. The full run uses a fresh `reason_taxonomy_deepseek_v2` directory
so results with different request settings are not silently mixed.

Omit `--run` for offline preparation/cache export (the current runner still
requires configured credentials to bind the endpoint identity). Add
`--stage batches --limit 1 --run` for a first-batch smoke run. `--limit` bounds
new jobs across this invocation; API transport retries are separate attempts.
Stage options are `batches`, `synthesize`, `review`, and `all`. Later stages
require earlier-stage caches; `all` advances through all available dependencies.

Successful results are reused. Retry failed jobs by repeating the command.
Changing the inputs, prompt, judge model, endpoint or request settings requires a
fresh output directory. A process lock prevents concurrent writers to one run.

The workflow contains 20 batch proposals, one global synthesis, and 20 coverage
reviews for this prepared input: 41 logical jobs before any necessary retries.
Each request saves its exact prompt and an append-only attempt record. Responses
are redacted before persistence; truncated responses are not accepted. Review
responses must include each input label exactly once and may only reference real
categories. This structural validation does not prove semantic correctness.

## Outputs and interpretation

- `progress.json`: summary at the end of an invocation; during a running stage,
  consult console output and `results/` for newly completed jobs.
- `results/`: individual results and usage, bound to prompt and judge identity.
- `attempts/`: retained attempt history, including failures.
- `taxonomy_candidate.md`: readable candidate taxonomy and review summary.
- `taxonomy_candidate.json`: categories and per-label coverage assessments.

Review outcomes are `fit`, `ambiguous`, `uncovered`, and `compound`. Non-`fit`
labels deliberately have no category assignment. `fit` is only a preliminary
label-level assessment based on available examples. Candidate category names,
boundaries, and unresolved items must be reviewed before replacing report labels.
The runner does not automatically revise the taxonomy to hide unresolved cases.

All counts in the candidate report are label counts, not battle counts or rates.
After choosing a taxonomy version, resolve ambiguous/compound cases against
individual source evidence and deduplicate by battle ID before computing any
mention rate. Different taxonomy versions require historical remapping for
like-for-like comparisons.

## Validation

```bash
python3 -m unittest discover -s arena/tests -p 'test_summarize_reason_taxonomy.py' -v
```

Tests cover complete review membership, rejecting forced assignments and invented
references, cache identity, retry history, request limits and truncation handling.

## Offline Codex revision (no new judge calls)

The 2026-10-14 revision is under
`out/direct7_first300_20260928/reason_taxonomy_codex_revision_v1/`.
The user requested direct Codex review instead of further DeepSeek requests.
`decisions.json` contains the authored category definitions, explicit group and
occurrence decisions, pending explanations, curated synonym families, and frozen
source hashes. It is generated experiment data and remains ignored by Git.
The revised taxonomy has 16 explicit failure names. Its readable report is
`revision.md`; it does not replace the legacy seven report categories.

The source for splitting is **4,937 individual evidence records**, from
`reason_merge_v1/merged_reason_evidence.jsonl`, joined by battle ID to complete
`valid_judge_reasons.jsonl` reasons. These records cover 1,454 of the 1,459 screened
reasons. Five screened reasons had no extracted evidence in this upstream source;
they are not silently added as successful mappings or treated as zero-defect
battles. The 2,890 IDs are label groups, not battles.

To reproduce the offline export from the existing authored ledger:

```bash
python3 arena/revise_reason_taxonomy.py \
  --base arena/out/direct7_first300_20260928 \
  --decisions arena/out/direct7_first300_20260928/reason_taxonomy_codex_revision_v1/decisions.json \
  --out arena/out/direct7_first300_20260928/reason_taxonomy_codex_revision_v1
```

This program does not import the judge, read credentials or make network calls.
It does **not** semantically classify new data on its own: decisions must be
authored after reading that data. Precedence is occurrence decision → original
label decision → group decision → reviewed category default. Different members
of a merged group can receive different categories. Never assign the union of
all group categories to every battle. A single evidence record may instead have
several supported atomic problems, with a pending part retained separately.

Each atom keeps a verbatim quotation; complete reasons can be joined through
`full_reason_source` and `battle_id`. Source hashes prevent ordinal occurrence IDs
being accidentally applied to reordered or changed inputs. Pending evidence is
exported with complete original reasons in `pending_evidence.jsonl`.
`revision.json` includes old/new group mappings, record coverage, decision levels
and consistency results. Normalized-name and curated-synonym checks expose
conflicts without rewriting decisions; conflicts produce exit status 2.

`reviewed_default` means review at the label-directory level, followed by the
stated category mapping. It does not mean each complete original trajectory has
been independently audited. Structural checks and selected synonym families do
not prove semantic completeness. The review retains doubtful original judge
claims, such as inferring non-reading from no file writes, or treating small files
as necessarily incomplete, for evidence review instead of forcing labels.

```bash
python3 -m unittest discover -s arena/tests -p 'test_revise_reason_taxonomy.py' -v
```

This revision changes postprocessing classification only. It does not change
model runs, evaluation conditions, battle verdicts, rankings, behavior metrics or
published HTML. Recomputing report rates requires choosing this taxonomy version
explicitly, retaining unknown coverage, and deduplicating each category by battle.

## Approved 16-category classification of full reasons

`reason_taxonomy_v2.json` defines the reviewed 16 categories, their meanings and
boundaries. `prompts/judge_loss_reasons_v2.md` is a separate classifier prompt:
it contains no correction, command-recovery or tool-hallucination evaluation.
Each request includes the taxonomy and **one complete original battle reason**.
This stage classifies reasons against the fixed taxonomy; it does not discover
categories or map the 2,890 earlier label groups.

The approved direct7 run uses `deepseek-v4.1-flash` from the existing judge config:

```bash
python3 -u arena/classify_loss_reasons.py \
  --spec arena/postprocess_direct7.json \
  --reasons arena/out/direct7_first300_20260928/valid_judge_reasons.jsonl \
  --behavior-metrics arena/out/direct7_first300_20260928/acceptance_cachecopy/behavior_metrics.json \
  --out arena/out/direct7_first300_20260928/loss_reasons_16_approved_v1 \
  --workers 32 --run \
  --export-html \
    arena/out/direct7_first300_20260928/acceptance_cachecopy/leaderboard_acceptance.html \
    arena/out/direct7_first300_20260928/leaderboard/leaderboard_with_reasons.html
```

The input contains 1,459 screened, decisive judge reasons from ranked battles.
The classifier independently determines validity, so the final denominator need
not equal the former seven-category classifier's 1,454 valid reasons. Automatic
failure-routing verdicts are excluded from this classification input. Uncertain
claims are skipped individually; other supported claims in the same reason
remain eligible. Substantive reasons with no certain category are valid with an
empty mention list and stay in the valid-reason denominator.

The runner verifies original reason text, battle identity, outcome, loser and
recorded runs against the ranked pool and full archives. Successful cache records
are bound to the model, endpoint, prompt and taxonomy. Repeat the same command to
resume; it retries failed jobs without reclassifying successful ones. By default
there are at most three passes per invocation. `--limit` bounds a trial run; omit
`--run` for offline aggregation of existing results. Do not run concurrent writers
against the same directory.

The earlier `loss_reasons_16_v2` pilot used an unapproved prompt and is separate
from `loss_reasons_16_approved_v1`. Do not combine their results.

Outputs include exact `requests.jsonl`, append-only `judgments.jsonl`,
`plan.json`, live `progress.json`, combined `behavior_metrics.json`, and
`leaderboard_16_categories.html`. Existing behavior metrics and ranking data are
preserved. Requested existing HTML pages update only when all jobs resolve;
their previous contents are retained once in `html_backups/`.

Some responses place the explanation in each mention's `reason` field and omit
the outer `reason`. The reader can join those existing explanations verbatim
into the outer field when every mention has a nonempty explanation. This does
not alter validity, category IDs or quotations, and the usual validation still
applies. Such accepted records retain `original_result` and
`response_normalization=promote_per_mention_reasons` for review. Truly missing
explanations remain failures to retry.

For a completed batch, export a standalone cross-model distribution:

```bash
python3 arena/export_reason_distribution.py \
  --metrics arena/out/direct7_first300_20260928/loss_reasons_16_approved_v1/behavior_metrics.json \
  --out arena/out/direct7_first300_20260928/loss_reasons_16_approved_v1
```

This creates `reason_distribution.html`, `.csv` and `.md`. The exporter verifies
that all jobs are complete and all rates agree with saved counts. Mention rate is
the number of valid loss reasons mentioning a category divided by that model's
valid loss reasons. A category counts once per battle. The pooled baseline uses
all models' valid reasons as a weighted denominator. These are reason mention
rates, not actual task defect rates or independent task-level probabilities.
