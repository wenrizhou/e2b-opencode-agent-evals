# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Multi-turn agent evaluation framework for benchmarking LLMs on Chinese-language personal-life and education tasks. Core principle: **"swap only the brain"** — freeze the harness, tools, sandbox image, and prompt; vary only the model endpoint. Results are collected as structured trajectories and reviewed via a side-by-side comparison UI.

The agent harness is **OpenCode 1.18.16** (open-source, model-agnostic CLI agent) running inside **Tencent Cloud e2b sandboxes**. The sandbox image digest (`sha256:f800c8...`) is the version identifier — fair comparisons require identical digests.

## Architecture (Three Layers)

- **Control plane (host):** Scheduler (`sandbox-image/run_task_eval.py`), user simulator (frozen LLM driving multi-turn conversations), model gateway (single OpenAI-compatible endpoint routing to internal/external models). API keys never enter the sandbox.
- **Execution plane (e2b sandbox):** Custom Docker image with OpenCode + Python tool stack + ripgrep + LibreOffice. Fully air-gapped at runtime — all dependencies frozen at build. Only `EVAL_LLM_BASE_URL` and `EVAL_LLM_API_KEY` injected at runtime.
- **Model plane:** Any OpenAI-compatible endpoint. Swap models by changing `base_url` + `model` — no image rebuild needed (`opencode_runtime_config.py` patches config at runtime).

Key design constraint in `sandbox-image/opencode.json`: `tool_call: true` must be explicit (without it OpenCode silently degrades to pure chat). LSP disabled (tasks are writing/analysis, not code editing). Context limit set to smallest common window across evaluated models.

## Common Commands

### Task data generation
```bash
python3 scripts/extract_scene_samples.py          # Extract 5 samples per scene category → data/01_scene_samples/
python3 scripts/extract_simple_harness_tasks.py    # 10 multi-turn tasks (en/zh/funcdex) → data/02_simple_harness/
python3 scripts/build_workspace_harness_tasks_zh.py # 10 file-workspace Chinese tasks → data/03_workspace_tasks/
```

### Sandbox image (requires Docker + TCR credentials)
```bash
cd sandbox-image
./build_and_push.sh 0.1.0                 # Build linux/amd64, offline self-check, push to TCR
SMOKE_LEVEL=full python create_eval_sandbox.py  # 4-level smoke test (env → sandbox → startup → tool call)
```

### Running evaluations
```bash
cd sandbox-image
python run_task_eval.py --tasks ../data/05_sidecar_multiturn/tasks.jsonl --limit 1  # Multi-turn eval
python run_single_turn_eval.py --tasks ../data/07_single_turn/tasks.jsonl            # Single-turn eval
```

### Scoring pipeline
```bash
cd scoring
# Tool-task mode (binary assertions)
python3 batch_run.py --models mock,weak-mock --trials 3
python3 normalize.py <trajectory.json> -o data/transcripts/sample.transcript.v1.json
python3 build_pack_coldstart.py
python3 render.py --pack data/annotation_tasks/pack_coldstart_v1.annotation_task.public.jsonl --port 8765
python3 judge.py --pack ... --llm --out data/results/llm_judge.jsonl
python3 analyze.py --human ... --machine ... -o ...

# Text multi-turn mode (per-item rubrics)
python3 taskbank_import.py --only-complete
python3 run_multiturn.py --workers 4 --out data/text_runs/run_v1
python3 rubric_gen.py --workers 4 --out data/rubrics
python3 pack_text.py
```

### Rubric generation (standalone)
```bash
python scripts/generate_task_rubrics.py --tasks data/05_sidecar_multiturn/tasks.jsonl
```

### Trajectory comparison viewer
```bash
cd trajectory_viewer
python3 server.py --data /path/run-a/trajectory.json /path/run-b/trajectory.json --port 8765
python3 -m unittest discover -s tests -v
```

## Key Files & Directories

| Path | Role |
|---|---|
| `sandbox-image/Dockerfile` | Eval sandbox image definition (OpenCode + tools) |
| `sandbox-image/opencode.json` | Harness config baked into image (model, tools, permissions) |
| `sandbox-image/run_task_eval.py` | Main multi-turn eval driver (~1100 lines) |
| `sandbox-image/opencode_runtime_config.py` | Runtime model switching without image rebuild |
| `sandbox-image/e2b_model_relay.py` | Control-channel relay when sandbox can't reach model gateway |
| `scoring/graders.py` | Outcome gates + programmatic assertions |
| `scoring/normalize.py` | Converts OpenCode traces to `transcript.v1` schema |
| `scoring/judge.py` | Rule baseline + LLM judge |
| `scoring/analyze.py` | Inter-rater agreement analysis |
| `scoring/render.py` | Offline annotation UI (port 8765) |
| `scripts/rubric_generation_prompt_zh.txt` | System prompt for LLM-drafted per-turn rubrics (12 dimensions) |
| `trajectory_viewer/server.py` | Dual-trajectory comparison + rubric annotation HTTP server |
| `scripts/` | Data preprocessing (filter, dedup, label, extract from raw corpus) |

## Task Data Pipeline

All of `data/` is gitignored. Layout documented in `data/README.md`:

| Stage | Content |
|---|---|
| `01_scene_samples` | 105 raw labeled conversations (5 per 21 scene categories) |
| `02_simple_harness` | 10 multi-turn tasks, 3 variants per task |
| `03_workspace_tasks` | 10 file-workspace tasks with inline file content |
| `04_office_mix` | 12 funcdex + 10 workspace combined |
| `05_sidecar_multiturn` | 29 tasks with binary attachments (PDF, DOCX) |
| `07_single_turn` | 19 single-turn coding/content tasks |

Tracked task fixtures live in `fixtures/`: `funcdex_sandbox_tasks_zh.jsonl`, `funcdex_5_opencode_startup_failed_sandbox_tasks_zh.jsonl`, and `题库扩充-文本agent多轮体感评测202608.xlsx`.

## Configuration

- `.env` — Tencent Cloud e2b credentials. `E2B_VALIDATE_API_KEY=false` required (Tencent uses `ark_` prefix keys the upstream SDK rejects).
- `sandbox-image/.env` — Sandbox-specific: `EVAL_LLM_BASE_URL`, `EVAL_LLM_API_KEY`, `EVAL_LLM_MODEL`.
- `.githooks/pre-commit` — Credential scanner (blocks API keys, private keys, tokens in staged files). Register with `git config core.hooksPath .githooks`.

## Key Constraints

- OpenCode `tool_call: true` is **mandatory** — without it the agent silently becomes pure-chat.
- Sandbox is air-gapped at runtime — `OPENCODE_DISABLE_MODELS_FETCH=1` prevents outbound calls to models.dev.
- Fairness contract: same sandbox image digest, same prompt, same tools for all models being compared.
- Annotation results in viewer are appended (never overwritten); re-confirmations increment `revision` field.
- Offline search and mock MCP (calendar/todo/email/filing) are **not yet implemented** — `opencode.json` has `mcp: {}`.