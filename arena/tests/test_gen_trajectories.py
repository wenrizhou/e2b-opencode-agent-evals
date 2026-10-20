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
