# AGENTS.md

Repository-wide guidance for coding agents, adapted from `CLAUDE.md`.

## Project Overview

This repository evaluates LLM agents on Chinese-language personal-life and
education tasks. OpenCode runs inside Tencent Cloud e2b sandboxes. The host
coordinates evaluations, a frozen user simulator, and model access. Results are
stored as structured trajectories for scoring and side-by-side review.

The central principle is "swap only the brain": compare models under the same
evaluation conditions.

## Core Constraints

### Evaluation Comparability

- Within a comparison, keep the sandbox image digest, harness, prompts, tools,
  user simulator, and common context limit fixed. Use the smallest supported
  context window across the compared models.
- Treat changes to those conditions as experiment changes. Record them and
  explain their impact on comparability with existing results.
- Switch model endpoints and model IDs through the existing runtime configuration
  in `sandbox-image/opencode_runtime_config.py`; a model switch alone should not
  require rebuilding the image.
- OpenCode model configuration must explicitly retain `tool_call: true`.
  Otherwise, OpenCode can silently fall back to pure chat.
- Preserve the existing disabled LSP and tool/permission configuration unless
  the task calls for changing the harness. Such changes affect comparability.
- Check the actual tool configuration before relying on capabilities. The current
  `sandbox-image/opencode.json` has `mcp: {}`; offline search and mock MCP services
  are not available merely because a task or design document mentions them.

### Trajectory Generation Entry Points

- Use `arena/gen_trajectories.py` for trajectory batch generation. Use
  `arena/add_model.py` when the user requests the broader model admission workflow;
  a request to generate trajectories alone does not authorize scoring or reports.
  Keep `sandbox-image/run_task_eval.py` as the existing task runner, including for
  focused single-task validation.
- Start new models, deployments, and batches through existing configuration,
  runtime environment variables, and CLI arguments. Select the connection mode
  explicitly and use a new output directory when requested.
- Do not create, copy, or reuse separate batch launchers such as
  `launch_formal137.py`, per-batch Python or shell launch scripts, or custom
  scheduling wrappers. This applies inside ignored results directories as well.
  A new model, job ID, or output directory is not a reason to add another entry
  point. Historical launch scripts are experiment records, not the default
  generation workflow. Only create a separate entry point if the user explicitly
  requests one.
- Preserve preflight checks, experiment manifests, credential redaction, logs,
  and existing resume and timeout retry behavior through the existing workflow.
  If a needed capability is missing, extend the existing entry point with the
  relevant validation instead of implementing another launcher.

### Sandbox Dependencies and Network

- Before starting sandbox smoke tests or trajectory generation on this host,
  explicitly clear all proxy variants in the launching shell:
  `export http_proxy= https_proxy= HTTP_PROXY= HTTPS_PROXY= ALL_PROXY= all_proxy=`.
  Use empty values rather than `unset`, so dotenv cannot restore stale proxies.
  Use `E2B_DEDICATED_LINE=1` for the Beijing internal sandbox control endpoint;
  this combination resolved the observed `tls handshake eof` connection failure.
- Freeze dependencies at image build time. Do not introduce runtime dependency
  downloads or automatic updates. Preserve `OPENCODE_DISABLE_MODELS_FETCH=1`.
- Verify network isolation rather than assuming that a sandbox creation flag
  enforces it. Preserve the network probe and report its result: the current
  smoke test documents that the platform may not enforce outbound restrictions.
- For runs requiring strict isolation, use the existing
  `REQUIRE_NETWORK_ISOLATION=1` smoke-test setting and treat a failed isolation
  check as an unmet evaluation prerequisite.

### Credentials and Generated Data

- Keep cloud management credentials on the host. Model credentials depend on the
  connection mode: direct mode injects `EVAL_LLM_API_KEY`; relay mode uses a local
  placeholder in the sandbox and keeps the upstream model credential on the host.
- Never commit real credentials or expose them in logs, trajectories, or failure
  diagnostics. Preserve the existing redaction and credential-scanning mechanisms.
- Local credentials belong in ignored environment files. For Tencent Cloud e2b,
  preserve the documented `E2B_VALIDATE_API_KEY=false` compatibility setting.
- Preserve `.githooks/pre-commit`. It can be registered with
  `git config core.hooksPath .githooks`; it scans staged files for credentials.
- Respect `.gitignore` for root `data/`, generated evaluation outputs, and local
  credentials. Do not force-add these files as part of routine code changes.
  Existing tracked task fixtures are separate from ignored generated datasets.

### Annotation History

- Persist viewer annotations by appending records, never by overwriting previous
  annotations. Reconfirmation must increment `revision` and preserve history.
- Retain the existing validation and persistence behavior in
  `trajectory_viewer/annotation_store.py` when changing the review workflow.

## Key Entry Points

| Area | Files and documentation |
|---|---|
| Sandbox image and harness | `sandbox-image/Dockerfile`, `sandbox-image/opencode.json`, `sandbox-image/README.md` |
| Direct model access and launch runbook | `sandbox-image/DIRECT_MODEL_RUNBOOK.md` (verified job expose workflow, proxy/TLS troubleshooting, and experiment settings) |
| Trajectory batch generation and model admission | `arena/gen_trajectories.py`, `arena/add_model.py`, `arena/ADD_MODEL.md` |
| Evaluation scheduling | `sandbox-image/run_task_eval.py`, `sandbox-image/run_single_turn_eval.py` |
| Model configuration and relay | `sandbox-image/opencode_runtime_config.py`, `sandbox-image/e2b_model_relay.py` |
| Scoring and normalization | `scoring/README.md`, `scoring/graders.py`, `scoring/normalize.py`, `scoring/judge.py` |
| Rubric generation | `scripts/generate_task_rubrics.py`, `scripts/rubric_generation_prompt_zh.txt` |
| Trajectory review and annotations | `trajectory_viewer/README.md`, `trajectory_viewer/server.py`, `trajectory_viewer/annotation_store.py` |
| Task generation | `scripts/extract_scene_samples.py`, `scripts/extract_simple_harness_tasks.py`, `scripts/build_workspace_harness_tasks_zh.py` |

Read the relevant module documentation before changing its workflow. Resolve
versions, image digests, and task counts from current configuration or run data
instead of treating documentation examples as permanent constraints.

## Leaderboard And Report Scope

- Confirm with the user before adding new leaderboard or report sections,
  generated analysis, or other user-facing content beyond the requested scope.
- Do not restore the removed all-dimension focus summary or dimension prose
  analysis without explicit user approval.

## Validation Requirements

- Changes to evaluation scheduling, runtime model configuration, credential
  redaction, or annotation persistence should run the relevant existing tests.
  Add focused regression coverage when behavior changes warrant it.
- From the repository root, the viewer suite is:
  `python3 -m unittest discover -s trajectory_viewer/tests -v`.
- Sandbox tests live in `sandbox-image/test_*.py`. Select the tests relevant to
  the change, for example:
  `python3 -m unittest discover -s sandbox-image -p 'test_opencode_runtime_config.py' -v`.
- For sandbox integration validation, follow `sandbox-image/README.md` and its
  `SMOKE_LEVEL=full` workflow. Live smoke tests require e2b and model credentials;
  image builds and pushes also require Docker and registry credentials.
- Report checks performed, any checks not run, and whether changes affect
  comparison with previous evaluation results. Documentation-only edits need
  content and reference checks rather than live evaluations.
