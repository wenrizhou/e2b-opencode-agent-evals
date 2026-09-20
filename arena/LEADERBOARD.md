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
