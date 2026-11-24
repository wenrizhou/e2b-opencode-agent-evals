# Offline HTML report

Render an existing leaderboard and its exact battle pool without refitting BT:

```bash
python3 arena/export_html.py \
  --leaderboard PATH/leaderboard/leaderboard.json \
  --battles PATH/battles.jsonl
```

The output defaults to `leaderboard.html` beside the input leaderboard. Open it
directly in a browser: no server, network, or third-party dependencies are needed.
Use `--out`, `--version`, and `--label` to override its destination and experiment
names. The generated HTML is standalone; the exporter needs its adjacent
`report_template.html` and `build_leaderboard.py` files.

Supply the same battle pool in its original order. Multiple JSONL or JSONL.gz
inputs are supported. The exporter reuses archive validation and checks the
normalized pool SHA-256, model roster, task counts, votes and judge metadata.
A different pool is rejected even if its battle count is unchanged. Inputs are
read-only and cannot be used as the output destination.

The report contains a sortable leaderboard, original rating confidence intervals
and rank ranges, both win-rate conventions and a directed comparison matrix.
Both-good and both-bad remain distinct counts but both score as ties. All-tie
pairs have an undefined decisive win rate (`NA`); unplayed pairs remain missing.
The minimum sample threshold uses all battles for half-tie win rates and only
decisive battles for decisive win rates. The count view always shows total
battles. Matrix coverage counts directed cells, excluding the diagonal and unplayed pairs;
A versus B and B versus A count separately, matching the text-Arena report.
The default metric is decisive win rate. This display count does not duplicate
battles in the scoring pool.

For a board produced by `add_model.py`, `metadata.run_policy.incremental_models`
identifies all models admitted as new in that version. Their names are followed
by purple `新` badges in the leaderboard table. The exporter derives these
display markers without changing model identifiers, ratings or sorting.
Re-exporting the same leaderboard preserves them. Older boards without the
plural field fall back to `incremental_model` and honor `mark_as_new` for that
single model. Set `mark_as_new: false` in the admission spec to display the
current model as an ordinary participant without removing prior badges.
`incremental_model` still records the latest admission, and that model
contributes to all ratings, matrix cells, diagnostics, behavior metrics and
dimension analyses.
Set `generate_report: false` to finish admission without a standalone model
report; the leaderboard then omits the report link, including on later exports.
The model-diagnostics picker initially selects this newly admitted model;
manual model switching remains available. Older boards keep their existing default.
Incremental boards do not require the historical rebuild's `battle_audit` field;
their scope disclosure describes model admission instead. The main table and
matrix render before diagnostics initialize.

Model diagnostics accept `--diagnostics PATH/diagnostics.json`, verified against
the exact normalized battle-pool hash and model roster. Missing diagnostics are
explicitly shown as unavailable. Repeat rate and token averages remain omitted.
Optional dimension rankings use a separately versioned task classification.
Provisional status, fit warnings, failure-routing
counts, input hashes and scoring limitations are retained. This display export
changes no evaluation conditions or previous scores.

Run the relevant suite with:

```bash
/opt/conda/envs/e2b-arena/bin/python -m unittest discover -s arena/tests -v
```

With Playwright and Chromium already installed, verify the rendered page and
controls at desktop and mobile widths without running agents or judges:

```bash
python3 arena/tests/check_leaderboard_browser.py PATH/leaderboard.html \
  --chromium PATH/TO/chromium --screenshots /tmp/leaderboard-browser-checks
```

## Dimension Leaderboards

Add direct battle win rates grouped by the separately versioned task catalog:

```bash
.venv/bin/python arena/export_html.py \
  --leaderboard arena/out/minicpm5_first300_20261015_v2/leaderboard/leaderboard.json \
  --battles arena/out/minicpm5_first300_20261015_v2/battles.jsonl \
  --diagnostics arena/out/minicpm5_first300_20261015_v2/diagnostics.json \
  --behavior-metrics arena/out/minicpm5_first300_20261015_v2/metrics/behavior_metrics.json \
  --tasks data/14_final/tasks.jsonl \
  --classification-tasks data/14_final/task_classification_review_20261014/confirmed_r3/tasks_137.jsonl \
  --out arena/out/minicpm5_dimensions_confirmed_r3_v1/leaderboard.html
```

`--tasks` and `--classification-tasks` must be supplied together. The taxonomy
defaults to `taxonomy.json` next to the classified catalog; override it with
`--classification-taxonomy`. Every retained task must match the original JSON
after removing only `classification` and `classification_version`. Unknown or
duplicate task IDs, missing battle classifications, changed task content, and
inconsistent taxonomy labels fail validation. Classification records, confirmation
sources, version and file hashes are retained. Classification is a reporting
overlay: the trajectory inputs, battle pool, BT fit and behavior metrics stay
unchanged. The removed 050 task was already absent from the current scored pool.

The shared `dimension_leaderboard.py` calculates every model in every category.
The confirmed_r3 taxonomy contains 39 categories, 37 with tasks. Domain and code
identify each category; similarly named `其他` categories stay distinct. Empty
categories show no ranking. Each unique battle has equal weight. The default
ranking uses decisive win rate and judge-only results. Controls also offer
half-tie rates and all scoring sources, including failure routing. Both tie
types remain visible. Exact fractions determine competition ranks (1, 1, 3);
undefined denominators have null rates and no rank. These are direct descriptive
rates, not separately refitted BT ratings or human judgments.

Each model row shows total battles and distinct task count, with details for
outcomes, different opponents and underlying battle IDs. Different tasks and
opponents need not have equal coverage; multiple battles from one task are not
independent task samples. Rows covering fewer than three tasks are marked as
limited samples. No significance or stable generalization claim is made.

The shared dimension section also groups track leaders into model cards. Each
secondary category is one track; all models with exact rank 1 using all scored
battles (LLM judgments plus timeout failure routing) and the selected win-rate
convention are included. The source filter affects only the detailed ranking,
not the representative cards. Clicking a track switches the detailed ranking
to all scored battles so its figures match the card. Cards sort by tracks led, and omit
models with no leading tracks. Undefined rates and empty categories appoint no
leader. Tied tracks count once for each co-leader, so card counts can exceed the
number of ranked tracks. Each entry retains timeout-routing counts, battle/task coverage and small-sample
warnings, and links to that category's ranking. Cards initially show three tracks
per model, with the remaining entries available in an expandable list. These are
descriptive leaders, not evidence of statistically significant superiority.
Other unscored terminal errors, including context-limit and artifact-collection
failures, remain in diagnostics and are not newly scored by this display change.

The model ability section uses the same shared template in leaderboard and report
exports. Its picker defaults to the newly admitted model. Overview values reuse
the overall rank, BT rating, configured-confidence score interval, possible rank
range and vote count without fitting again. Ability tracks always use all scored
battles and decisive win rates: wins greater than losses are strengths; wins less
than or equal to losses are improvement tracks. Undefined denominators are listed
separately and never treated as zero. Improvement tracks sort by ascending exact
rate, strengths by descending rate; ties sort by task coverage, battle count and
category code. All improvement tracks appear initially. If there are K of them,
the first K strengths appear, with a native disclosure for the remainder. With
no improvement tracks, up to five strengths appear; insufficient strengths are
never padded. Track navigation opens the matching all-source, decisive ranking.
The section is unaffected by the detailed ranking's source and rate filters.
Neither ability nor leader cards call an analysis model or modify scoring data.

These sections are generated from `dimension_section.html`, not patched into
individual exported files. Re-export with the original `--tasks` and the same
`--classification-tasks` to retain them, including for future model rosters.

## Planned token metric

Deferred at user request: consider an `avg_tokens` column for Agent reports.
Investigate recording native model usage during trajectory generation, then define
input/output/reasoning coverage and per-turn versus per-task aggregation before
adding the column. Do not use judge token usage as agent token usage. No collection
or scoring changes are part of the current HTML alignment work.

## First-run model diagnostics (seven-model report)

The user-approved comparison policy is **first non-retry run, 300 seconds per
turn, within explicitly named batches**. Select by the run filename timestamp,
not by success status. Verify the budget in the exact sibling `.run.log`;
`record.log_path` can be stale. Unknown budgets are excluded and recorded in the
manifest; missing results remain visible and are never treated as successes.

Run the offline builder with a **new/empty output directory**:

```bash
/opt/conda/envs/e2b-arena/bin/python arena/build_diagnostics.py \
  --spec arena/diagnostics_direct7.json \
  --out arena/out/direct7_first300_20260928
```

The spec names the seven model directories, task catalog, original battle pool
and full archives. Task `tooluse_research_report_proposal_multiturn_050_zh` is
excluded for every model; `tooluse_education_research_other_multiturn_027_zh`
is retained with its attachment warning. Do not silently add new batches to an
existing comparison: pin a fresh spec/output version instead.

### Metrics and retries

Four mutually exclusive terminal-error rates: turn execution timeout, explicit
input-length overflow, workspace/artifact collection ReadTimeout, and other
terminal errors. The denominator is the number of tasks with a selected terminal
run (completed or failed), including failures omitted by battle routing. Recovered
intermediate tool errors are not task failures. Zero samples produce NA.

Ranks use exact rational rates, ascending (lower is better); ties use competition
ranking (1, 1, 3). The reference is the unweighted median of models with results.
The page shows numerator/denominator, rank, median and percentage-point difference;
these are descriptive, not significance tests or a composite capability score.

A matching 600-second retry is the first automatic retry after the selected
first-run timeout and before another independent non-retry attempt. It never
replaces the main result. Recovery completion rate = completed retries / actual
matching retries, not / all tasks. `completed` is pipeline completion, not proven
answer or artifact quality. All missing, unmatched and ignored-budget inputs are
inspectable in `run_manifest.json`.

### Rebuild the main board without judging new content

`build_diagnostics.py` retains the original scheduled pair/task combinations.
Full archive records must match each original normalized battle exactly. Existing
judge verdicts can be reused only when **both selected run filenames match**.
For changed runs, first-run timeout uses the existing failure-routing policy;
non-timeout failures are skipped by the board but counted by diagnostics. Changed
completed/completed pairs require a new judgment and are excluded with
`needs_judge` audit entries; the builder never calls a judge or makes up a verdict.

Outputs: `battles.jsonl`, `diagnostics.json`, `run_manifest.json`, and rebuilt
`leaderboard/{leaderboard.json,leaderboard.csv,leaderboard.md,leaderboard.html}`.
Original runs and battle archives are never overwritten. The manifest records
selected/retry paths, file and log hashes, unused candidates and every battle
routing decision. Input endpoint limits have not been standardized retroactively;
the page explicitly limits its comparability claim to the selection/time policy.

To update only presentation after building the data:

```bash
python3 arena/export_html.py \
  --leaderboard arena/out/direct7_first300_20260928/leaderboard/leaderboard.json \
  --battles arena/out/direct7_first300_20260928/battles.jsonl \
  --diagnostics arena/out/direct7_first300_20260928/diagnostics.json \
  --version direct7_first300_20260928 \
  --label '首次 300 秒 · 排除 050 · 重试单列'
```

The diagnostic picker, cards, metric bars, median ticks and evidence styling are
adapted directly from the supplied text-Arena HTML. Mobile layouts keep metric
labels, values and ranks readable. No browser-side network or data requests are
needed.


## Execution behavior and judge-reason preview

The model picker also switches the execution-behavior and judge-reason cards.
All new values, counts, ranks, medians, comparisons and evidence are explicitly
pending (`待计算`); no ratios or bar lengths are fabricated. The cards reuse the
text-Arena layout and native evidence disclosures. This is presentation only:
no new metrics are calculated, no full judge archives are classified, and the
main leaderboard and first-300-second selection policy are unchanged.

Execution behavior reserves correction compliance, command-error recovery
(including median retries to successful recovery), and nonexistent-tool calls.
Judge-reason categories use effective loss reasons, with a pooled denominator
weighted by reason-record count rather than a median across models. Reasons must
match the selected first runs and exclude automatic losses without substantive
analysis. Zero-baseline handling remains deferred to statistical implementation.

The objective-defect task-name evidence list is omitted from the page. Metric
counts, ranks, median comparisons and explanatory tooltips remain available.

The recovery card shows aggregate completion rates and counts only; its per-task
retry list is omitted. Underlying diagnostics and retry records are unchanged.

## Post-leaderboard behavior metrics

The report template accepts `behavior_metrics.json` only when its battle-pool hash
and model roster exactly match the report. Until the optional judge stage finishes,
the page keeps the existing pending placeholders. Once attached, the execution
behavior cards show values, numerator/denominator and coverage without per-task
evidence disclosures; the judge-reason card retains its evidence disclosure.
Correction success is shown as an end-to-end result over the fixed
correction set, alongside the conditional rate among reached, assessable turns
and the unreached/unassessable counts. Tool hallucination shows confirmed-task
incidence among assessable tasks alongside coverage over all scheduled tasks;
unassessable tasks are not treated as clean. Neither of these two behavior rates
is ranked in the HTML. Command recovery retains its rank and median comparison.
Existing objective diagnostics and retry aggregates remain separate.

## Sixteen-category judge-reason classification

The current template reads category labels, definitions and boundaries from the
attached `reason_taxonomy` and `category_labels`; the category count is not fixed
at seven. It displays the classification model and taxonomy version separately
from the earlier behavior-metric provenance. See `REASON_TAXONOMY.md` for the
approved `classify_loss_reasons.py` workflow and its resumable command.

The completed 16-category output combines fresh reason classifications with the
existing three behavior metrics. Its `behavior_metrics.json` is saved in the
classification output directory; the older input metrics file is a preserved
source snapshot. When exporting the board later, use the new combined file or
the old seven-category data would be displayed again.

`export_reason_distribution.py` also renders a standalone cross-model table with
all 16 categories, per-model numerators and denominators, and the pooled baseline.
The accompanying CSV and Markdown use the same validated counts.
