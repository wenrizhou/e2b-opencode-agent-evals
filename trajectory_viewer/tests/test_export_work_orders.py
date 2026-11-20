from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import html
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlsplit
import zipfile

from trajectory_viewer.export_work_orders import (
    ExportError, export_work_orders, html_document, labels_for, scan_file,
)


def write_json(path: Path, value: dict) -> str:
    path.write_text(json.dumps(value), encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


class WorkOrderExportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.out = self.root / "export"
        self.task_path = self.root / "tasks.jsonl"
        self.battle_path = self.root / "battles.jsonl"
        self.asset_root = self.root / "task_assets" / "task-1"
        self.asset_root.mkdir(parents=True)
        for name in ("initial.txt", "later.txt"):
            (self.asset_root / name).write_text("input " + name, encoding="utf-8")
        self.task = {
            "task_id": "task-1",
            "workspace_files": [{"path": name, "sha256": hashlib.sha256((self.asset_root / name).read_bytes()).hexdigest()}
                                for name in ("initial.txt", "later.txt")],
            "turns": [
                {"idx": 1, "user_message": "question <script>bad()</script>", "attachments": []},
                {"idx": 2, "user_message": "revise", "attachments": ["later.txt"]},
            ],
            "rubrics": {
                "schema_version": "turn_rubrics.v1",
                "turns": [{"turn_index": idx, "checkpoints": [{
                    "id": f"task-1.t{idx}.c1", "question": "Is it correct?", "dimension": "task_fulfillment",
                    "yes_when": "correct", "no_when": "incorrect", "unknown_when": "no evidence",
                    "review_flags": ["needs_review"], **({"critical": True} if idx == 1 else {}),
                }]} for idx in (1, 2)],
            },
        }
        self.task_path.write_text(json.dumps(self.task) + "\n", encoding="utf-8")
        self.battle = {
            "uid": "battle-1", "task_id": "task-1", "model_a": "MiniCPM", "model_b": "Other",
            "decided_by": "judge", "outcome": "PRIVATE-LLM-VERDICT", "reason": "PRIVATE-JUDGE-REASON",
            "ruler": {"judge_model": "test-judge"}, "run_choice": {},
        }
        for side in ("a", "b"):
            path = self.root / f"{side}.trajectory.json"
            logs = []
            for idx in (1, 2):
                data = f"{side} version {idx}".encode()
                snapshot = self.root / f"{side}.snapshots" / f"turn_{idx:03d}" / "output.txt"
                snapshot.parent.mkdir(parents=True)
                snapshot.write_bytes(data)
                logs.append({
                    "idx": idx, "assistant_text": [f"first {side} <script>x</script>", f"last {side}"] if idx == 1 else [],
                    "workspace_diff": {"created": ["output.txt"] if idx == 1 else [],
                                       "modified": ["output.txt"] if idx == 2 else [],
                                       "deleted": ["gone.txt"] if idx == 2 else []},
                    "workspace_snapshot": {"files": [{"path": "output.txt", "bytes": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(), "snapshot_path": snapshot.relative_to(self.root).as_posix()}]},
                    "tools": [{"tool": "read", "output": "PRIVATE-TOOL-DETAIL"}],
                })
            raw = {
                "schema_version": "sandbox_trajectory.v1", "run_status": "completed",
                "redaction": {"applied": True}, "model": {"model_id": "default" if side == "a" else "Other"},
                "task": {key: copy.deepcopy(value) for key, value in self.task.items() if key != "rubrics"},
                "turn_logs": logs, "artifacts": {},
            }
            self.battle["run_choice"][side] = {
                "status": "completed", "path": str(path), "sha256": write_json(path, raw), "budget": 300,
            }
        self.write_battles([self.battle, dict(self.battle, uid="timeout", decided_by="failure_routing")])

    def write_battles(self, rows: list[dict]) -> None:
        self.battle_path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def change_run(self, side: str, mutate) -> None:
        choice = self.battle["run_choice"][side]
        path = Path(choice["path"])
        raw = json.loads(path.read_text())
        mutate(raw)
        choice["sha256"] = write_json(path, raw)
        self.write_battles([self.battle])

    def export(self, **kwargs) -> dict:
        return export_work_orders(battles=self.battle_path, tasks=self.task_path, out=self.out,
                                  project_root=self.root, **kwargs)

    def test_zip_matches_sample_and_keeps_alignment_private(self) -> None:
        manifest = self.export(asset_base_url="https://files.example/export/package")
        self.assertEqual((manifest["battles"], manifest["tasks"], manifest["unique_runs"]), (1, 1, 2))
        self.assertEqual(manifest["skipped"], {"failure_routing": 1})
        self.assertEqual(manifest["checkpoints_without_critical"], 1)
        self.assertEqual(len(manifest["warnings"]), 2)
        package = self.out / "package"
        exported = (package / "work_orders.jsonl").read_text()
        order = json.loads(exported)
        self.assertEqual(set(order), {"schema_version", "question_id", "title", "model_a", "model_b", "turns"})
        self.assertEqual(order["question_id"], "task-1__battle-1")
        self.assertEqual(order["model_a"], "MiniCPM")
        first, second = order["turns"]
        self.assertEqual(set(first), {"turn_index", "html", "labels", "attachments", "artifacts"})
        self.assertIn("first a", first["html"]["a"])
        self.assertIn("last a", first["html"]["a"])
        self.assertNotIn("<script>", first["html"]["q"] + first["html"]["a"])
        self.assertIn("<script>", html.unescape(first["html"]["a"]))
        self.assertEqual([x["name"] for x in first["attachments"]], ["initial.txt"])
        self.assertEqual([x["name"] for x in second["attachments"]], ["later.txt"])
        self.assertIn("later.txt", second["html"]["q"])
        self.assertEqual(first["labels"]["a"], first["labels"]["b"])
        self.assertTrue(first["labels"]["a"][0]["rubric"]["critical"])
        self.assertFalse(second["labels"]["a"][0]["rubric"]["critical"])
        self.assertNotIn("value", first["labels"]["a"][0])
        self.assertIn("gone.txt", second["html"]["a"])
        self.assertEqual(first["artifacts"]["a"][0]["source"], "")
        for side in ("a", "b"):
            for idx, turn in enumerate(order["turns"], 1):
                relative = unquote(urlsplit(turn["artifacts"][side][0]["url"]).path.removeprefix("/export/package/"))
                self.assertEqual((package / relative).read_text(), f"{side} version {idx}")
        self.assertNotIn("PRIVATE-LLM-VERDICT", exported)
        self.assertNotIn("PRIVATE-JUDGE-REASON", exported)
        self.assertNotIn("PRIVATE-TOOL-DETAIL", exported)
        alignment = json.loads((self.out / "alignment.jsonl").read_text())
        self.assertEqual(alignment["judge"]["outcome"], "PRIVATE-LLM-VERDICT")
        self.assertEqual(alignment["runs"]["a"]["raw_model"]["model_id"], "default")
        self.assertEqual(alignment["checkpoint_metadata"]["task-1.t2.c1"]["review_flags"], ["needs_review"])
        self.assertEqual(Path(manifest["zip_path"]), self.out / manifest["zip_name"])
        self.assertEqual(json.loads((self.out / "manifest.json").read_text()), manifest)
        with zipfile.ZipFile(manifest["zip_path"]) as archive:
            self.assertNotIn("alignment.jsonl", " ".join(archive.namelist()))
            self.assertEqual(archive.read("package/work_orders.jsonl").decode(), exported)

    def test_include_model_filters_exact_model_without_changing_source(self) -> None:
        source_before = self.battle_path.read_bytes()
        other = dict(self.battle, uid="battle-2", model_a="Different", model_b="Third")
        self.write_battles([self.battle, other])
        source_after = self.battle_path.read_bytes()
        manifest = self.export(include_models=("MiniCPM",), dry_run=True)
        self.assertEqual(manifest["battles"], 1)
        self.assertEqual(manifest["models"], ["MiniCPM", "Other"])
        self.assertEqual(manifest["include_models"], ["MiniCPM"])
        self.assertEqual(manifest["skipped"], {"model_filter": 1})
        self.assertEqual(self.battle_path.read_bytes(), source_after)
        self.assertNotEqual(source_before, source_after)

    def test_dry_run_checks_without_writes_and_export_is_repeatable(self) -> None:
        preview = self.export(dry_run=True)
        self.assertFalse(self.out.exists())
        for key in ("zip_name", "zip_path", "packaged_at"):
            self.assertNotIn(key, preview)
        self.export()
        with self.assertRaisesRegex(ExportError, "already exists"):
            self.export()
        other = self.root / "second"
        result = export_work_orders(battles=self.battle_path, tasks=self.task_path, out=other, project_root=self.root)
        self.assertEqual(preview["work_orders_sha256"], result["work_orders_sha256"])
        self.assertEqual((other / "package/work_orders.jsonl").read_bytes(), (self.out / "package/work_orders.jsonl").read_bytes())

    def test_same_task_multiple_opponents_has_unique_order_ids_and_shared_assets(self) -> None:
        other = dict(self.battle, uid="battle-2", model_b="Third")
        self.write_battles([self.battle, other])
        result = self.export()
        orders = [json.loads(line) for line in (self.out / "package/work_orders.jsonl").read_text().splitlines()]
        self.assertEqual(len({order["question_id"] for order in orders}), 2)
        self.assertEqual(result["files"], 6)

    def test_sample_layout_matches_urls_and_preserves_round_versions(self) -> None:
        base = "https://files.example/trajectory/export"
        utc_now = datetime(2026, 11, 12, 17, 30, 25, tzinfo=timezone.utc)
        with patch("trajectory_viewer.export_work_orders.datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz: utc_now.astimezone(tz)
            manifest = self.export(layout="sample", asset_base_url=base)
            clock.now.assert_called_once()
        self.assertEqual(manifest["zip_name"], "20261113_013025.zip")
        self.assertEqual(manifest["packaged_at"], "2026-11-13T01:30:25+08:00")
        self.assertEqual(Path(manifest["zip_path"]), self.root / "20261113_013025.zip")
        exported = (self.out / "export.jsonl").read_text()
        order = json.loads(exported)
        self.assertEqual(set(path.name for path in self.out.iterdir()), {"export.jsonl", "task-1", "task-1__battle-1"})
        self.assertEqual(order["turns"][0]["attachments"][0]["url"],
                         base + "/task-1/input/initial.txt")
        for side in ("a", "b"):
            for idx, turn in enumerate(order["turns"], 1):
                item = turn["artifacts"][side][0]
                self.assertEqual(item["name"], "output.txt")
                self.assertEqual(item["url"], base + f"/task-1__battle-1/{side}/output__turn_{idx:03d}.txt")
                relative = unquote(item["url"].removeprefix(base + "/"))
                self.assertEqual((self.out / relative).read_text(), f"{side} version {idx}")
        self.assertEqual(manifest["files"], 6)
        self.assertNotIn("PRIVATE-LLM-VERDICT", exported)
        alignment = json.loads(self.out.with_name("export.alignment.jsonl").read_text())
        self.assertEqual(alignment["judge"]["outcome"], "PRIVATE-LLM-VERDICT")
        self.assertEqual(json.loads(self.out.with_name("export.manifest.json").read_text()), manifest)
        with zipfile.ZipFile(manifest["zip_path"]) as archive:
            expected = {path.relative_to(self.root).as_posix() for path in self.out.rglob("*") if path.is_file()}
            self.assertEqual(set(archive.namelist()), expected)
            self.assertEqual(archive.read("export/export.jsonl").decode(), exported)
            self.assertIsNone(archive.testzip())

    def test_sample_layout_shares_input_files_between_battles(self) -> None:
        other = dict(self.battle, uid="battle-2", model_b="Third")
        self.write_battles([other, self.battle])
        base = "https://files.example/trajectory/export"
        manifest = self.export(layout="sample", asset_base_url=base)
        orders = [json.loads(line) for line in (self.out / "export.jsonl").read_text().splitlines()]
        self.assertNotEqual(orders[0]["question_id"], orders[1]["question_id"])
        for idx in range(2):
            first = orders[0]["turns"][idx]["attachments"][0]
            second = orders[1]["turns"][idx]["attachments"][0]
            self.assertEqual(first["url"], second["url"])
            self.assertTrue(first["url"].startswith(base + "/task-1/input/"))
        self.assertEqual(manifest["files"], 10)
        for order in orders:
            self.assertFalse((self.out / order["question_id"] / "input").exists())
            self.assertTrue((self.out / order["question_id"] / "a").is_dir())
        with zipfile.ZipFile(manifest["zip_path"]) as archive:
            inputs = [name for name in archive.namelist() if "/input/" in name]
            self.assertEqual(set(inputs), {"export/task-1/input/initial.txt", "export/task-1/input/later.txt"})

    def test_sample_layout_reuses_identical_versions(self) -> None:
        first = self.root / "a.snapshots/turn_001/output.txt"
        second = self.root / "a.snapshots/turn_002/output.txt"
        second.write_bytes(first.read_bytes())
        def update(raw):
            entry = raw["turn_logs"][1]["workspace_snapshot"]["files"][0]
            entry.update(bytes=second.stat().st_size, sha256=hashlib.sha256(second.read_bytes()).hexdigest())
        self.change_run("a", update)
        self.export(layout="sample", asset_base_url="https://files.example/trajectory/export")
        order = json.loads((self.out / "export.jsonl").read_text())
        first_item, second_item = [turn["artifacts"]["a"][0] for turn in order["turns"]]
        self.assertEqual(first_item["url"], second_item["url"])
        self.assertTrue(first_item["url"].endswith("/a/output.txt"))

    def test_sample_layout_round_suffix_does_not_overwrite_original_name(self) -> None:
        original_name = "output__turn_001.txt"
        source = self.root / "a.snapshots/turn_001" / original_name
        source.write_text("independent original file")
        def add(raw):
            log = raw["turn_logs"][0]
            log["workspace_diff"]["created"].append(original_name)
            log["workspace_snapshot"]["files"].append({
                "path": original_name, "snapshot_path": source.relative_to(self.root).as_posix(),
                "sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "bytes": source.stat().st_size,
            })
        self.change_run("a", add)
        base = "https://files.example/trajectory/export"
        self.export(layout="sample", asset_base_url=base)
        order = json.loads((self.out / "export.jsonl").read_text())
        version, original = order["turns"][0]["artifacts"]["a"]
        self.assertTrue(version["url"].endswith("/output__turn_001_2.txt"))
        self.assertTrue(original["url"].endswith("/" + original_name))
        self.assertEqual((self.out / unquote(original["url"].removeprefix(base + "/"))).read_bytes(), source.read_bytes())

    def test_per_task_limit_keeps_two_and_preserves_single_battle_tasks(self) -> None:
        task = copy.deepcopy(self.task)
        task["task_id"] = "task-2"
        for item in task["workspace_files"]:
            item["source_path"] = "task_assets/task-1/" + item["path"]
        for turn in task["rubrics"]["turns"]:
            turn["checkpoints"][0]["id"] = turn["checkpoints"][0]["id"].replace("task-1", "task-2")
        self.task_path.write_text(json.dumps(self.task) + "\n" + json.dumps(task) + "\n")
        single = copy.deepcopy(self.battle)
        single.update(task_id="task-2", uid="single")
        for side in ("a", "b"):
            raw = json.loads(Path(self.battle["run_choice"][side]["path"]).read_text())
            raw["task"] = {key: value for key, value in task.items() if key != "rubrics"}
            path = self.root / f"task-2-{side}.json"
            single["run_choice"][side].update(path=str(path), sha256=write_json(path, raw))
        rows = [dict(self.battle, uid=f"battle-{idx}") for idx in (3, 2, 1)]
        rows += [single, dict(self.battle, uid="failed", task_id="task-3", decided_by="failure_routing")]
        self.write_battles(rows)
        manifest = self.export(per_task_limit=2, layout="sample", asset_base_url="https://files.example/trajectory/export")
        orders = [json.loads(line) for line in (self.out / "export.jsonl").read_text().splitlines()]
        self.assertEqual([order["question_id"] for order in orders],
                         ["task-1__battle-1", "task-1__battle-2", "task-2__single"])
        self.assertEqual(manifest["tasks_without_eligible_battles"], ["task-3"])
        self.assertEqual(manifest["tasks_below_per_task_limit"], {"task-2": 1})
        self.assertEqual(manifest["skipped"], {"failure_routing": 1, "per_task_limit": 1})

    def test_sample_layout_requires_matching_https_base_and_keeps_existing_files(self) -> None:
        for base in ("", "http://files.example/export", "https://files.example/wrong"):
            with self.assertRaisesRegex(ExportError, "HTTPS base URL"):
                self.export(layout="sample", asset_base_url=base)
        with self.assertRaisesRegex(ExportError, "per-task limit"):
            self.export(per_task_limit=0)
        utc_now = datetime(2026, 11, 12, 17, 30, 25, tzinfo=timezone.utc)
        for name in ("export.alignment.jsonl", "export.manifest.json", "20261113_013025.zip"):
            with self.subTest(existing=name):
                companion = self.root / name
                companion.write_bytes(b"existing")
                with patch("trajectory_viewer.export_work_orders.datetime", wraps=datetime) as clock:
                    clock.now.side_effect = lambda tz: utc_now.astimezone(tz)
                    with self.assertRaisesRegex(ExportError, "already exists"):
                        self.export(layout="sample", asset_base_url="https://files.example/export")
                self.assertEqual(companion.read_bytes(), b"existing")
                self.assertFalse(self.out.exists())
                self.assertFalse(list(self.root.glob(".work-orders-*")))
                companion.unlink()

    def test_sample_layout_preserves_zip_created_during_packaging(self) -> None:
        utc_now = datetime(2026, 11, 12, 17, 30, 25, tzinfo=timezone.utc)
        destination = self.root / "20261113_013025.zip"
        original_zip_file = zipfile.ZipFile

        def competing_export(*args, **kwargs):
            destination.write_bytes(b"concurrent export")
            return original_zip_file(*args, **kwargs)

        with patch("trajectory_viewer.export_work_orders.datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz: utc_now.astimezone(tz)
            with patch("trajectory_viewer.export_work_orders.zipfile.ZipFile", side_effect=competing_export):
                with self.assertRaisesRegex(ExportError, "ZIP output already exists"):
                    self.export(layout="sample", asset_base_url="https://files.example/export")
        self.assertEqual(destination.read_bytes(), b"concurrent export")
        self.assertFalse(self.out.exists())
        self.assertFalse(self.out.with_name("export.alignment.jsonl").exists())
        self.assertFalse(self.out.with_name("export.manifest.json").exists())
        self.assertFalse(list(self.root.glob(".work-orders-*")))

    def test_literal_backslash_and_percent_filenames_have_distinct_portable_paths(self) -> None:
        names = ["word\\document.xml", "word%5Cdocument.xml"]
        def add_files(raw):
            log = raw["turn_logs"][0]
            for name in names:
                source = self.root / "a.snapshots/turn_001" / name
                source.write_text(name)
                log["workspace_diff"]["created"].append(name)
                log["workspace_snapshot"]["files"].append({
                    "path": name, "snapshot_path": source.relative_to(self.root).as_posix(),
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "bytes": source.stat().st_size,
                })
        self.change_run("a", add_files)
        self.export()
        order = json.loads((self.out / "package/work_orders.jsonl").read_text())
        entries = order["turns"][0]["artifacts"]["a"][1:]
        self.assertEqual([entry["name"] for entry in entries], names)
        paths = [unquote(entry["url"]) for entry in entries]
        self.assertEqual(len(set(paths)), 2)
        for name, path in zip(names, paths):
            self.assertNotIn("\\", path)
            self.assertEqual((self.out / "package" / path).read_text(), name)

    def test_input_and_snapshot_hash_mismatches_stop_before_writing(self) -> None:
        (self.asset_root / "initial.txt").write_text("changed")
        with self.assertRaisesRegex(ExportError, "SHA-256 mismatch"):
            self.export()
        self.assertFalse(self.out.exists())
        (self.asset_root / "initial.txt").write_text("input initial.txt")
        (self.root / "a.snapshots/turn_001/output.txt").write_text("changed")
        with self.assertRaisesRegex(ExportError, "SHA-256 mismatch"):
            self.export()

    def test_changed_trajectory_hash_is_rejected(self) -> None:
        path = Path(self.battle["run_choice"]["a"]["path"])
        path.write_text(path.read_text() + " ")
        with self.assertRaisesRegex(ExportError, "changed trajectory"):
            self.export()

    def test_existing_redaction_is_allowed_without_restoring_original_secret(self) -> None:
        original = "api_key=example-placeholder-value"
        self.task["turns"][0]["user_message"] = original
        self.task_path.write_text(json.dumps(self.task) + "\n")
        for side in ("a", "b"):
            self.change_run(side, lambda raw: raw["task"]["turns"][0].update(user_message="api_key=[REDACTED]"))
        self.export()
        text = (self.out / "package/work_orders.jsonl").read_text()
        self.assertIn("[REDACTED]", text)
        self.assertNotIn("example-placeholder-value", text)

    def test_different_queries_or_log_turns_are_rejected(self) -> None:
        self.change_run("b", lambda raw: raw["task"]["turns"][0].update(user_message="different"))
        with self.assertRaisesRegex(ExportError, "task definitions differ"):
            self.export()
        self.change_run("b", lambda raw: raw.update(task=copy.deepcopy(json.loads(Path(self.battle["run_choice"]["a"]["path"]).read_text())["task"])))
        self.change_run("b", lambda raw: raw["turn_logs"].pop())
        with self.assertRaisesRegex(ExportError, "log and rubric turns differ"):
            self.export()

    def test_final_artifact_cannot_replace_missing_earlier_snapshot(self) -> None:
        def remove_snapshot(raw):
            raw["turn_logs"][0]["workspace_snapshot"] = None
            final = self.root / "final.txt"
            final.write_text("last version")
            raw["artifacts"] = {"output.txt": "final.txt"}
        self.change_run("a", remove_snapshot)
        with self.assertRaisesRegex(ExportError, "version is unavailable at turn 1"):
            self.export()

    def test_legacy_final_artifact_and_modified_input_source(self) -> None:
        def legacy_final(raw):
            raw["turn_logs"][1]["workspace_snapshot"] = None
            raw["turn_logs"][1]["workspace_diff"]["modified"] = ["initial.txt"]
            (self.root / "modified.txt").write_text("modified input")
            raw["artifacts"] = {"initial.txt": "modified.txt"}
        self.change_run("a", legacy_final)
        self.export()
        order = json.loads((self.out / "package/work_orders.jsonl").read_text())
        self.assertEqual(order["turns"][1]["artifacts"]["a"][0]["source"], "initial.txt")

    def test_no_redaction_marker_or_unsafe_paths_are_rejected(self) -> None:
        self.change_run("a", lambda raw: raw.update(redaction={}))
        with self.assertRaisesRegex(ExportError, "redaction"):
            self.export()
        self.change_run("a", lambda raw: raw.update(redaction={"applied": True}))
        self.change_run("a", lambda raw: raw["turn_logs"][0]["workspace_diff"].update(created=["../escape.txt"]))
        with self.assertRaisesRegex(ExportError, "unsafe relative"):
            self.export()

    def test_duplicate_battle_and_invalid_url_are_rejected(self) -> None:
        self.write_battles([self.battle, self.battle])
        with self.assertRaisesRegex(ExportError, "duplicate battle"):
            self.export()
        with self.assertRaisesRegex(ExportError, "base URL"):
            self.export(asset_base_url="https://files.example/path?token=example")

    def test_credentials_in_reply_and_zipped_file_fail_closed(self) -> None:
        secret = "sk-" + "example" * 4
        self.change_run("a", lambda raw: raw["turn_logs"][0].update(assistant_text=[secret]))
        with self.assertRaisesRegex(ExportError, "possible credential") as raised:
            self.export()
        self.assertNotIn(secret, str(raised.exception))
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("word/document.xml", secret)
        with self.assertRaisesRegex(ExportError, "possible credential"):
            scan_file(payload.getvalue())

    def test_text_asset_is_redacted_in_copy_and_source_hash_is_preserved(self) -> None:
        secret = "sk-" + "example" * 4
        source = self.root / "a.snapshots/turn_001/output.txt"
        source.write_text("value=" + secret)
        def update_snapshot(raw):
            entry = raw["turn_logs"][0]["workspace_snapshot"]["files"][0]
            entry.update(bytes=source.stat().st_size, sha256=hashlib.sha256(source.read_bytes()).hexdigest())
        self.change_run("a", update_snapshot)
        result = self.export()
        self.assertIn(secret, source.read_text())
        self.assertEqual(len(result["redacted_assets"]), 1)
        target = self.out / "package" / result["redacted_assets"][0]["relative_path"]
        self.assertEqual(target.read_text(), "value=[REDACTED]")
        order = json.loads((self.out / "package/work_orders.jsonl").read_text())
        self.assertEqual(order["turns"][0]["artifacts"]["a"][0]["size"], target.stat().st_size)

    def test_binary_asset_credential_is_not_silently_removed(self) -> None:
        source = self.root / "a.snapshots/turn_001/output.txt"
        source.write_bytes(b"\0" + ("sk-" + "example" * 4).encode())
        with self.assertRaisesRegex(ExportError, "binary asset"):
            self.export()
        self.assertFalse(self.out.exists())

    def test_mapping_defaults_do_not_invent_criticality_and_html_is_escaped(self) -> None:
        checkpoint = self.task["rubrics"]["turns"][1]["checkpoints"][0]
        single, notes = labels_for([checkpoint])
        self.assertFalse(single["rubric"]["critical"])
        self.assertEqual(single["rubric"]["criteria"], {"yes": "correct", "no": "incorrect", "unknown": "no evidence"})
        self.assertEqual(single["order"], 10)
        self.assertEqual(notes, {"tag_type": "text_box", "tag_id": "task-1.t2.c1.notes",
                                 "view_name": "备注", "required": False, "display": "true",
                                 "order": 11, "default_value_option": "no",
                                 "default_value": "", "value": "", "is_global": False})
        self.assertEqual([item["tag_type"] for item in labels_for([checkpoint, checkpoint])],
                         ["single", "text_box", "single", "text_box"])
        self.assertEqual([item["order"] for item in labels_for([checkpoint, checkpoint])],
                         [10, 11, 20, 21])
        self.assertIn("&lt;iframe&gt;", html_document("<iframe>"))
        checkpoint.pop("yes_when")
        with self.assertRaisesRegex(ExportError, "missing a judgment criterion"):
            labels_for([checkpoint])


if __name__ == "__main__":
    unittest.main()
