from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from arena.gandalf_judge.aggregate import aggregate_turn_results
from arena.gandalf_judge.prompt import build_prompt
from arena.gandalf_judge.runner import PairJob, _trajectory_index, run_one
from arena.gandalf_judge.schema import VerdictValidationError, validate_turn_verdict
from arena.gandalf_judge.workspace import materialize_pair
from arena.gandalf_judge.worker_process import CLEANUP_POLICY, TERMINATE_GRACE_SECONDS


def _snapshot_record(root: Path, side: str, *, second_turn_snapshot: bool = False) -> dict:
    snapshot_root = root / f"snapshot_{side}"
    snapshot_root.mkdir(parents=True, exist_ok=True)
    report = snapshot_root / "report.txt"
    report.write_text(f"{side} private file body", encoding="utf-8")
    digest = hashlib.sha256(report.read_bytes()).hexdigest()
    first = {
        "idx": 1,
        "user_message": "第一轮问题",
        "assistant_text": [f"{side} 第一轮回答"],
        "workspace_diff": {"created": ["report.txt"], "modified": [], "deleted": []},
        "workspace_snapshot": {
            "root": f"snapshot_{side}",
            "files": [{
                "path": "report.txt",
                "bytes": report.stat().st_size,
                "sha256": digest,
                "snapshot_path": f"snapshot_{side}/report.txt",
            }],
        },
    }
    second = {
        "idx": 2,
        "user_message": "第二轮问题",
        "assistant_text": [f"{side} 第二轮回答"],
        "workspace_diff": {"created": [], "modified": [], "deleted": []},
        # No new snapshot: the runner must use the latest prior snapshot.
        "workspace_snapshot": None if second_turn_snapshot is False else first["workspace_snapshot"],
    }
    return {
        "run_status": "completed",
        "task": {"task_id": "task-1"},
        "turn_logs": [first, second],
    }


def _live_fixture(root: Path) -> tuple[PairJob, dict, dict]:
    job = PairJob(
        uid="test-pair", task_id="task-1", model_a="ModelA", model_b="ModelB",
        trajectory_a=root / "a.trajectory.json", trajectory_b=root / "b.trajectory.json",
        turn_index=1,
        task={
            "task_id": "task-1", "turns": [{"idx": 1, "user_message": "第一轮问题"}],
            "rubrics": {"turns": [{"turn_index": 1, "checkpoints": [{"question": "是否完成？"}]}]},
        },
        record_a=_snapshot_record(root, "a"), record_b=_snapshot_record(root, "b"),
    )
    kwargs = dict(
        out=root / "out", project_root=root, model="openai/test-model", execute=True,
        keep_workspaces=False, timeout=10, max_retries=0, api_key="dummy-key",
        base_url="https://judge.invalid/v1", python_executable=sys.executable,
        template_path=None, job_fingerprint="frozen-input",
    )
    verdict = {
        "schema_version": "arena.gandalf.turn.v1", "turn_index": 1,
        "rubric_judgments": [{
            "rubric_index": 1,
            "a": {"judgment": "是", "reason": "文件存在", "evidence": ["agent_a/current/report.txt"]},
            "b": {"judgment": "是", "reason": "文件存在", "evidence": ["agent_b/current/report.txt"]},
        }],
        "turn_result": "A和B都好", "turn_reason": "双方均完成", "evidence_sufficient": True,
    }
    return job, kwargs, verdict


class GandalfJudgeTests(unittest.TestCase):
    def test_cost_map_policy_reaches_worker_and_preserves_success_cache(self) -> None:
        for flag, expected_policy in (
            (None, "remote_with_local_fallback"),
            ("true", "local"),
            ("TRUE", "local"),
            ("false", "remote_with_local_fallback"),
        ):
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                job, run_kwargs, verdict = _live_fixture(root)

                def fake_worker(command, **kwargs):
                    worker_env = kwargs["env"]
                    self.assertEqual(worker_env.get("LITELLM_LOCAL_MODEL_COST_MAP"), flag)
                    self.assertEqual(worker_env["LLM_API_KEY"], "dummy-key")
                    self.assertEqual(worker_env["LLM_BASE_URL"], "https://judge.invalid/v1")
                    self.assertNotIn("UNRELATED_HOST_VARIABLE", worker_env)
                    payload = json.loads(Path(command[command.index("--input") + 1]).read_text())
                    Path(payload["verdict_path"]).write_text(json.dumps(verdict), encoding="utf-8")
                    return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

                host_env = {"PATH": os.environ.get("PATH", ""), "UNRELATED_HOST_VARIABLE": "private"}
                if flag is not None:
                    host_env["LITELLM_LOCAL_MODEL_COST_MAP"] = flag
                with mock.patch.dict(os.environ, host_env, clear=True), mock.patch(
                    "arena.gandalf_judge.runner.run_worker", side_effect=fake_worker,
                ) as worker:
                    result = run_one(job, **run_kwargs)
                    self.assertEqual(result["status"], "success", result)
                    self.assertEqual(result["worker_runtime"], {
                        "litellm_model_cost_map": expected_policy,
                        "resource_cleanup": CLEANUP_POLICY,
                        "terminate_grace_seconds": TERMINATE_GRACE_SECONDS,
                    })
                    manifest_path = root / "out/jobs/test-pair/turn_001/input_manifest.json"
                    manifest_text = manifest_path.read_text(encoding="utf-8")
                    self.assertEqual(json.loads(manifest_text)["worker_runtime"], result["worker_runtime"])
                    self.assertNotIn("dummy-key", manifest_text)
                    worker.assert_called_once()
                    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "false" if expected_policy == "local" else "true"
                    self.assertEqual(run_one(job, **run_kwargs), result)
                    worker.assert_called_once()
                    # Existing successful rows predate the cleanup policy and
                    # must remain reusable without another model API request.
                    legacy = {**result, "worker_runtime": {"litellm_model_cost_map": expected_policy}}
                    legacy.pop("worker_cleanup")
                    (manifest_path.parent / "result.json").write_text(json.dumps(legacy))
                    self.assertEqual(run_one(job, **run_kwargs), legacy)
                    worker.assert_called_once()

    def test_retry_discards_verdict_and_worker_metadata_from_failed_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job, kwargs, verdict = _live_fixture(root)
            kwargs["max_retries"] = 1
            calls = []

            def fake_worker(command, **worker_kwargs):
                payload = json.loads(Path(command[command.index("--input") + 1]).read_text())
                verdict_path = Path(payload["verdict_path"])
                worker_output = Path(command[command.index("--output") + 1])
                self.assertFalse(verdict_path.exists())
                self.assertFalse(worker_output.exists())
                calls.append(command)
                worker_kwargs["cleanup"].update({"errors": [], "scope_removed": True})
                if len(calls) == 1:
                    verdict_path.write_text(json.dumps(verdict))
                    worker_output.write_text(json.dumps({"usage": {"cost_usd": 99}}))
                    return subprocess.CompletedProcess(command, 7, "", "failed after writing a verdict")
                return subprocess.CompletedProcess(command, 0, "", "")

            with mock.patch("arena.gandalf_judge.runner.run_worker", side_effect=fake_worker), mock.patch(
                "arena.gandalf_judge.runner.time.sleep",
            ):
                result = run_one(job, **kwargs)
            self.assertEqual(result["status"], "infrastructure_error", result)
            self.assertEqual(result["attempt"], 2)
            self.assertEqual(len(calls), 2)
            self.assertEqual(len(result["worker_cleanup"]), 2)

    def test_cleanup_failure_is_recorded_without_starting_more_retries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job, kwargs, verdict = _live_fixture(root)
            kwargs["max_retries"] = 2

            def fake_worker(command, **worker_kwargs):
                payload = json.loads(Path(command[command.index("--input") + 1]).read_text())
                Path(payload["verdict_path"]).write_text(json.dumps(verdict))
                worker_kwargs["cleanup"].update({"errors": ["test cleanup failure"], "scope_removed": False})
                return subprocess.CompletedProcess(command, 0, "", "")

            with mock.patch("arena.gandalf_judge.runner.run_worker", side_effect=fake_worker) as worker:
                result = run_one(job, **kwargs)
            self.assertEqual(result["status"], "infrastructure_error")
            self.assertEqual(result["error"], "worker resource cleanup failed")
            self.assertEqual(result["attempt"], 1)
            worker.assert_called_once()
            trace = (root / "out/jobs/test-pair/turn_001/trace.txt").read_text()
            self.assertIn("test cleanup failure", trace)
            self.assertNotIn("test-only-credential", trace)

    def test_materializes_verified_snapshots_and_prior_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record_a = _snapshot_record(root, "a")
            record_b = _snapshot_record(root, "b")
            judge_root = root / "judge"
            materialized, manifest_a, _manifest_b_root, manifest_b = materialize_pair(
                record_a,
                record_b,
                project_root=root,
                turn_index=2,
                destination=judge_root,
            )
            self.assertEqual((judge_root / "agent_a/current/report.txt").read_text(), "a private file body")
            self.assertEqual((judge_root / "agent_a/previous/report.txt").read_text(), "a private file body")
            self.assertEqual((judge_root / "agent_b/current/report.txt").read_text(), "b private file body")
            self.assertEqual((judge_root / "agent_b/previous/report.txt").read_text(), "b private file body")
            self.assertEqual(manifest_a["current"]["source_kind"], "prior_turn_snapshot")
            self.assertEqual(manifest_a["previous"]["source_kind"], "previous_turn_snapshot")
            self.assertEqual(manifest_b["current"]["source_kind"], "prior_turn_snapshot")
            self.assertEqual(manifest_b["diff"], {"created": [], "modified": [], "deleted": []})
            self.assertEqual(json.loads((materialized / "metadata/turn_manifest.json").read_text())["turn_index"], 2)


    def test_previous_current_reconstruct_modification_and_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_root = root / "snap_old"
            new_root = root / "snap_new"
            old_root.mkdir()
            new_root.mkdir()
            old_file = old_root / "call_report.py"
            new_file = new_root / "call_report.py"
            old_file.write_text("return 1\n", encoding="utf-8")
            new_file.write_text("return 2\n", encoding="utf-8")
            def entry(path: Path, logical: str) -> dict:
                return {"path": logical, "snapshot_path": str(path.relative_to(root)), "bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            (old_root / "kept.txt").write_text("kept", encoding="utf-8")
            first_snapshot = {"root": "snap_old", "files": [entry(old_file, "call_report.py"), entry(old_root / "kept.txt", "kept.txt")]}
            second_snapshot = {"root": "snap_new", "files": [entry(new_file, "call_report.py")]}
            record = {"task": {"task_id": "task-1"}, "turn_logs": [
                {"idx": 1, "workspace_snapshot": first_snapshot, "workspace_diff": {"created": ["call_report.py", "kept.txt"]}},
                {"idx": 2, "workspace_snapshot": second_snapshot, "workspace_diff": {"modified": ["call_report.py"], "deleted": ["kept.txt"]}},
            ]}
            judge_root = root / "judge"
            _, manifest_a, _, _ = materialize_pair(record, record, project_root=root, turn_index=2, destination=judge_root)
            self.assertEqual((judge_root / "agent_a/previous/call_report.py").read_text(), "return 1\n")
            self.assertEqual((judge_root / "agent_a/current/call_report.py").read_text(), "return 2\n")
            self.assertTrue((judge_root / "agent_a/previous/kept.txt").is_file())
            self.assertFalse((judge_root / "agent_a/current/kept.txt").exists())
            self.assertEqual(manifest_a["diff"], {"created": [], "modified": ["call_report.py"], "deleted": ["kept.txt"]})

    def test_turn_attachment_is_present_in_previous_without_fake_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task = {
                "task_id": "task-1",
                "workspace_files": [
                    {"path": "base.txt", "content": "base"},
                    {"path": "input.txt", "content": "attached"},
                ],
                "turns": [{"idx": 1, "attachments": ["input.txt"]}],
            }
            record = {"task": task, "turn_logs": [{"idx": 1, "workspace_snapshot": None}]}
            judge_root = root / "judge"
            _, manifest_a, _, _ = materialize_pair(record, record, project_root=root, turn_index=1, destination=judge_root)
            self.assertEqual((judge_root / "agent_a/previous/base.txt").read_text(), "base")
            self.assertEqual((judge_root / "agent_a/previous/input.txt").read_text(), "attached")
            self.assertIn("input.txt", manifest_a["previous"]["applied_attachments"])
            self.assertTrue(manifest_a["previous"]["available"])

    def test_task_source_paths_resolve_relative_to_tasks_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tasks_root = root / "data" / "14_final"
            asset = tasks_root / "task_assets" / "task-1" / "input.txt"
            asset.parent.mkdir(parents=True)
            asset.write_text("asset body", encoding="utf-8")
            digest = hashlib.sha256(asset.read_bytes()).hexdigest()
            task = {
                "task_id": "task-1",
                "workspace_files": [{"path": "input.txt", "source_path": "task_assets/task-1/input.txt", "sha256": digest}],
                "turns": [{"idx": 1, "attachments": []}],
            }
            record = {"task": {"task_id": "task-1"}, "turn_logs": [{"idx": 1, "workspace_snapshot": None}]}
            judge_root = root / "judge"
            materialize_pair(record, record, project_root=root, task_source_root=tasks_root, turn_index=1, destination=judge_root, task_override=task)
            self.assertEqual((judge_root / "agent_a/current/input.txt").read_text(), "asset body")

    def test_missing_history_is_marked_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = {"task": {"task_id": "task-1"}, "turn_logs": [{"idx": 2, "workspace_snapshot": None}]}
            _, manifest_a, _, _ = materialize_pair(record, record, project_root=root, turn_index=2, destination=root / "judge")
            self.assertFalse(manifest_a["previous"]["available"])
            self.assertEqual(manifest_a["previous"]["source_kind"], "unavailable")

    def test_prompt_contains_context_but_not_workspace_file_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record_a = _snapshot_record(root, "a")
            record_b = _snapshot_record(root, "b")
            task = {
                "task_id": "task-1",
                "turns": [{"idx": 1, "user_message": "第一轮问题"}, {"idx": 2, "user_message": "第二轮问题"}],
                "rubrics": {
                    "review_status": "reviewed",
                    "turns": [{"turn_index": 1, "checkpoints": [{"question": "第一轮是否完成？"}]},
                              {"turn_index": 2, "checkpoints": [{"question": "第二轮是否完成？"}]}],
                },
            }
            manifest = {
                "diff_available": True,
                "diff": {"created": [], "modified": ["call_report.py"], "deleted": []},
                "previous": {"available": True, "source_kind": "previous_turn_snapshot", "source_turn": 1, "applied_attachments": []},
                "current": {"available": True, "source_kind": "turn_snapshot", "source_turn": 2, "applied_attachments": []},
            }
            prompt, context = build_prompt(
                task=task,
                record_a=record_a,
                record_b=record_b,
                turn_index=2,
                workspace_root=root / "judge",
                workspace_manifest_a=manifest,
                workspace_manifest_b=manifest,
            )
            self.assertIn("第二轮问题", prompt)
            self.assertIn("第二轮是否完成？", prompt)
            self.assertIn(str(root / "judge/agent_a/current"), prompt)
            self.assertIn(str(root / "judge/agent_a/previous"), prompt)
            self.assertIn("- 修改: call_report.py", prompt)
            self.assertIn("previous_turn_snapshot", prompt)
            self.assertNotIn("a private file body", prompt)
            self.assertEqual(context["rubric_indices"], [1])

    def test_schema_requires_every_rubric_and_rejects_extra_fields(self) -> None:
        base = {
            "schema_version": "arena.gandalf.turn.v1",
            "turn_index": 1,
            "rubric_judgments": [{
                "rubric_index": 1,
                "a": {"judgment": "是", "reason": "有证据", "evidence": ["a/report.txt"]},
                "b": {"judgment": "无法判断", "reason": "证据不足", "evidence": []},
            }],
            "turn_result": "A比B好",
            "turn_reason": "A 可验证完成。",
            "evidence_sufficient": False,
        }
        self.assertEqual(validate_turn_verdict(base, turn_index=1, rubric_indices=[1])["turn_result"], "A比B好")
        with self.assertRaises(VerdictValidationError):
            validate_turn_verdict({**base, "unexpected": True}, turn_index=1, rubric_indices=[1])
        with self.assertRaises(VerdictValidationError):
            validate_turn_verdict(base, turn_index=1, rubric_indices=[1, 2])

    def test_aggregate_marks_conflicting_turns_for_review(self) -> None:
        result = aggregate_turn_results([
            {"status": "success", "turn_index": 1, "turn_result": "A比B好", "turn_reason": "A 更完整"},
            {"status": "success", "turn_index": 2, "turn_result": "B比A好", "turn_reason": "B 更准确"},
        ])
        self.assertEqual(result["outcome"], "A和B都好")
        self.assertTrue(result["review_required"])
        self.assertEqual(result["conflicting_turns"], [2])

    def test_trajectory_index_matches_arena_status_and_captured_at_preference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def write(name: str, status: str, captured_at: str) -> None:
                (root / name).write_text(
                    json.dumps(
                        {
                            "run_status": status,
                            "captured_at": captured_at,
                            "task": {"task_id": "task-1"},
                        }
                    ),
                    encoding="utf-8",
                )

            write("task-1__20260101_000000.trajectory.json", "completed", "2026-01-01T00:00:00+00:00")
            write("task-1__20260102_000000.trajectory.json", "failed", "2026-01-02T00:00:00+00:00")
            write("task-1__20260103_000000.trajectory.json", "completed", "2026-01-03T00:00:00+00:00")

            self.assertEqual(
                _trajectory_index(root)["task-1"].name,
                "task-1__20260103_000000.trajectory.json",
            )


if __name__ == "__main__":
    unittest.main()
