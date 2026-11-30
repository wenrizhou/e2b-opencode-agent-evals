"""Offline batch scheduling tests; no e2b or model requests are made."""

import importlib
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


ARENA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ARENA))
SCRIPT = ARENA / "gen_trajectories.py"
FAKE_RUNNER = Path(__file__).parent / "fixtures" / "fake_task_runner.py"


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "batch trajectory generator is not implemented")
        self.gen = importlib.import_module("gen_trajectories")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tasks = self.root / "tasks.jsonl"
        self.tasks.write_text("\n".join(json.dumps({
            "schema_version": "sandbox_task.v1", "task_id": task,
            "turns": [{"idx": 1, "user_message": "Create result.txt"}],
            "workspace_files": [],
        }) for task in ("task-1", "task-2")))
        self.models = self.root / "models.json"
        self.set_models([("Alpha", "api/alpha"), ("Beta", "api/beta")])
        self.out = self.root / "out"
        self.events = self.root / "events.jsonl"
        self.env = dict(os.environ, EVAL_LLM_BASE_URL="https://example.invalid/v1",
                        EVAL_LLM_API_KEY="dummy-test-secret-never-log-this", E2B_API_KEY="dummy-cloud-test-secret",
                        EVAL_IMAGE="registry/image@sha256:" + "a" * 64,
                        GEN_TEST_EVENTS=str(self.events), KEEP_SANDBOX="1", E2B_MODEL_RELAY="0")
        self.addCleanup(patch.stopall)
        patch.object(self.gen, "RUNNER", FAKE_RUNNER).start()
        self.original_preflight = self.gen.run_preflight
        patch.object(self.gen, "run_preflight", return_value="offline network probe fixture\n").start()

    def set_models(self, pairs):
        self.models.write_text(json.dumps({"models": [
            {"name": name, "gateway_model_id": model_id, "extra_body": None}
            for name, model_id in pairs
        ]}))

    def plan(self, *extra):
        args = self.gen.parse_args([
            "--models-file", str(self.models), "--tasks", str(self.tasks),
            "--out", str(self.out), "--python", sys.executable,
            "--concurrency", "2", "--per-model-concurrency", "1", *extra,
        ])
        return self.gen.build_plan(args)

    def event_rows(self):
        if not self.events.exists():
            return []
        return [json.loads(line) for line in self.events.read_text().splitlines()]

    def test_dry_run_needs_neither_credentials_nor_gateway_ids(self):
        self.set_models([("Alpha", None), ("Beta", None)])
        result = subprocess.run([
            sys.executable, str(SCRIPT), "--models-file", str(self.models),
            "--tasks", str(self.tasks), "--out", str(self.out), "--dry-run",
        ], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("4", result.stdout)
        self.assertIn("Alpha", result.stdout)
        self.assertFalse(self.out.exists())

    def test_unconfigured_model_fails_before_any_job_or_output(self):
        self.set_models([("Alpha", None)])
        with self.assertRaisesRegex(ValueError, "gateway_model_id"):
            self.gen.execute(self.plan(), self.env)
        self.assertFalse(self.out.exists())
        self.assertEqual(self.event_rows(), [])

    def test_invalid_names_duplicates_and_unsupported_options_are_rejected(self):
        for pairs in ([('../outside', 'a')], [('Alpha', 'a'), ('Alpha', 'b')]):
            with self.subTest(pairs=pairs):
                self.set_models(pairs)
                with self.assertRaises(ValueError):
                    self.plan()
        self.models.write_text(json.dumps({"models": [
            {"name": "Alpha", "gateway_model_id": "a", "extra_body": {"enable_thinking": True}}
        ]}))
        with self.assertRaisesRegex(ValueError, "extra_body"):
            self.plan()

    def test_request_parameter_modes_are_isolated_in_parallel_subprocesses(self):
        expected = {
            "NoThink": {"chat_template_kwargs": {"enable_thinking": False}},
            "Think": {"chat_template_kwargs": {"enable_thinking": True}},
            "XHigh": {"reasoning_effort": "xhigh"},
            "Default": {},
        }
        self.models.write_text(json.dumps({"models": [
            {"name": name, "gateway_model_id": "api/" + name, "extra_body": body}
            for name, body in expected.items()
        ]}))
        parent = dict(self.env, EVAL_LLM_EXTRA_BODY='{"chat_template_kwargs":{"enable_thinking":true}}',
                      EVAL_LLM_REQUIRE_REQUEST_PARAMS="1")
        rows = self.gen.execute(self.plan("--concurrency", "3", "--limit", "1"), parent)
        self.assertEqual({row["status"] for row in rows}, {"completed"})
        for event in self.event_rows():
            self.assertEqual(event["extra_body"], expected[event["model"].split("/")[-1]])
            self.assertFalse(event["require_params"])
        for name, body in expected.items():
            manifest = json.loads((self.out / name / "generation_manifest.json").read_text())
            self.assertEqual(manifest["extra_body"], body)
        self.assertEqual(parent["EVAL_LLM_REQUIRE_REQUEST_PARAMS"], "1")

    def test_adapter_and_strict_request_checks_work_together(self):
        self.models.write_text(json.dumps({"models": [{
            "name": "LFM", "gateway_model_id": "/models/LFM2.5-24B-A2B",
            "tool_adapter_profile": "lfm25", "extra_body": {"temperature": 0.1}}]}))
        rows = self.gen.execute(self.plan("--limit", "1", "--require-model-request-params"), self.env)
        self.assertEqual(rows[0]["status"], "completed")

    def test_lfm_adapter_config_is_model_scoped_and_rejects_direct_mode(self):
        self.models.write_text(json.dumps({"models": [
            {"name": "LFM", "gateway_model_id": "/models/LFM2.5-24B-A2B", "tool_adapter_profile": "lfm25"},
            {"name": "Qwen", "gateway_model_id": "Qwen3.6"},
            {"name": "MiniCPM", "gateway_model_id": "MiniCPM5"},
        ]}))
        plan = self.plan()
        parent = dict(self.env, EVAL_TOOL_ADAPTER_PROFILE="lfm25")
        expected = {"LFM": "lfm25", "Qwen": "", "MiniCPM": ""}
        for model in plan.models:
            child = self.gen.model_environment(plan, parent, model)
            self.assertEqual(child["EVAL_TOOL_ADAPTER_PROFILE"], expected[model["name"]])
        self.assertEqual(self.gen.runtime_environment(plan, parent)["EVAL_TOOL_ADAPTER_PROFILE"], "")
        self.assertIn("lfm_tool_adapter.py", self.gen.experiment_manifest(plan, parent)["code_sha256"])
        with self.assertRaisesRegex(ValueError, "relay"):
            self.plan("--connection-mode", "direct")
        self.models.write_text(json.dumps({"models": [{
            "name": "Qwen", "gateway_model_id": "Qwen3.6", "tool_adapter_profile": "lfm25"}]}))
        with self.assertRaisesRegex(ValueError, "LFM"):
            self.plan()

    def test_adapter_profile_is_frozen_and_verified_in_published_trajectories(self):
        self.models.write_text(json.dumps({"models": [{
            "name": "LFM", "gateway_model_id": "/models/LFM2.5-24B-A2B", "tool_adapter_profile": "lfm25"}]}))
        plan = self.plan("--limit", "1")
        rows = self.gen.execute(plan, self.env)
        self.assertEqual(rows[0]["status"], "completed")
        manifest = json.loads((self.out / "LFM" / "generation_manifest.json").read_text())
        self.assertEqual(manifest["tool_adapter_profile"], "lfm25")
        result_path = self.out / rows[0]["source"]
        record = json.loads(result_path.read_text())
        record["model_transport"]["request_audit"]["tool_adapter"]["profile"] = "wrong"
        result_path.write_text(json.dumps(record))
        invalid = self.gen.inspect_attempt(plan, plan.models[0], "task-1", result_path.parent, 0)
        self.assertEqual(invalid["status"], "invalid_output")
        record["model_transport"]["request_audit"]["tool_adapter"]["profile"] = "lfm25"
        result_path.write_text(json.dumps(record))
        resumed = self.gen.execute(plan, self.env)
        self.assertTrue(resumed[0]["skipped"])
        self.models.write_text(self.models.read_text().replace('"lfm25"', '""'))
        with self.assertRaisesRegex(ValueError, "manifest|configuration"):
            self.gen.execute(self.plan("--limit", "1"), self.env)

    def test_thinking_parameters_cannot_drift_on_resume(self):
        self.models.write_text(json.dumps({"models": [{
            "name": "Alpha", "gateway_model_id": "api/alpha",
            "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        }]}))
        self.gen.execute(self.plan("--limit", "1"), self.env)
        before = len(self.event_rows())
        resumed = self.gen.execute(self.plan("--limit", "1"), self.env)
        self.assertTrue(resumed[0]["skipped"])
        self.assertEqual(len(self.event_rows()), before)
        self.models.write_text(self.models.read_text().replace("false", "true"))
        with self.assertRaisesRegex(ValueError, "manifest|configuration"):
            self.gen.execute(self.plan("--limit", "1"), self.env)
        changed = self.gen.execute(self.plan("--limit", "1", "--out", str(self.root / "new-out")), self.env)
        self.assertEqual(changed[0]["status"], "completed")

    def test_timeout_budgets_use_defaults_and_are_recorded_in_manifest(self):
        plan = self.plan("--limit", "1")
        self.assertEqual(plan.turn_wait, 300)
        self.assertEqual(plan.retry_turn_wait, 600)
        child = self.gen.runtime_environment(plan, self.env)
        self.assertEqual(child["OPENCODE_RETRY_TURN_WAIT"], "600")
        manifest = self.gen.experiment_manifest(plan, child)
        self.assertEqual(manifest["turn_wait"], 300)
        self.assertEqual(manifest["retry_turn_wait"], 600)

    def test_custom_timeout_budget_is_forwarded_and_frozen(self):
        plan = self.plan("--limit", "1", "--turn-wait", "450", "--retry-turn-wait", "1200")
        child = self.gen.runtime_environment(plan, self.env)
        self.assertEqual(child["OPENCODE_RETRY_TURN_WAIT"], "1200")
        manifest = self.gen.experiment_manifest(plan, child)
        self.assertEqual(manifest["turn_wait"], 450)
        self.assertEqual(manifest["retry_turn_wait"], 1200)
        self.gen.execute(plan, self.env)
        with self.assertRaisesRegex(ValueError, "manifest|configuration"):
            self.gen.execute(self.plan("--limit", "1", "--turn-wait", "450", "--retry-turn-wait", "600"), self.env)
        new_out = self.root / "custom-budget-out"
        changed = self.gen.execute(
            self.plan("--limit", "1", "--out", str(new_out), "--turn-wait", "450", "--retry-turn-wait", "600"),
            self.env,
        )
        self.assertEqual(changed[0]["status"], "completed")

    def test_timeout_budgets_must_be_positive(self):
        for option in ("--turn-wait", "--retry-turn-wait"):
            with self.subTest(option=option):
                with self.assertRaisesRegex(ValueError, "positive"):
                    self.plan(option, "0")
                with self.assertRaisesRegex(ValueError, "positive"):
                    self.plan(option, "-1")

    def test_invalid_thinking_parameter_shapes_are_rejected(self):
        for body in ([], False, {"chat_template_kwargs": {}},
                     {"chat_template_kwargs": {"enable_thinking": "false"}},
                     {"chat_template_kwargs": {"enable_thinking": 0}},
                     {"chat_template_kwargs": {"enable_thinking": False, "other": 1}},
                     {"reasoning_effort": "unknown"}, {"reasoning_effort": 1}):
            with self.subTest(body=body):
                self.models.write_text(json.dumps({"models": [{
                    "name": "Alpha", "gateway_model_id": "api/alpha", "extra_body": body,
                }]}))
                with self.assertRaisesRegex(ValueError, "extra_body|chat_template_kwargs|reasoning_effort"):
                    self.plan()

    def test_strict_request_parameters_require_relay_and_explicit_model_parameters(self):
        with self.assertRaisesRegex(ValueError, "requires relay"):
            self.plan("--require-model-request-params", "--connection-mode", "direct")
        with self.assertRaisesRegex(ValueError, "nonempty extra_body"):
            self.plan("--require-model-request-params")

    def test_programmatic_plans_keep_default_model_admission_compatible(self):
        plan = self.plan("--models", "Alpha", "--limit", "1")
        model = dict(plan.models[0])
        del model["extra_body"]
        admitted = self.gen.Plan(**dict(vars(plan), models=[model]))
        self.assertEqual(admitted.models[0]["extra_body"], {})
        self.assertEqual(model.get("extra_body"), None)
        self.assertEqual(self.gen.execute(admitted, self.env)[0]["status"], "completed")

    def test_strict_generation_checks_request_audit_and_configuration(self):
        self.models.write_text(json.dumps({"models": [{
            "name": "Alpha", "gateway_model_id": "api/alpha",
            "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        }]}))
        plan = self.plan("--limit", "1", "--require-model-request-params")
        row = self.gen.execute(plan, self.env)[0]
        self.assertEqual(row["status"], "completed")
        self.assertTrue(all(event["require_params"] for event in self.event_rows()))
        manifest = json.loads((self.out / ".generation" / "manifest.json").read_text())
        self.assertEqual(manifest["runtime"]["EVAL_LLM_REQUIRE_REQUEST_PARAMS"], "1")
        with self.assertRaisesRegex(ValueError, "manifest|configuration"):
            self.gen.execute(self.plan("--limit", "1"), self.env)
        attempt = self.out / row["attempt"]
        source = self.out / row["source"]
        original = json.loads(source.read_text())
        for invalid in ("missing", "parameter", "forwarded", "count", "rejected", "expected", "type", "empty"):
            with self.subTest(invalid=invalid):
                record = json.loads(json.dumps(original))
                audit = record["model_transport"]["request_audit"]
                if invalid == "missing":
                    del record["model_transport"]["request_audit"]
                elif invalid == "parameter":
                    audit["requests"][0]["parameter_match"] = False
                elif invalid == "forwarded":
                    audit["requests"][0]["forwarded"] = False
                elif invalid == "count":
                    audit["checked_requests"] = 2
                elif invalid == "rejected":
                    audit["rejected_requests"] = 1
                elif invalid == "expected":
                    audit["expected_extra_body"] = {}
                elif invalid == "type":
                    audit["expected_extra_body"]["chat_template_kwargs"]["enable_thinking"] = 0
                else:
                    audit.update(requests=[], checked_requests=0, forwarded_requests=0)
                source.write_text(json.dumps(record))
                self.assertEqual(self.gen.inspect_attempt(plan, plan.models[0], "task-1", attempt, 0)["status"],
                                 "invalid_output")

    def test_strict_failure_before_any_request_keeps_empty_or_absent_audit(self):
        self.models.write_text(json.dumps({"models": [
            {"name": "Infra", "gateway_model_id": "api/infra",
             "extra_body": {"chat_template_kwargs": {"enable_thinking": False}}},
            {"name": "Failure", "gateway_model_id": "api/fail",
             "extra_body": {"chat_template_kwargs": {"enable_thinking": False}}},
        ]}))
        plan = self.plan("--limit", "1", "--require-model-request-params")
        rows = self.gen.execute(plan, self.env)
        self.assertEqual({row["status"] for row in rows}, {"failed"})
        row = next(row for row in rows if row["model"] == "Failure")
        source = self.out / row["source"]
        record = json.loads(source.read_text())
        record["model_transport"]["request_audit"].update(
            requests=[], checked_requests=0, forwarded_requests=0)
        source.write_text(json.dumps(record))
        inspected = self.gen.inspect_attempt(plan, next(model for model in plan.models if model["name"] == "Failure"),
                                            "task-1", self.out / row["attempt"], 1)
        self.assertEqual(inspected["status"], "failed")

    def test_configured_parameters_must_match_success_and_failure_records(self):
        self.models.write_text(json.dumps({"models": [{
            "name": "Alpha", "gateway_model_id": "api/param-mismatch",
            "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        }]}))
        rows = self.gen.execute(self.plan("--limit", "1"), self.env)
        self.assertEqual(rows[0]["status"], "invalid_output")
        self.assertFalse(rows[0].get("path"))

    def test_selection_override_and_limit_produce_only_requested_jobs(self):
        self.set_models([("Alpha", None), ("Beta", None)])
        rows = self.gen.execute(self.plan("--models", "Beta", "--gateway-model", "Beta=api/beta",
                                          "--task-id", "task-2", "--limit", "1"), self.env)
        self.assertEqual([(r["model"], r["task_id"], r["status"]) for r in rows],
                         [("Beta", "task-2", "completed")])
        self.assertFalse((self.out / "Alpha").exists())

    def test_parallel_jobs_are_bounded_isolated_and_publish_usable_records(self):
        rows = self.gen.execute(self.plan(), self.env)
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["status"] for r in rows}, {"completed"})
        active = set()
        peak = 0
        for event in self.event_rows():
            if event["event"] == "start":
                self.assertNotIn(event["model"], {m for m, _ in active})
                active.add((event["model"], event["task"]))
                peak = max(peak, len(active))
                self.assertLessEqual(len(active), 2)
                self.assertEqual(event["relay"], "1")
                self.assertEqual(event["keep"], "0")
                self.assertEqual(event["turn_wait"], 300)
            else:
                active.remove((event["model"], event["task"]))
        self.assertEqual(peak, 2)
        self.assertFalse(active)
        for row in rows:
            path = self.out / row["path"]
            self.assertRegex(path.name, r"^task-[12]__\d{8}_\d{6}\.trajectory\.json$")
            record = json.loads(path.read_text())
            self.assertEqual(record["model"]["model_id"], "api/" + row["model"].lower())
            self.assertTrue(Path(record["artifacts"]["result.txt"]).is_file())
        self.assertEqual(self.env["E2B_MODEL_RELAY"], "0")
        for path in self.out.rglob("*.json*"):
            self.assertNotIn(self.env["EVAL_LLM_API_KEY"], path.read_text())
            self.assertNotIn(self.env["E2B_API_KEY"], path.read_text())

    def test_failed_runner_summary_is_archived_using_failure_path(self):
        self.set_models([("Alpha", "api/fail")])
        rows = self.gen.execute(self.plan("--limit", "1"), self.env)
        row = rows[0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["returncode"], 1)
        self.assertEqual(row["runner_attempts"], 2)
        attempt = self.out / row["attempt"]
        summary = json.loads(next(attempt.glob("batch_summary_*.json")).read_text())[0]
        self.assertEqual(self.out / row["source"], Path(summary["failure_path"]))
        published = self.out / row["path"]
        self.assertTrue(published.name.endswith(".failure.json"))
        self.assertEqual(published.read_bytes(), Path(summary["failure_path"]).read_bytes())
        record = json.loads(published.read_text())
        self.assertEqual(record["run_status"], "failed")
        self.assertEqual(record["error"]["type"], "TurnTimeoutError")

    def test_legacy_failure_json_summary_is_still_supported(self):
        self.set_models([("Alpha", "api/fail")])
        plan = self.plan("--limit", "1")
        row = self.gen.execute(plan, self.env)[0]
        attempt = self.out / row["attempt"]
        summary_path = next(attempt.glob("batch_summary_*.json"))
        entries = json.loads(summary_path.read_text())
        entries[0]["failure_json"] = entries[0].pop("failure_path")
        summary_path.write_text(json.dumps(entries))
        inspected = self.gen.inspect_attempt(plan, plan.models[0], "task-1", attempt, 1)
        self.assertEqual(inspected["status"], "failed")
        self.assertEqual(self.out / inspected["source"], Path(entries[0]["failure_json"]))

    def test_resume_skips_successes_and_failures_unless_explicitly_retried(self):
        self.set_models([("Alpha", "api/alpha"), ("Beta", "api/fail")])
        first = self.gen.execute(self.plan(), self.env)
        self.assertEqual(sum(r["status"] == "failed" for r in first), 2)
        before = len(self.event_rows())
        resumed = self.gen.execute(self.plan(), self.env)
        self.assertTrue(all(r["skipped"] for r in resumed))
        self.assertEqual(len(self.event_rows()), before)
        retried = self.gen.execute(self.plan("--retry-failed"), self.env)
        self.assertEqual(len(self.event_rows()), before + 4)
        self.assertTrue(all(r["skipped"] for r in retried if r["model"] == "Alpha"))
        self.assertEqual(len(list((self.out / "Beta").glob("*.failure.json"))), 4)

    def test_changed_inputs_or_models_cannot_silently_reuse_results(self):
        self.gen.execute(self.plan(), self.env)
        before = len(self.event_rows())
        self.set_models([("Alpha", "api/different"), ("Beta", "api/beta")])
        with self.assertRaisesRegex(ValueError, "manifest|configuration"):
            self.gen.execute(self.plan(), self.env)
        self.set_models([("Alpha", "api/alpha"), ("Beta", "api/beta")])
        self.tasks.write_text(self.tasks.read_text().replace("Create result.txt", "Changed task"))
        with self.assertRaisesRegex(ValueError, "manifest|configuration"):
            self.gen.execute(self.plan(), self.env)
        self.assertEqual(len(self.event_rows()), before)

    def test_models_can_be_generated_in_separate_invocations(self):
        self.gen.execute(self.plan("--models", "Alpha"), self.env)
        rows = self.gen.execute(self.plan("--models", "Beta"), self.env)
        self.assertEqual({r["model"] for r in rows}, {"Beta"})
        self.assertEqual(len(list((self.out / "Alpha").glob("*.trajectory.json"))), 2)

    def test_endpoint_redeployment_is_explicit_preserves_history_and_skips_old_results(self):
        first = self.plan("--models", "Alpha", "--limit", "1", "--connection-mode", "direct")
        old_row = self.gen.execute(first, self.env)[0]
        frozen = (self.out / ".generation/manifest.json").read_bytes()
        original = (self.out / "Alpha/generation_manifest.json").read_bytes()
        trajectory = (self.out / old_row["path"]).read_bytes()
        new_env = dict(self.env, EVAL_LLM_BASE_URL="https://new.example.invalid/v1")
        with self.assertRaisesRegex(ValueError, "redeploy-from"):
            self.gen.execute(first, new_env)
        before = len(self.event_rows())
        plan = self.plan("--models", "Alpha", "--connection-mode", "direct",
                        "--redeploy-from", "Alpha=" + self.env["EVAL_LLM_BASE_URL"])
        rows = self.gen.execute(plan, new_env)
        self.assertEqual(len(self.event_rows()), before + 2)
        self.assertTrue(next(row for row in rows if row["task_id"] == "task-1")["skipped"])
        self.assertEqual((self.out / ".generation/manifest.json").read_bytes(), frozen)
        self.assertEqual((self.out / "Alpha/generation_manifest.json").read_bytes(), original)
        self.assertEqual((self.out / old_row["path"]).read_bytes(), trajectory)
        history = list((self.out / ".generation/redeployments/Alpha").glob("*.json"))
        self.assertEqual(len(history), 1)
        event = json.loads(history[0].read_text())
        self.assertEqual(event["previous_base_url"], self.env["EVAL_LLM_BASE_URL"])
        self.assertEqual(event["upstream_base_url"], new_env["EVAL_LLM_BASE_URL"])
        self.assertTrue(all(row["skipped"] for row in self.gen.execute(plan, new_env)))
        self.assertEqual(len(list(history[0].parent.glob("*.json"))), 1)
        self.assertTrue(all(row["skipped"] for row in self.gen.execute(
            self.plan("--models", "Alpha", "--connection-mode", "direct"), new_env)))
        with self.assertRaisesRegex(ValueError, "redeploy-from"):
            self.gen.execute(first, self.env)
        new_request = json.loads((self.out / next(
            row for row in rows if row["task_id"] == "task-2")["attempt"] / "request.json").read_text())
        self.assertEqual(new_request["upstream_base_url"], new_env["EVAL_LLM_BASE_URL"])

    def test_redeployment_cannot_override_model_thinking_runtime_or_task_changes(self):
        self.gen.execute(self.plan("--models", "Alpha", "--limit", "1"), self.env)
        new_env = dict(self.env, EVAL_LLM_BASE_URL="https://new.example.invalid/v1")
        flag = ("--models", "Alpha", "--redeploy-from", "Alpha=" + self.env["EVAL_LLM_BASE_URL"])
        before = len(self.event_rows())
        for model_updates in ({"gateway_model_id": "api/other"},
                              {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}):
            self.models.write_text(json.dumps({"models": [dict(
                {"name": "Alpha", "gateway_model_id": "api/alpha"}, **model_updates)]}))
            with self.assertRaisesRegex(ValueError, "manifest|configuration"):
                self.gen.execute(self.plan(*flag), new_env)
        self.set_models([("Alpha", "api/alpha")])
        with self.assertRaisesRegex(ValueError, "manifest|configuration"):
            self.gen.execute(self.plan(*flag, "--turn-wait", "600"), new_env)
        self.tasks.write_text(self.tasks.read_text().replace("Create result.txt", "Changed task"))
        with self.assertRaisesRegex(ValueError, "manifest|configuration"):
            self.gen.execute(self.plan(*flag), new_env)
        self.assertEqual(len(self.event_rows()), before)
        self.assertEqual(list((self.out / ".generation/redeployments").glob("*/*.json")), [])

    def test_redeployment_validates_old_endpoint_and_selected_models(self):
        for value in ("Unknown=https://old.invalid/v1", "Alpha=https://user:secret@old.invalid/v1",
                      "Alpha=https://old.invalid/v1?token=secret", "Alpha=", "Alpha=not-a-url"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.plan("--redeploy-from", value)
        with self.assertRaisesRegex(ValueError, "existing generation manifest"):
            self.gen.execute(self.plan("--redeploy-from", "Alpha=https://old.invalid/v1"), self.env)
        self.gen.execute(self.plan("--models", "Alpha", "--limit", "1"), self.env)
        with self.assertRaisesRegex(ValueError, "redeploy-from"):
            self.gen.execute(self.plan("--models", "Alpha", "--redeploy-from", "Alpha=https://wrong.invalid/v1"),
                             dict(self.env, EVAL_LLM_BASE_URL="https://new.invalid/v1"))

    def test_known_previous_coordinator_can_resume_without_relaxing_other_fingerprints(self):
        plan = self.plan("--models", "Alpha", "--limit", "1")
        self.gen.execute(plan, self.env)
        path = self.out / ".generation/manifest.json"
        frozen = json.loads(path.read_text())
        frozen["code_sha256"]["gen_trajectories.py"] = next(iter(self.gen.REDEPLOY_COMPATIBLE_GENERATORS))
        self.gen.atomic_json(path, frozen)
        old_bytes = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "manifest"):
            self.gen.execute(plan, self.env)
        new_env = dict(self.env, EVAL_LLM_BASE_URL="https://new.invalid/v1")
        redeploy = self.plan("--models", "Alpha", "--redeploy-from", "Alpha=" + self.env["EVAL_LLM_BASE_URL"])
        rows = self.gen.execute(redeploy, new_env)
        self.assertEqual(path.read_bytes(), old_bytes)
        self.assertTrue(next(row for row in rows if row["task_id"] == "task-1")["skipped"])
        self.assertEqual(len(list((self.out / ".generation/coordinator_versions").glob("*.json"))), 1)
        self.assertTrue(all(row["skipped"] for row in self.gen.execute(
            self.plan("--models", "Alpha"), new_env)))
        for key in ("run_task_eval.py", "opencode_runtime_config.py"):
            changed = json.loads(json.dumps(frozen))
            changed["code_sha256"][key] = "b" * 64
            self.gen.atomic_json(path, changed)
            with self.assertRaisesRegex(ValueError, "manifest"):
                self.gen.execute(redeploy, new_env)
        changed = json.loads(json.dumps(frozen))
        changed["code_sha256"]["gen_trajectories.py"] = "c" * 64
        self.gen.atomic_json(path, changed)
        with self.assertRaisesRegex(ValueError, "manifest"):
            self.gen.execute(redeploy, new_env)

    def test_redeployment_validates_all_models_before_registering_any_change(self):
        self.gen.execute(self.plan("--limit", "1"), self.env)
        self.set_models([("Alpha", "api/alpha"), ("Beta", "api/changed")])
        flag = ("--redeploy-from", "Alpha=" + self.env["EVAL_LLM_BASE_URL"],
                "--redeploy-from", "Beta=" + self.env["EVAL_LLM_BASE_URL"])
        with self.assertRaisesRegex(ValueError, "manifest|configuration"):
            self.gen.execute(self.plan(*flag), dict(self.env, EVAL_LLM_BASE_URL="https://new.invalid/v1"))
        self.assertEqual(list((self.out / ".generation/redeployments").glob("*/*.json")), [])

    def test_redaction_failure_and_wrong_model_are_not_successes(self):
        self.set_models([("Alpha", "api/redaction"), ("Beta", "api/mismatch")])
        rows = self.gen.execute(self.plan(), self.env)
        self.assertNotIn("completed", {r["status"] for r in rows})
        self.assertEqual({r["status"] for r in rows if r["model"] == "Alpha"}, {"redaction_failed"})
        self.assertEqual(list((self.out / "Beta").glob("*.trajectory.json")), [])

    def test_pre_relay_infrastructure_failure_is_kept_as_a_failure(self):
        self.set_models([("Alpha", "api/infra")])
        rows = self.gen.execute(self.plan("--limit", "1"), self.env)
        self.assertEqual(rows[0]["status"], "failed")
        record = json.loads((self.out / rows[0]["path"]).read_text())
        self.assertEqual(record["stage"], "create_sandbox")

    def test_explicit_direct_mode_is_validated_and_cannot_drift_on_resume(self):
        self.set_models([("Alpha", "api/alpha")])
        rows = self.gen.execute(self.plan("--connection-mode", "direct"), self.env)
        self.assertEqual({r["status"] for r in rows}, {"completed"})
        self.assertEqual({e["relay"] for e in self.event_rows()}, {"0"})
        with self.assertRaisesRegex(ValueError, "manifest|configuration"):
            self.gen.execute(self.plan(), self.env)

    def test_full_smoke_passes_selected_model_and_records_redacted_output(self):
        plan = self.plan("--models", "Alpha", "--smoke-level", "full")
        captured = []
        def process(command, env, stop, **kwargs):
            captured.append(env)
            kwargs["stdout"].write("network probe offline fixture\n")
            return 0
        with patch.object(self.gen, "run_process", side_effect=process):
            self.original_preflight(plan, self.env, threading.Event(), self.root / "smoke.log", 0)
        self.assertEqual(captured[0]["SMOKE_LEVEL"], "full")
        self.assertEqual(captured[0]["EVAL_LLM_MODEL"], "api/alpha")

    def test_full_smoke_checks_each_selected_models_own_parameters(self):
        self.models.write_text(json.dumps({"models": [
            {"name": "Alpha", "gateway_model_id": "api/alpha",
             "extra_body": {"chat_template_kwargs": {"enable_thinking": False}}},
            {"name": "Beta", "gateway_model_id": "api/beta", "extra_body": None},
        ]}))
        captured = []
        def process(command, env, stop, **kwargs):
            captured.append(env)
            return 0
        for level, count in (("full", 2), ("env", 1)):
            with self.subTest(level=level):
                captured.clear()
                plan = self.plan("--smoke-level", level)
                with patch.object(self.gen, "run_process", side_effect=process):
                    self.original_preflight(plan, self.env, threading.Event(), self.root / "smoke.log", 0)
                self.assertEqual(len(captured), count)
                for child, model in zip(captured, plan.models):
                    self.assertEqual(child["EVAL_LLM_MODEL"], model["gateway_model_id"])
                    self.assertEqual(json.loads(child["EVAL_LLM_EXTRA_BODY"]), model["extra_body"])
                    self.assertEqual(child["EVAL_LLM_REQUIRE_REQUEST_PARAMS"], "0")

    def test_existing_unmanaged_or_modified_results_are_rejected(self):
        (self.out / "Alpha").mkdir(parents=True)
        legacy = self.out / "Alpha" / "task-1__20260920_000000.trajectory.json"
        legacy.write_text('{}')
        with self.assertRaisesRegex(ValueError, "unmanaged"):
            self.gen.execute(self.plan(), self.env)
        legacy.unlink()
        rows = self.gen.execute(self.plan(), self.env)
        (self.out / rows[0]["path"]).write_text('{}')
        with self.assertRaisesRegex(ValueError, "changed|checksum"):
            self.gen.execute(self.plan(), self.env)

    def test_failed_network_preflight_starts_no_task(self):
        with patch.object(self.gen, "run_preflight", side_effect=RuntimeError("network prerequisite failed")):
            with self.assertRaisesRegex(RuntimeError, "network prerequisite"):
                self.gen.execute(self.plan(), self.env)
        self.assertEqual(self.event_rows(), [])

    def test_unpinned_image_cannot_start_a_batch(self):
        with self.assertRaisesRegex(ValueError, "digest"):
            self.gen.execute(self.plan(), dict(self.env, EVAL_IMAGE="registry/image:latest"))
        self.assertFalse(self.out.exists())

    def test_output_lock_prevents_a_second_scheduler(self):
        self.out.mkdir()
        with (self.out / ".generation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, "already owns"):
                self.gen.execute(self.plan(), self.env)
        self.assertEqual(self.event_rows(), [])

    def test_completed_child_is_recovered_without_regeneration(self):
        rows = self.gen.execute(self.plan("--models", "Alpha", "--limit", "1"), self.env)
        row = rows[0]
        (self.out / row["attempt"] / "result.json").unlink()
        (self.out / row["path"]).unlink()
        before = len(self.event_rows())
        recovered = self.gen.execute(self.plan("--models", "Alpha", "--limit", "1"), self.env)
        self.assertEqual(recovered[0]["status"], "completed")
        self.assertTrue(recovered[0]["skipped"])
        self.assertEqual(len(self.event_rows()), before)

    def test_failed_child_is_recovered_without_regeneration(self):
        self.set_models([("Alpha", "api/fail")])
        plan = self.plan("--limit", "1")
        row = self.gen.execute(plan, self.env)[0]
        self.assertEqual(row["status"], "failed")
        (self.out / row["attempt"] / "result.json").unlink()
        (self.out / row["path"]).unlink()
        before = len(self.event_rows())
        recovered = self.gen.execute(plan, self.env)
        self.assertEqual(recovered[0]["status"], "failed")
        self.assertTrue(recovered[0]["skipped"])
        self.assertTrue((self.out / recovered[0]["path"]).is_file())
        self.assertEqual(len(self.event_rows()), before)

    def test_changed_attachment_is_detected_on_resume(self):
        asset = self.root / "input.txt"
        asset.write_text("original")
        task = json.loads(self.tasks.read_text().splitlines()[0])
        task["workspace_files"] = [{"path": "input.txt", "source_path": "input.txt"}]
        self.tasks.write_text(json.dumps(task) + "\n")
        self.gen.execute(self.plan(), self.env)
        before = len(self.event_rows())
        asset.write_text("changed")
        with self.assertRaisesRegex(ValueError, "manifest"):
            self.gen.execute(self.plan(), self.env)
        self.assertEqual(len(self.event_rows()), before)

    def test_interrupt_stops_dispatch_and_allows_resume(self):
        stop = threading.Event()
        timer = threading.Timer(0.3, stop.set)
        timer.start()
        self.addCleanup(timer.cancel)
        rows = self.gen.execute(self.plan(), dict(self.env, GEN_TEST_DELAY="5"), stop=stop)
        self.assertLessEqual(len(self.event_rows()), 2)
        self.assertTrue(any(r["status"] == "interrupted" for r in rows))
        resumed = self.gen.execute(self.plan(), self.env)
        self.assertEqual(len(resumed), 4)
        self.assertEqual({r["status"] for r in resumed}, {"completed"})


if __name__ == "__main__":
    unittest.main()
