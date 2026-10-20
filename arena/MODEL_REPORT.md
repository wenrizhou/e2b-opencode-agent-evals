# Focused Model Report

The exporter reuses an existing leaderboard, diagnostics and completed
behavior/reason metrics. It does not run agents, change verdicts, or refit BT.
The optional automated report writer calls the configured LLM for evidence-based
case interpretation and synthesis, separately from evaluation judgments.
The example treats the existing Gemma-26B participant as a new-model demo and
compares it with the six other participants. The original seven-model results
remain unchanged.

From the repository root:

```bash
python3 arena/export_model_report.py \
  --spec arena/model_report_gemma26.json \
  --out arena/out/direct7_first300_20260928/model_report_gemma26/report.html
```

Open the resulting standalone HTML in a browser. The adjacent `report.json`
contains its input provenance, aggregates, cases and battle records. There are
no external assets, scripts or network dependencies in the exported page.

Without automation flags, the spec identifies the focus model, input artifacts,
curated case selections and editorial text. This preserves the original example.

## Automatic report

### Category Case Selection

The new category report uses `export_category_report.py`, both from the
`add_model.py` report stage and as an independent entry for existing outputs.
It assigns one distinct battle to each observed loss
category, up to all 16 configured categories. Only decisive LLM-judged battles
involving the focus model with valid, quote-checked reason classifications are
eligible. A category in a focus win describes the opponent's defect; a category
in a focus loss describes the focus model's defect.

Selection uses deterministic maximum bipartite matching between categories and
battle IDs. Scarce categories are processed first; augmenting paths reassign
earlier choices where needed to maximize coverage. Outcomes, opponent diversity
and the three behavior metrics do not influence category coverage. Distinct
battles may share the same task. Multi-label battles can serve only one primary
category. Categories without eligible candidates are omitted. If multiple
categories compete for too few distinct battles, unmatched categories are
disclosed separately rather than reusing battles or inventing evidence.

After metrics finish, prepare the cases and evidence without calling an LLM:

```bash
.venv/bin/python arena/export_category_report.py \
  --admission-out arena/out/minicpm5_first300_20261015_v2 \
  --out arena/out/minicpm5_category_report_v1/report.html
```

This exports an HTML/JSON report, a derived `category_report_spec.json`,
and `category_case_plan.json`. Without `--run-analysis`, no credentials are loaded
and no requests are made; exact cached report results can be reused. Exit code 3
means the prose is still pending, and 0 means the required analyses and synthesis
are complete. Reports with classified task data must finish the track analysis
before the final synthesis can run.
The case plan includes the
assigned category, its definition/exclusions when available, the actual losing
model and original classification quotes, alongside both trajectories' evidence.
It does not alter leaderboard or metric outputs. New admission runs use this
category policy automatically. Existing admission directories retain their
original input/code signature; use this independent entry to generate a new
report version from their completed leaderboard and metrics, without rerunning
judgments or changing the original admission outputs.

The category entry uses Chinese instructions from
`prompts/zh/model_report_case_v1.md` and prepends a Chinese category-specific
instruction. Synthesis uses `prompts/zh/model_report_summary_v1.md`.
JSON fields, evidence IDs, literal-quote checks
and prompt-hash cache identity retain the existing contract. Changing the Chinese
summary instructions invalidates an older summary cache entry, including a report
without classified tasks; exact matching case analyses remain reusable. The legacy entry
retains its English templates and default retry feedback. Regenerate the independent case plan to pick up
the Chinese instructions.

Generate or resume the case prose and final synthesis through the user's
Anthropic-compatible Messages service:

```bash
.venv/bin/python -u arena/export_category_report.py \
  --admission-out arena/out/minicpm5_first300_20261015_v2 \
  --out arena/out/minicpm5_category_report_v1/report.html \
  --run-analysis
```

The writer defaults to `claude-opus-5-5` at
`https://llm-center.modelbest.co/v1/messages`, with `x-api-key` and
`anthropic-version: 2023-06-01`. It reuses `ARENA_JUDGE_API_KEY` from the process
environment or ignored `arena/.env`; override the variable name with
`--api-key-env` or add local files with `--env-file`. Never pass a credential
value as a command argument. Optional settings are `--analysis-model`,
`--analysis-url`, `--workers` (2), `--max-tokens` (8192), `--timeout` (600 seconds),
and `--max-retries` (2 transport retries for transient errors).
With classified task data, `--summary-max-tokens` independently sets the final
synthesis limit (16384 by default); cases and track analysis still use
`--max-tokens`. Without classified tasks, synthesis retains `--max-tokens` and
the original cache workflow.

The writer runs one case per selected category. When classified task data is
provided, it then analyzes the task tracks and passes that validated analysis
into the final synthesis alongside the case analyses and aggregate evidence.
The report opens its core conclusions with a short overall assessment before
the individual conclusions. Track observations are integrated into those core
conclusions; no separate dimension prose chapter or all-dimension focus summary
is added.

Each stage must pass the schema and literal-quote checks before a dependent
stage runs. Failed jobs
are retried once at each stage, with Chinese feedback for nonverbatim quotes.
Case attempts append to `analysis_cache/analyses.jsonl`; successful results
reuse exact job/prompt/model matches. `analysis_cache/writer.json` additionally
binds the cache to the Messages endpoint hash and generation settings. Changed
writer settings require a separate report directory. Responses that end at the
token limit are rejected. Credentials and raw failure responses are not saved.
The completed leaderboard, metric decisions and trajectory files are read-only.

With classified tasks, track-analysis attempts are retained in the separate
`track_analysis_cache` next to the report, and final synthesis attempts use
`summary_analysis_cache`. Each cache binds its own generation settings, so the
larger synthesis limit does not invalidate cached cases or track analysis.
Changing the synthesis limit requires a new matching synthesis cache; it does
not change the scoring results. Reports without classified tasks retain the
original `analysis_cache` for both cases and synthesis.
The final synthesis receives the
validated track text plus its original statistical evidence, rather than treating
the first-stage text as an independent verdict. A missing or invalid track result
blocks synthesis. Offline exports never call the writer to fill a missing stage.
The track prompt is `prompts/zh/model_report_track_v1.md`. Its input contains all
models' per-track counts, decisive rates, ranks, task and opponent coverage, and
the LLM/routing split, using all scored battles. It groups the focus model by
exact wins and losses, then prioritizes broader task coverage when selecting
representative strengths and improvement areas. These aggregates do not support
claims about unprovided trajectories or the causes of an individual loss.
The synthesis must cite both the validated track analysis and the original track
statistics for its opening overview.

To view both pages through the existing exposed port, start the server with
both explicitly selected HTML files:

```bash
.venv/bin/python -u trajectory_viewer/leaderboard_server.py \
  --html arena/out/minicpm5_first300_20261015_v2_display_v1/leaderboard.html \
  --report-html arena/out/minicpm5_category_report_v1/report.html \
  --host 0.0.0.0 --port 37002
```

The leaderboard remains at the existing external URL; append `/report.html`
to its base URL for the analysis report. Stop an existing server on that port
before restarting it. Alternatively serve only `report.html` with `--html`
on a free exposed port. The server exposes only selected HTML files, not the
cache, JSON or credentials.

<a id="task-dimension-rankings-and-interpretation"></a>

### Task Dimension Rankings

The independent category report can also display the same task-dimension
rankings as the leaderboard.
Task dimensions and the sixteen loss-reason categories remain separate.
The dimension section, track representatives and model ability cards use the
shared `dimension_section.html` template. They are included on every export
with classified task data, including offline regeneration of a completed report.
Representatives and ability cards use all scored battles including timeout
routing and decisive win rates. Ability cards treat rates above 50% as strengths
and rates at or below 50% as improvement areas; undefined rates are excluded.
Create a new report version and import existing analysis results:

```bash
.venv/bin/python -u arena/export_category_report.py \
  --admission-out arena/out/minicpm5_first300_20261015_v2 \
  --out arena/out/minicpm5_dimensions_confirmed_r3_v1/report.html \
  --classification-tasks data/14_final/task_classification_review_20261014/confirmed_r3/tasks_137.jsonl \
  --reuse-analysis-cache arena/out/minicpm5_category_report_v1/analysis_cache
```

The original task catalog still comes from the admission spec. The new classified
catalog is only a validated reporting overlay. `--reuse-analysis-cache` copies
the old writer identity and append-only attempts once into the new output cache;
the source is read-only. Exact prompt/model matches are revalidated as before.
Omit `--run-analysis` to ensure missing old cases or synthesis cannot cause model
calls. The interactive dimension components are computed from existing scored
battles. With classified tasks, the report writer additionally analyzes those
statistics before synthesis; this does not alter any ranking or verdict.
Exit 3 means a required analysis or synthesis is pending. If the imported cache
contains only the earlier case analyses and synthesis, cases remain reusable,
but the new track analysis and the synthesis that consumes it must be generated.
Run the same command with `--run-analysis` to fill only missing stages. A fully
cached report can then be regenerated offline and exits 0.
The interactive dimension rankings default to judge-only results. Undefined
rates and one- or two-task sample limitations remain visible in the statistics.

Serve the completed new version through the same fixed routes:

```bash
.venv/bin/python -u trajectory_viewer/leaderboard_server.py \
  --html arena/out/minicpm5_dimensions_confirmed_r3_v1/leaderboard.html \
  --report-html arena/out/minicpm5_dimensions_confirmed_r3_v1/report.html \
  --host 0.0.0.0 --port 37002
```

Stop the old server on that port before starting this command. The existing
external root URL serves the leaderboard and `/report.html` serves the report.

For future admission runs, set `classification_tasks` in the `add_model.py`
spec (and optionally `classification_taxonomy`, defaulting to the adjacent
`taxonomy.json`). Its HTML stage and new category report both retain these
shared sections. The admission report uses an independent `report_analysis`
configuration, defaulting to `claude-opus-5-5`, the HTTPS Messages endpoint
above, and the `ARENA_JUDGE_API_KEY` credential variable. It never selects the
writer model from the judge configuration. See [ADD_MODEL.md](ADD_MODEL.md)
for all settings; the top-level `env_files` still loads credentials only for
live execution. `--run` fills missing analyses, while `--offline` uses caches.
The deprecated admission `case_limit` is ignored: coverage follows the configured
loss-reason categories rather than a fixed seven-case limit.

The report writes to `<admission-out>/model_report/report.html`, alongside its
JSON, source audit, `category_report_spec.json`, `category_case_plan.json` and
case `analysis_cache`. With classified tasks, the same directory also contains
`track_analysis_cache` and `summary_analysis_cache`. A standalone legacy report
spec still accepts optional classification fields, resolved relative to the
spec. Classification content is validated against the original `tasks`, and
its files are included in report provenance and overwrite protection. Existing
completed admission directories remain immutable; use the independent exporters
above to update their presentation.

### Legacy Automatic Report

This compatibility entry remains available for older reports. It is not used
by new `add_model.py` admission reports and does not use `report_analysis`.

From the repository root, run:

```bash
python3 arena/export_model_report.py \
  --spec arena/model_report_gemma26.json \
  --automatic --run-analysis \
  --focus-model gemma-4-26B-A4B-it \
  --out arena/out/direct7_first300_20260928/model_report_gemma26_auto/report.html
```

Automatic mode ignores the curated prose and cases. It selects from accepted
decisive battles with valid classified reasons, balancing wins/losses, covering
observed reason/behavior themes and different opponents, with one battle per
task. Stable battle IDs break ties. `--case-limit` defaults to 7 (maximum 20);
fewer eligible tasks produce fewer cases, never duplicates. Selection metadata
and candidate counts are retained in `report.json`. Selection is illustrative,
not a random sample or proof that the cases represent the whole model.

The selected cases include all captured task turns from both sides, workspace
diffs, existing behavior labels, original judge reasons, and tool excerpts. Tool
input/output excerpts are explicitly marked. Case prompts explicitly map original
judge A/B to model names and refuse instruction
following within trajectory data, require citations from both models, and
distinguish original judgments from observed evidence. The exporter checks
literal quote membership, not the semantic correctness of every conclusion.
No new verdict or behavior label is produced.

After the case analyses finish, one synthesis request produces the section
interpretations and core conclusions. Numeric tables and aggregate paragraphs
remain programmatic. Prompts are in `prompts/model_report_case_v1.md` and
`prompts/model_report_summary_v1.md`.

The writer reuses the judge model, endpoint environment-variable names, timeout,
retries and redaction from `config.json` (override with `--judge-config`). The
current configuration is `deepseek-v4.1-flash`. Credentials are read via the
existing ignored `arena/.env`, never copied into outputs. `--workers` defaults
to 4. `--max-input-chars` defaults to 180000 for a pair of trajectories; larger
packets stop with an error rather than silently truncating task evidence.

Results append to `analysis_cache/analyses.jsonl` beside the output (override
with `--analysis-cache`). Cache keys include job ID, full prompt hash and model.
Only structurally valid, quote-checked success is reusable. A run automatically
retries missing/failed analyses once at each stage. Re-running the same
command calls only missing/failed analyses; underlying metrics are not rerun.
After a nonverbatim quote error, retry feedback requests shorter literal quotes;
the actual retry prompt hash is recorded separately. The validation stays strict.
Request failures retain their status without exposing raw error/response data.
The recorded new-job count excludes HTTP retries inside the existing client.

Omitting `--run-analysis` makes no network requests: it prepares the prompt plan
and reuses any exact cache hits. Until all cases and synthesis are ready, output
is marked pending, case prose remains pending where absent, and exit code is 3.
Complete exports return 0; input/validation failures return 2. A complete report
can be regenerated offline with `--automatic` and the same cache.

For another model already present in the inputs, change `--focus-model` and the
output directory; there is no need to edit narrative strings. A genuinely new
participant first needs the existing trajectory, pairwise judging, BT fitting,
diagnostics and behavior/reason pipelines completed. This exporter does not
replace those upstream stages.

## Data source audit

`report.sources.json` counts rules versus LLM results for every model and the
whole pool. It matches the exact adopted metric evidence to its original
`plan.json` and successful `judgments.jsonl`, checking plan signature, battle
pool, evidence identity, prompt hash and result content. Duplicate attempts are
not counted as extra results. Legacy cache rows lacking a model field use the
model recorded in the matched historical plan; the audit states this limitation.

By default those files are located beside `behavior_metrics.json`; override
with `behavior_plan` and `behavior_judgments` in the spec. If either is absent,
the source audit is unavailable, not guessed from result text. A mismatched
audit source fails validation. Batch dates need not be identical.

The Gemma example inputs contain 2434 scoring battles (1806 LLM, 628 failure
routing); 315 correction records (98 rule, 217 LLM); 959 command-recovery task
records (406 rule, 553 LLM); 959 tool-hallucination task records (954 rule,
5 LLM); and 1459 adopted reason classifications (all LLM). Runtime diagnostics
cover 959 first runs and 143 retries and use status/error rules. These are
different units and must not be added as an independent sample count.

The exporter reuses the existing pool/roster validation, verifies the metrics'
run-manifest hash, checks loser attribution, matches full reasons to selected
first runs, and verifies selected case trajectory hashes, quotes and tool IDs.
Behavior judgments are consumed without changing their existing definitions.
All model rows retain the input BT values and confidence intervals.

Winning-battle reasons mean **opponents' defects in the focus model's wins**.
They are not a new set of positive capability labels. Programmatic decisions
are retained in battle counts but excluded from the substantive-reason
denominator. Both tie outcomes remain visible. Case studies are explanatory
selections and do not estimate population defect rates.

The report includes a new-model label, ranking and CI plot, opponent results,
all-model behavior comparisons, loss/win reason views, verified trajectory
excerpts, and paginated battle filtering. The complete first-300-second scope
is 137 tasks, while a model's accepted battles may cover fewer tasks.

Validation:

```bash
python3 -m unittest discover -s arena/tests -p 'test_model_report.py' -v
python3 -m unittest discover -s arena/tests -p 'test_model_report_automation.py' -v
python3 -m unittest discover -s arena/tests -p 'test_export_html.py' -v
```
