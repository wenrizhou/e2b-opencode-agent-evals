# Fixed-Pair Rejudging

`rejudge_pairs.py` evaluates a frozen extraction with a different judge. It does
not generate trajectories, schedule pairs, submit results to an Arena session,
fit rankings, calculate follow-up metrics, or generate reports.

## Inputs and Sampling

The extraction directory must contain `manifest.json`, `pairs.jsonl`,
`tasks_with_rubrics.jsonl`, copied trajectories and dependencies, and the frozen
configuration, template, and per-pair prompt checksums in `reference/`.

Every file covered by the manifest is verified before use. Every complete prompt
must match its frozen checksum. Pairs retain their UID and A/B order. References
to artifacts and snapshots resolve against the extraction directory; stale
absolute source paths are not used. Human and previous judge labels are not
included in requests.

Requests use the same format as the original judge: `/chat/completions`, a single
user message, and `temperature: 0`. No system message, `top_p`, seed, token limit,
or reasoning setting is added. The new endpoint must accept these settings and
the full frozen prompts.

## Usage

From the repository root, run an offline preflight first:

```bash
python3 arena/rejudge_pairs.py \
  --dataset data/human_eval_78_rejudge_20261028 \
  --out arena/out/human78_rejudge_gpt_6_astra_20261028 \
  --judge-model gpt-6-astra
```

The default sends no requests and does not require credentials. For a live run,
the tool reads `ARENA_JUDGE_BASE_URL` and `ARENA_JUDGE_API_KEY` from the environment
or ignored `arena/.env`. Existing environment values take precedence. Override
the variable names with `--base-url-env` and `--api-key-env`, or the environment
file with `--env-file`. Never pass a credential value as a command argument.

Validate the first three fixed pairs:

```bash
python3 arena/rejudge_pairs.py \
  --dataset data/human_eval_78_rejudge_20261028 \
  --out arena/out/human78_rejudge_gpt_6_astra_20261028 \
  --judge-model gpt-6-astra --execute --limit 3 --workers 1 --max-retries 0
```

Then resume all pairs using the same output directory:

```bash
python3 arena/rejudge_pairs.py \
  --dataset data/human_eval_78_rejudge_20261028 \
  --out arena/out/human78_rejudge_gpt_6_astra_20261028 \
  --judge-model gpt-6-astra --execute --workers 4
```

`--limit N` selects the first N pairs in the frozen order, including cached
successes. Removing the limit processes the remaining pairs. Successful results
are never requested again. Failed results remain pending and can be retried on
resume. A changed dataset, judge model, or endpoint requires a new output
directory. Concurrent processes cannot use the same output directory.

## Outputs

- `preflight.json` and `judge_payloads/<uid>.json`: frozen prompt verification
  and full inputs, without previous judgments.
- `run_manifest.json`: dataset, judge, endpoint fingerprint, and sampling identity.
- `attempts/<uid>/<attempt>.json`: append-only attempts, elapsed time, sanitized
  responses or diagnostics. No credential or authorization header is archived.
- `results/<uid>.json`: one accepted judgment per pair, including result, reason,
  raw judge text, usage, input fingerprints, and original pair identity.
- `battles.jsonl`: accepted results in the original fixed order.
- `coverage.json`: total, completed count, and remaining UIDs.

Responses with invalid four-way results, missing reasons, or explicit truncation
are failures. `--max-retries` counts retries after the initial request and defaults
to one; `--timeout` defaults to 300 seconds. Each attempt is persisted before the
next retry. A limited validation run can succeed while coverage remains partial;
the final run is complete only when `coverage.json` reports `complete: true`.

Changing the judge is a new evaluation condition. Preserve the original results
and keep the new judgments in their separate directory.

## Per-Rubric Prompt

Use `--rubric-prompt-template` to explicitly run a new prompt experiment on the
same frozen pairs. The original package files and original complete-prompt
checksums are still verified first. Only the template changes; task criteria,
trajectory rendering, A/B order, connection settings, and temperature remain the
same. The new template and every rendered prompt are archived in the new output
directory. Do not edit the frozen package or reuse an old output directory.

```bash
python3 arena/rejudge_pairs.py \
  --dataset data/human_eval_78_rejudge_20261028 \
  --out arena/out/human78_rejudge_deepseek_v4_1_flash_rubric_v2_20261029 \
  --judge-model deepseek-v4.1-flash \
  --rubric-prompt-template arena/prompts/judge_traj_pair_v2_rubric_verdicts.md
```

Add `--execute` for live requests. A limited check can use `--limit 3 --workers 1`;
then omit the limit to resume the same output with `--workers 4`.

This mode requires a plain JSON object matching the new template, without code
fences, duplicate JSON keys, or extra fields. Every expected turn and rubric must
appear exactly once in order, with A/B judgments and nonempty evidence. It rejects
the removed `question` and intermediate assessment fields. Structured
`rubric_judgments`, `evidence_sufficient`, and `confidence` are saved alongside the
raw response, final outcome, and reason. The actual response model is also saved
when supplied by the endpoint. Resume validates the structured cache again.
Natural-language evidence and the semantic accuracy of reason references still
require content review; structural validation does not prove judgment quality.

Evidence-insufficient responses must follow the template's provisional four-way
fallback. They are marked `review_required: true` and separately listed in
`coverage.json` as `review_required_uids`; `evidence_sufficient_count` counts only
supported conclusions. They remain in the raw battle archive as review records,
not confirmed poor-quality judgments. This entry point does not compute
agreement, submit battles, or produce a leaderboard.
