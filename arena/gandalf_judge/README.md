# Arena reactive judge

This is an independent Arena judging protocol adapted from Gandalf the Grader.
The existing `run_arena.py` and `rejudge_pairs.py` flows remain unchanged.

One job is one frozen battle and one rubric turn.  The host reconstructs
both sides of the selected turn into:

```text
<judge workspace>/agent_a/previous/  # turn start, including this turn's attachments
<judge workspace>/agent_a/current/   # turn end
<judge workspace>/agent_b/previous/
<judge workspace>/agent_b/current/
```

A trajectory's `turn_logs[].workspace_diff` is only a path index produced by
SHA-256 comparison in `sandbox-image/run_task_eval.py`.  The materializer
verifies the recorded snapshots, restores the previous state plus current-turn
attachments, and computes a second hash diff from the copied directories.  If a
historical state cannot be recovered it is marked unavailable rather than
represented by a misleading empty directory.

The OpenHands judge receives only the current question, current rubric
questions, current A/B answers, both diff descriptions, and these paths.  It
uses its terminal and file-editor tools to inspect files as needed, then writes
a strict JSON verdict.  The original trajectory directory is never exposed to
the judge and judge-created files are discarded unless `--keep-workspaces` is
requested.

## Dry-run

Dry-run performs snapshot copying, hash verification, prompt rendering, and
schema/job preflight without calling an LLM:

```bash
python arena/run_gandalf_judge.py \
  --models ModelA,ModelB \
  --trajectory-dir ModelA=arena/out/trajectories/ModelA \
  --trajectory-dir ModelB=arena/out/trajectories/ModelB \
  --tasks data/14_final/tasks_with_rubrics.jsonl \
  --project-root . \
  --out arena/out/gandalf_judges/pilot \
  --model deepseek-v4.1-flash
```

Existing frozen pair rows can also be supplied through `--pairs`.  A row may
contain `trajectory_a` and `trajectory_b`, or `run_choice.a/b.relative_path`.

## Live mode

Live mode requires a build-time judge image with Python 3.12+, `tmux`,
`openhands-sdk`, and `openhands-tools`.  The runner maps the configured Arena
credential to `LLM_API_KEY` inside the worker subprocess and never writes it to
the output directory:

The direct Python dependencies are pinned in
[`requirements.txt`](requirements.txt).  Build the image from that file (and
the Gandalf project's lock file for transitive packages); do not install them
while an evaluation is running.

```bash
python arena/run_gandalf_judge.py ... \
  --execute --workers 4 --timeout 300 \
  --api-key-env ARENA_JUDGE_API_KEY \
  --base-url-env ARENA_JUDGE_BASE_URL
```

The worker is intentionally optional in the repository's lightweight Arena
environment.  A missing OpenHands dependency is recorded as an infrastructure
error; it is never converted to a rubric `否` judgment.

### Use LiteLLM's bundled model metadata

To skip the import-time remote model price/context-map fetch and its background
retry thread, set this before launching the existing runner:

```bash
export LITELLM_LOCAL_MODEL_COST_MAP=true
```

The runner forwards this variable through its restricted worker environment, so
it takes effect before OpenHands imports LiteLLM.  No installed package changes
are needed.  This setting only disables that metadata fetch; judge model API
requests still use the configured endpoint.

New live turn results and input manifests record the selected policy under
`worker_runtime.litellm_model_cost_map`.  Unset or non-`true` values retain the
upstream remote-with-local-fallback behavior.  Bundled metadata may differ in
prices and context limits from the remote map; keep the choice fixed for an
experiment.  Resuming retains successful cached turns and their original
metadata, so a resumed output can contain results from both policies.  This
setting is not included in the prompt or frozen-input fingerprint.

An already running runner must be restarted to receive a new environment
setting.  This bypasses the remote-map retry path; it does not establish that
all import failures or worker timeouts have been resolved.

### Terminal lifecycle and worker time limits

The worker explicitly calls `conversation.close()` in `finally`, including
when `send_message()` or `run()` raises.  Its SIGTERM handler also unwinds that
block.  A close error is logged without replacing the original model/tool
error; the runner provides a second cleanup layer.

Every live **attempt**, including retries, receives a new private
`TMUX_TMPDIR` under a short `/tmp/agj_*` directory.  OpenHands' generated tmux
sockets live there.  After the worker exits, the runner checks only that
directory and issues `tmux -S <exact socket> kill-server` for remaining servers.
This reclaims daemonized tmux servers even after a worker crash or SIGKILL;
process-group termination alone would not do that.  Other judges' sockets and
ordinary user terminals are outside the cleanup scope.  `--keep-workspaces`
preserves evidence files, not running tmux sessions.

`--timeout` still limits the worker's judging time.  Once reached, the runner
sends SIGTERM to the worker's process group and allows 5 seconds for graceful
exit, then uses SIGKILL if needed.  Terminal cleanup follows, so the actual
wall-clock duration can exceed `--timeout`.  A timed-out attempt remains an
infrastructure error even if it writes a verdict during the grace period.
Captured output from the timed-out attempt is retained in the redacted trace.
Retries clear the preceding attempt's verdict and worker metadata before
launching another worker.

SIGINT (Ctrl-C) and SIGTERM to the runner stop scheduling pending jobs and
request cleanup of active workers.  Per-turn results remain available for
resume; batch summary files are refreshed after a completed run.  SIGKILL of
the runner, a host crash, or a destroyed container cannot execute this cleanup.
Historical orphan servers are not automatically killed by the new policy.

New input manifests and live results record
`worker_runtime.resource_cleanup=conversation_close_and_private_tmux_v1` and
`worker_runtime.terminate_grace_seconds=5`.  Results contain per-attempt
`worker_cleanup` diagnostics, with matching `resource_cleanup` entries in
traces.  If cleanup fails, that job is marked
as an infrastructure error without further retries; its private socket
directory is retained for inspection instead of removing a live server's
address.

This changes resource management without changing the judge prompt, rubric,
tools, model, frozen-input fingerprint or battle aggregation.  Successful
cached turns remain reusable and retain their original runtime metadata, so a
resumed run can contain both cleanup policies.  The policy does not free PTYs
already held by historical orphans; those require separate, scoped cleanup
before restarting a resource-exhausted batch.  No installed packages are
modified by this mechanism.

Outputs are isolated from old Arena results:

```text
run_manifest.json       protocol, prompt and workspace policy hashes
jobs/<uid>/turn_*.      prompt, input manifest, trace and result
turn_results.jsonl      one row per battle turn
battle_results.jsonl    deterministic whole-battle aggregation
coverage.json           success/error/review counts
```
