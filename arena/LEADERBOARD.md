# Agent Arena leaderboard export

`build_leaderboard.py` consumes judged battles, not trajectories. It makes no
network requests, does not create sandboxes, and does not regenerate answers.
Existing model trajectories can be reused for the judging stage.

## Run

From the repository root, after `run_arena.py` has produced `battles.jsonl`:

```bash
/opt/conda/envs/e2b-arena/bin/python arena/build_leaderboard.py \
  --battles arena/out/battles.jsonl \
  --out arena/out/leaderboards/agent-trial
```

When judging used a custom output directory, pass its `battles.jsonl` instead.
Several archives can follow `--battles`; supply them in chronological order.
Both slim/full JSONL and compressed JSONL.gz are supported. Exact repeated UIDs
across archive layers count once. Conflicting UIDs, repeated unordered
model-pair/task combinations, invalid verdicts, and mixed judge/prompt/criteria
metadata are rejected. Flip-audit files do not belong in the scoring pool.
Explicitly skipped/unjudged rows from full archives are counted and excluded.

The script infers participants from the battles. It does not read or modify
either model roster, and does not require deployment IDs or API keys.

## Human Annotations

Import the final overall verdicts from an annotation export, aligned to frozen
pair identities and their original A/B order:

```bash
.venv/bin/python arena/build_leaderboard.py \
  --human-annotations data/标注结果-arena多轮轨迹评测1023-20261026143449.json \
  --human-pairs data/human_eval_78_rejudge_20261028/pairs.jsonl \
  --out arena/out/human78_leaderboard_20261029/leaderboard

.venv/bin/python arena/export_html.py \
  --leaderboard arena/out/human78_leaderboard_20261029/leaderboard/leaderboard.json \
  --battles arena/out/human78_leaderboard_20261029/leaderboard/battles.jsonl \
  --version human78-20261029 --label 人评暂定榜
```

This mode reads only `最终结果` overall-winner records, including final
quality-reviewed verdicts. It rejects duplicate or unmatched annotations,
unknown labels, changed A/B order, and repeated pair/task identities. Both-good
and both-bad remain distinct outcomes and both score as ties in the unchanged
BT engine. Human and machine judgments cannot be mixed in one pool.

The export includes a reusable `battles.jsonl` with `decided_by: human`, source
file and pair-manifest hashes, the original label, and per-annotation hashes.
`prompt_sha256` and machine rubric-review status are null. The import-protocol
hash describes extraction and mapping rules, not the unavailable instructions
given to human annotators. No model requests or machine postprocessing run.

Human inputs require an explicit `--out` directory to avoid replacing the
default machine leaderboard. Human boards are provisional. They use one annotation snapshot rather than
inferring stability history from export row order. Confidence intervals retain
the existing per-battle sandwich estimator; repeated tasks and trajectories are
not independent task samples, and no task-cluster correction is applied. Scores
are relative to this human sample and model pool, so they are not directly
comparable with scores fitted on a different machine-judged pool.

The standalone HTML retains ranking, confidence intervals and the comparison
matrix, and omits unavailable machine diagnostics and model-report links.

## Outputs

- `leaderboard.json`: native `rows_fit` fields, input provenance, listing checks.
- `leaderboard.csv`: ranks, ratings, confidence intervals, votes, status.
- `leaderboard.md`: readable table and provisional/publication-check status.
- `metadata.json`: input hashes, judge signature, scoring settings, dependency
  versions, code hashes, outcome counts and replay checkpoints.

Each output file is replaced atomically. Use a separate output directory for
each experiment. Model scores are relative to the compared pool, not percentages
or scores out of 100; they are not directly comparable to the text-Arena board.

## Method and reference implementation

The implementation follows these files from the original text-Arena project:

- `repo/scripts/run_arena_loop.py`: direct `build_leaderboard_rows` fitting.
- `repo/scripts/common.py`: backend checks and CSV/Markdown export conventions.
- `repo/third_party/arena_plugin/arena_plugin/core/scoring.py`: Bradley-Terry
  ratings and sandwich confidence intervals through `arena-rank`.
- `repo/third_party/arena_plugin/arena_plugin/core/leaderboard.py`: rank ranges
  and listing gates.

The existing vendored core is reused without modifications. English battle keys
are explicitly mapped to `BattleRecord`'s original keys. Both good and both bad
retain the reference engine's tie semantics. Missing BT dependencies fail
explicitly; no empty board or flat fallback ratings are exported.

Settings come from `engine_config` in `--config` (default `arena/config.json`),
with the same adjacent `config.local.json` override convention as the judge
runner. Defaults are significance level 0.05, unweighted BT, and listing gates
of 30 votes, CI width at most 36, and a last-three rating jump below 25.
IPW is rejected because the current slim archive does not preserve sampling
weights. The legacy `battles.min_votes_per_model=480` is not a listing gate and
is not applied; neither is the old 7,200-battle budget.

Listing history is replayed from the last three growing cumulative prefixes at
`engine_config.batch_size` boundaries, including the final partial batch. Each
prefix must contain the same connected model set. This is a documented offline
replay, not a claim to reconstruct the live scheduler's exact checkpoint history.
The final fit always uses every accepted unique battle. Re-exporting identical
data cannot manufacture three observations of rating stability.

A disconnected comparison graph cannot identify a global ranking and is
rejected. Non-finite ratings fail; invalid confidence intervals are exported as
null/NA and cannot pass listing gates.

One-sided results can also have no finite unregularized BT maximum-likelihood
estimate even when the backend returns finite numbers and very narrow intervals.
The exporter checks strong connectivity of the directed win graph (ties provide
evidence in both directions). Separated comparisons retain the reference
backend's numerical ratings for diagnostics, but CI/rank intervals become null/NA,
listing is blocked, and `fit_warnings` reports `separated_comparisons`. Separated
prefix fits do not contribute to rating stability history. No smoothing votes
or alternative scoring algorithm are introduced.

## Provisional versus listed

Scores remain visible when the sample is small or the prompt is unfrozen.
`rows_fit[].status_i` and `listing_reasons` describe each model's statistical
status. `publication.ready` additionally checks the configured judge, criteria,
frozen prompt hash and historical draft flags. It does not certify equal image,
harness or deployment conditions; those remain experiment prerequisites.

The user confirmed the 138 current rubrics as human-reviewed on 2026-09-20.
Their local dataset status now records `reviewed` with the source of this
confirmation; future judging needs no `--allow-draft`. Historical battle archives
retain their original flags. Their old draft marker is not silently rewritten.

Exit codes: 0 means export succeeded (including a provisional board); 2 means an
input/dependency/scoring error; `--require-publishable` returns 3 after exporting
when listing/publication checks fail.

## Verify

```bash
/opt/conda/envs/e2b-arena/bin/python -m unittest discover -s arena/tests -v
```

Tests run real offline BT fits, check numerical agreement with the original
text-Arena implementation, consume the actual judge archive writer's outputs,
and exercise duplicate detection, metadata validation, listing history and CLI
exports. They do not issue paid judge requests.

Verification on 2026-09-20: all 32 Arena tests passed (15 exporter tests and 17
existing generator tests). The vendored engine's pytest suite had 17 passes and
one existing failure, `test_api_loads_dotenv_from_working_directory`. The same
failure reproduced against the original text-Arena API/test files, which are
byte-identical to this copy. The exporter does not import that API module.
The API suite used a temporary environment with test dependencies; the existing
evaluation environments were not modified.

## Completed live trial

The 2026-09-20 validation reused Qwen3.6 and DeepSeek trajectories on three shared
tasks. All three real judge calls produced archived verdicts, and the exporter
produced JSON, CSV, Markdown and metadata. DeepSeek won all three sampled battles.
The separated-comparison protection was then verified on these actual results:
raw BT ratings were unchanged, uncertainty fields became null/NA, and publication
remained blocked. The scoring, data and leaderboard core files were also checked
byte-for-byte against the original text-Arena copy.

See the local [validation report](out/qwen_deepseek_validation_20260920T061548Z/validation.md)
and [trial leaderboard](out/qwen_deepseek_validation_20260920T061548Z/leaderboard/leaderboard.md).
This verifies the path from existing trajectories through judging to export;
it does not validate live batch generation, formal comparability or judge quality.
The report records the different transports, missing image digests, unfrozen
prompt and a planning-task verdict that needs review before prompt freezing.

## Post-leaderboard behavior metrics (optional)

After exporting a leaderboard, the independent postprocess stage can judge
execution behavior and judge-reason keywords. It reads the exact first 300-second
run manifest and the fixed correction-label set; it never refits BT or changes
`battles.jsonl`:

```bash
python3 arena/build_leaderboard.py \
  --battles arena/out/direct7_first300_20260928/battles.jsonl \
  --out arena/out/direct7_first300_20260928/leaderboard \
  --postprocess-spec arena/postprocess_direct7.json
```

The command above creates a zero-request plan/aggregate preview. Add
`--postprocess-run` only after the behavior judge model, prompt, endpoint and
credential environment have been explicitly approved:

```bash
python3 arena/build_leaderboard.py ... \
  --postprocess-spec arena/postprocess_direct7.json --postprocess-run
```

The standalone equivalent is `arena/postprocess_leaderboard.py`. Its output
folder contains `plan.json`, append-only `judgments.jsonl`, `behavior_metrics.json`
and a signature. Failed requests can be retried; successful judgments are reused.
A changed input, label version, judge, prompt or endpoint requires a new output
folder. The judge archive is redacted before persistence and never stores API keys,
raw exceptions or request headers.

The correction denominator is fixed by
`data/14_final/correction_labels_v2/correction_events.jsonl` (45 labeled user
turns). A response that never reached the turn or has incomplete evidence is
reported separately and is not silently counted as implemented. Bash recovery
merges consecutive repairs of one command problem and excludes 600-second whole
-task retries. Tool hallucination requires runtime evidence that a nonexistent
**tool name** was rejected; shell syntax errors, missing dependencies, timeouts and
invalid arguments are not sufficient. Judge-reason categories use only reasons
matched to both selected first-run files; the pooled baseline is weighted by the
number of valid reason records. Zero baselines yield `NA` for the multiple.

### Behavior Judge v2

The three execution metrics use separate prompts in
`arena/prompts/judge_{steerability,bash_recovery,tool_hallucination}_v2.md`.
Correction evidence includes user requirements through the labeled turn, only
that turn's assistant response and calls, and available attachments/snapshots.
Bash evidence includes user requirements and chronological bash calls. Tool
hallucination evidence includes only invalid calls with an explicit runtime
rejection of a nonexistent tool name.

Rule screening remains enabled. Unreached correction turns, missing evidence,
no-bash traces and tool-call coverage are resolved or marked unassessable without
a judge request. Complete tool traces without invalid calls are evaluable zeros;
invalid calls without explicit nonexistent-tool evidence are unassessable. Inputs
over the configured size limit are unassessable, never silently truncated. Thus
the number of metric records is not the number of API requests.

The judge returns compact conclusions and call IDs. The program validates IDs,
chronology and nonduplication, derives command evidence and retry counts, and
records safe failure stages/codes. A completed bash tool status alone does not
prove command success; the judge must also check the output.

Run these metrics independently of the legacy fixed-category reason classifier:

```bash
/opt/conda/envs/e2b-arena/bin/python arena/postprocess_leaderboard.py \
  --spec arena/postprocess_direct7.json \
  --out arena/out/direct7_first300_20260928/behavior_metrics_v2 \
  --kinds steerability bash_recovery tool_hallucination --run
```

Omit `--run` to create an offline plan. All models must use the same v2 rules and
prompts in a new directory; do not import v1 judgments. Repeating the command
reuses validated results within that directory and retries unresolved requests.
The existing leaderboard and reason-discovery frequency table are unchanged.

## Discovering Frequent Judge Reasons

The reason-discovery workflow is independent of the older fixed-seven-category
`loss_reasons` implementation. It discovers candidate reasons from actual losing
battle explanations. It does not refit BT or publish diagnostic categories.

`extract_valid_judge_reasons.py` filters the current battle pool by decisive
outcome, judge decision, matching first-300-second runs and a nonempty reason.
`discover_judge_reasons.py` extracts labels and verbatim evidence in batches.
`merge_reason_labels.py` then normalizes those labels in batches, performs a
global synonym merge, and reviews merged members against the original evidence.
The review can split overbroad groups; final names remain candidates for review.

For the prepared direct7 batch directories, resume local normalization with
`--run --workers 4`; use `--retry-with-ids --run --workers 2` when the judge
cannot reliably copy source label text. Completed local batches are reused.
To run global merging and evidence review, then export frequencies:

```bash
python3 arena/merge_reason_labels.py \
  --discovery-dir arena/out/direct7_first300_20260928/reason_discovery_v1 \
  --out-dir arena/out/direct7_first300_20260928/reason_merge_v1 \
  --global-merge --review --run --workers 4
```

Omit `--run` to re-export from already successful global/review caches. Requests
are bound to their prompt, judge model and endpoint fingerprint; changed inputs
require a fresh directory. Failed attempts are retained in global/review archives.

Outputs are `merged_reason_frequency.{json,csv,md}`, `label_mapping.json` and
`merged_reason_evidence.jsonl`. Each reason counts distinct battle UIDs, not raw
label mentions or distinct tasks. The denominator is every screened input reason,
including records whose extraction returned no labels. Multiple causes can occur
in one battle, so percentages can sum above 100%. These are reason mention rates,
not task defect rates. The report records the denominator and source hashes.

For report-level parent categories above these fine labels, see
[`REASON_TAXONOMY.md`](REASON_TAXONOMY.md). The separate resumable runner proposes
explicit failure labels and reviews coverage; it does not replace the legacy
seven-category report or compute battle mention rates automatically.
