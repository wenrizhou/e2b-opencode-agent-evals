# Agent Arena priorities and deferred requirements

Decision date: 2026-09-20. This records the user's current priorities and the
accepted harness proposal; it does not claim that proposal is implemented.

Latest correction: the user confirms two model deployments and their trajectories
are already complete. Do not ask for those deployments or regenerate trajectories
as a prerequisite. The user also instructed that all 138 rubrics be treated as
human-reviewed; the local dataset records this confirmation. The first real
three-task judging-to-leaderboard validation is complete. The harness refactor
remains deferred.

## Current priority: one real end-to-end Arena run

Keep the existing OpenCode pipeline and complete the path from real model runs
to judged battles and a Bradley-Terry leaderboard. Harness replacement is
deferred and must not become a prerequisite for this milestone.

The separate contestant list is `models.agent4.json`:

- `Qwen/Qwen3.6-35B-A3B`
- `Qwen/Qwen3.5-35B-A3B`
- `google/gemma-4-26B-A4B-it`
- `inclusionAI/Ling-3.0-tiny`

Preserve the original `models.json`. Reuse the existing host-side e2b credentials.
The user plans to self-deploy the contestant models. Determine their actual
connection details after deployment; do not require a third-party model service.
Self-hosting still requires a working connection from the harness to inference.
The current OpenCode generator requires endpoint/model configuration, the relay
settings documented in GENERATION.md, and a digest-pinned image for live runs.
Do not claim that the e2b management key supplies model inference access.

## Verified repository snapshot

- `gen_trajectories.py`, `render_trajectory.py`, and `run_arena.py` exist.
- Earlier work recorded 17 generator tests and 36 sandbox tests passing; this
  was historical evidence. The latest verification passed all 32 Arena tests,
  including 15 exporter tests and those 17 generator tests. The live trial reused
  existing trajectories; no new sandbox evaluation or batch generation was run.
- The vendored engine suite passed 17 tests; its dotenv working-directory test
  fails identically in the unmodified text-Arena original. See LEADERBOARD.md.
- `build_leaderboard.py` is implemented; see LEADERBOARD.md. `smoke_models.py`
  remains optional and is not implemented.
- The Qwen3.6/DeepSeek trial completed three unique judged battles on three
  shared tasks and exported its provisional leaderboard. DeepSeek won all three.
  Raw BT scores are retained, but one-sided results have no finite unregularized
  BT estimate: uncertainty intervals are unavailable and listing is blocked.
  All six input trajectories and the original battle archives remained unchanged.
  See [validation report](out/qwen_deepseek_validation_20260920T061548Z/validation.md).
- The rubric dataset has 138 tasks, now marked `review_status: reviewed` on the
  user's instruction, with review confirmation provenance and unchanged content.
- IDs in `models.agent4.json` are unset, but that is not evidence that deployments
  are missing: the user confirms two deployments and their trajectories exist.
- `arena/out/trajectories` contains three Qwen3.6 success records and one gemma
  failure plus a retry success record. These are historical manual runs, not a
  completed managed four-model batch; this directory is not an exhaustive account
  of the user's available trajectories.
- The judge model is `gemini-3.1-pro-preview`; `judge.prompt_sha256` is unset.
- Old configuration still says 7,200 target battles and 480 votes per model.
  Four models and 138 tasks allow at most 828 unique unordered pair/task battles
  and 414 appearances per model. The runner already caps the battle count and
  prevents duplicate combinations. The 480-vote setting is a legacy target, not
  an enforced runner check; reconcile it before implementing publication checks.
  The engine has separate listing gates. Do not lower statistical requirements
  merely to make a small trial qualify for publication.

## Next steps

1. Review real judge reasons before freezing the formal prompt. In task
   `tooluse_project_task_planning_tracking_multiturn_060_zh`, the judge treated
   Qwen's lack of files as task failure, although the user asks for explanations
   and the rubric does not explicitly require file delivery. Preserve the trial
   verdict; resolve the judging rule before using a new formal pool. Rubric review
   itself is resolved by the user's confirmation.
2. Fix and record comparable experiment conditions, including transport, image
   digest, harness, prompts, tools, user simulator and common context window.
   The trial has different transports and no recorded image digest, so it cannot
   establish formal model comparability. Record the four-model battle targets.
3. Expand to all four models and 138 tasks (552 trajectories), then judge and
   export a leaderboard with its experimental conditions and statistical limits.
   Reuse existing trajectories when their provenance matches the experiment.
   Live managed batch generation has not been established by this trial.

`smoke_models.py` is optional automation: existing full smoke checks can perform
the initial model qualification. Do not let that script block the first trial.

## Deferred: replaceable harness support

The user accepted the following design and backward-compatibility requirements:

- Keep batching, concurrency, resume and archives in the common scheduler.
- Introduce harness adapters for readiness checks, runner invocation and output
  normalization. Wrap the existing OpenCode runner first.
- Select a harness profile containing its adapter, image digest and settings.
  A digest is fixed within an experiment, not across all future experiments.
- Share e2b provisioning and network checks without requiring OpenCode in other
  harness images. Keep credentials, redaction and network-isolation checks intact.
- Retain the current trajectory consumer contract and add generic harness
  provenance. Preserve the judge view of assistant replies and workspace changes.
- Record experiment fingerprints; reject incompatible resume and accidental
  mixed-condition ranking. Cross-harness comparisons are model-plus-harness
  system comparisons and must be labeled accordingly.
- Old commands should default to OpenCode. Historical trajectories remain usable
  through a compatibility path; missing provenance must not be invented or
  silently treated as proof of comparability with a new experiment.
- Validate in an isolated working directory while the existing pipeline remains
  available. Require offline regressions and a small live smoke before switching
  the routine workflow; do not require full regeneration of historical data.

Planned implementation files: `arena/harnesses/{__init__,base,opencode}.py`,
`arena/harnesses/opencode.json`, `arena/experiment.py`, and
`sandbox-image/e2b_runtime.py`. Adapt the generator, Arena input checks, existing
sandbox entry points, tests and documentation. A fake second adapter should
prove replacement works. Add a real second adapter, runner and image definition
only when the next harness is chosen. The detailed file plan is provisional;
the current milestone does not authorize starting this deferred refactor.
