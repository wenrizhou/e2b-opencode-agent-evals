"""Admission must preserve the baseline, first runs, evidence and resume behavior."""
import copy
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import add_model as admission
from build_diagnostics import select_runs, summarize
from build_leaderboard import build_report, export_report, load_pool
import model_report_automation
import classify_loss_reasons
import category_report_writer


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.out = self.root / "output"
        self.image = "registry/image@sha256:" + "a" * 64
        self.calls = []
        self.report_calls = []
        self.task_path = self.root / "tasks.jsonl"
        self.tasks = [dict(schema_version="sandbox_task.v1", task_id=f"t{i}", workspace_files=[],
                           turns=[dict(idx=1, user_message="Create the file.", attachments=[])]) for i in range(3)]
        self.task_path.write_text("".join(json.dumps(t) + "\n" for t in self.tasks))
        cfg = admission.load_config(admission.ARENA / "config.json")
        cfg["judge"].update(model="offline-judge", base_url_env="ADMISSION_TEST_URL", api_key_env="ADMISSION_TEST_KEY")
        cfg["dataset"]["tasks_with_rubrics"] = str(self.root / "rubrics.jsonl")
        self.cfg = cfg
        self.config_path = self.root / "config.json"
        self.config_path.write_text(json.dumps(cfg))
        rubrics = [dict(t, rubrics=dict(review_status="reviewed", turns=[dict(turn_index=1, checkpoints=[dict(question="File created?")])])) for t in self.tasks]
        (self.root / "rubrics.jsonl").write_text("".join(json.dumps(t) + "\n" for t in rubrics))
        selected = {}
        for name in ("A", "B", "New"):
            directory = self.root / name
            directory.mkdir()
            for t in self.tasks:
                self.run_file(directory, name, t)
            if name != "New":
                selected[name] = select_runs(directory, {t["task_id"] for t in self.tasks})[0]
        self.baseline_manifest = dict(schema_version="agent_arena_run_selection.v1", selected=selected,
            retries={m: {} for m in selected}, audit={m: {} for m in selected},
            sources=[dict(path=str(self.task_path), sha256=admission.generation.file_sha256(self.task_path))])
        self.manifest_path = self.root / "run_manifest.json"
        self.manifest_path.write_text(json.dumps(self.baseline_manifest))
        self.ruler = dict(judge_model="offline-judge", criteria_mode="task_rubric",
            prompt_sha256=admission.generation.file_sha256(admission.ARENA / cfg["judge"]["prompt_template"]))
        rows = [dict(uid=f"old-{i}", task_id=t["task_id"], model_a="A", model_b="B", rubric_draft=False,
                     outcome=outcome, decided_by="judge", ruler=self.ruler, reason="Missing file.",
                     run_choice={"a": selected["A"][t["task_id"]], "b": selected["B"][t["task_id"]]})
                for i, (t, outcome) in enumerate(zip(self.tasks, ("A比B好", "B比A好", "A和B都好")))]
        self.battles_path = self.root / "battles.jsonl"
        self.battles_path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.baseline_rows = rows
        self.board = build_report(load_pool([self.battles_path]), cfg)
        export_report(self.board, self.root / "leaderboard")
        diagnostic = summarize(selected, {}, {t["task_id"] for t in self.tasks})
        diagnostic.update(policy=dict(selection="first_300s", main_budget_seconds=300, retry_budget_seconds=600,
                                     excluded_tasks={}, notes=["Historical endpoint limits not verified."]),
                          battle_pool_sha256=self.board["metadata"]["battle_pool_sha256"])
        (self.root / "diagnostics.json").write_text(json.dumps(diagnostic))
        labels = self.root / "labels"
        labels.mkdir()
        event = dict(event_id="t0::turn_1", task_id="t0", turn_idx=1, include_in_denominator=True,
                     user_message_sha256=admission.metrics.digest(b"Create the file."), correction_requirements=["Create the file."])
        (labels / "correction_events.jsonl").write_text(json.dumps(event) + "\n")
        (labels / "manifest.json").write_text(json.dumps(dict(source_sha256=admission.generation.file_sha256(self.task_path),
            files={"correction_events.jsonl": admission.generation.file_sha256(labels / "correction_events.jsonl")},
            task_count=3, fixed_denominator=1, fixed_denominator_candidate=1, excluded_tasks={})))
        post = dict(tasks=str(self.task_path), correction_labels=str(labels), judge_config=str(self.config_path))
        (self.root / "post.json").write_text(json.dumps(post))
        base = dict(leaderboard="leaderboard/leaderboard.json", battles=["battles.jsonl"],
                    run_manifest="run_manifest.json", diagnostics="diagnostics.json", tasks="tasks.jsonl",
                    behavior_metrics="baseline_metrics/behavior_metrics.json", full_archives=[])
        (self.root / "baseline.json").write_text(json.dumps(base))
        self.spec = dict(baseline_report_spec="baseline.json", postprocess_spec="post.json", config="config.json",
            model=dict(name="New", model_id="New", base_url_env="NEW_TEST_URL", api_key_env="NEW_TEST_KEY",
                       connection_mode="direct", supported_context=32768), trajectory_dir="New", workers=2,
            report_analysis=dict(model="offline-report-strong", endpoint="https://report.invalid/v1/messages",
                                 api_key_env="REPORT_TEST_KEY"))
        self.spec_path = self.root / "new.json"
        self.spec_path.write_text(json.dumps(self.spec))
        patch.dict(os.environ, {"ADMISSION_TEST_URL": "https://example.invalid/v1", "ADMISSION_TEST_KEY": "offline-placeholder"}).start()
        self.addCleanup(patch.stopall)

    def run_file(self, directory, model, task, status="completed", retry=False, stamp="120000"):
        stem = task["task_id"] + "__20261014_" + stamp + ("__retry1" if retry else "")
        suffix = ".trajectory.json" if status == "completed" else ".failure.json"
        record = dict(schema_version="sandbox_trajectory.v1", task=task, run_status=status,
            model={"model_id": model}, sandbox=dict(image=self.image, opencode_version="1.18.16"),
            model_transport={"type": "direct"}, redaction={"applied": True},
            turn_logs=[dict(idx=1, assistant_text=[model + " created the file."], tools=[], finishes=[{"finish": "stop"}],
                            workspace_diff={}, workspace_snapshot={})],
            messages=[dict(info={"role": "assistant", "finish": "stop"}, parts=[])], tool_usage={}, artifacts={})
        if status != "completed":
            record["error"] = {"type": "TurnTimeoutError"}
        path = directory / (stem + suffix)
        path.write_text(json.dumps(record))
        (directory / (stem + ".run.log")).write_text("turn_wait_s=" + ("600" if retry else "300") + "\n")
        return path

    def judge(self, prompt, **kwargs):
        self.calls.append(prompt)
        if "\n\n" in prompt:
            try:
                packet = json.loads(prompt.rsplit("\n\n", 1)[1])
            except ValueError:
                packet = None
        else:
            packet = None
        if packet and "taxonomy" in packet:
            answer = dict(valid=True, reason="Missing file.", mentions=[dict(category="F01", quote="Missing file.")])
        elif packet and "kind" in packet:
            if packet["kind"] == "steerability":
                answer = dict(outcome="implemented", reason="Created the file.")
            elif packet["kind"] == "loss_reasons":
                answer = dict(valid=True, reason="Missing file.", mentions=[dict(category="artifact_problem", quote="Missing file.")])
            else:
                raise AssertionError("unexpected metric request " + packet["kind"])
        elif packet and "evidence" in packet:
            refs = packet["evidence"]
            if "# 模型评测报告：赛道能力分析" in prompt:
                groups = packet["context"]["groups"]
                keys = ["dimension:" + groups[k][0]["code"] for k in ("strengths", "weaknesses") if groups[k]]
                keys = keys or ["track_overview"]
                answer = dict(text="Track observations describe this run only.", evidence=[
                    dict(id=key, quote=next(e["text"].splitlines()[0] for e in refs if e["id"] == key))
                    for key in keys])
            elif any(e["id"].startswith("focus:") for e in refs):
                claims = []
                for side in ("focus", "opponent"):
                    item = next(e for e in refs if e["id"].startswith(side + ":") and e["id"].endswith(":assistant"))
                    claims.append(dict(text="The response claims delivery.", evidence=[dict(id=item["id"], quote=item["text"])]))
                answer = dict(title="Delivery comparison", boundary="Fixture evidence only.", claims=claims)
            else:
                item = next(e for e in refs if e["id"] == "ranking")
                claim = dict(text="The ranking is descriptive.", evidence=[dict(id="ranking", quote=item["text"].splitlines()[0])])
                answer = dict(sections={k: claim for k in ("ranking", "opponents", "behavior", "reasons", "wins")},
                              conclusions=[dict(title="Ranking", source="ranking", **claim), dict(title="Coverage", source="behavior", **claim)])
                if any(e["id"] == "track_analysis" for e in refs):
                    items = [next(e for e in refs if e["id"] == "track_analysis"),
                             next(e for e in refs if e["id"].startswith("dimension:"))]
                    answer["dimension_summary"] = dict(text="Track strengths and improvement areas are descriptive.",
                        evidence=[dict(id=e["id"], quote=e["text"].splitlines()[0]) for e in items])
        else:
            answer = dict(result="A比B好", reason="Missing file.")
        return dict(content=json.dumps(answer), usage={"total_tokens": 1})

    def mocks(self):
        stack = ExitStack()
        stack.enter_context(patch.object(admission.metrics, "call_judge", side_effect=self.judge))
        stack.enter_context(patch.object(model_report_automation, "call_judge", side_effect=self.judge))
        stack.enter_context(patch.object(category_report_writer, "credentials", return_value="report-placeholder"))
        stack.enter_context(patch.object(category_report_writer, "call_messages", side_effect=self.report_judge))
        return stack

    def report_judge(self, prompt, *, cfg, api_key):
        self.report_calls.append(dict(prompt=prompt, cfg=cfg, api_key=api_key))
        return self.judge(prompt)

    def plan(self):
        return admission.prepare(self.spec_path, self.out)

    def test_preview_uses_actual_baseline_and_writes_nothing(self):
        with patch.object(admission.metrics, "resolve_credentials", side_effect=AssertionError("credentials loaded")), \
                patch.object(category_report_writer, "credentials", side_effect=AssertionError("report credentials loaded")):
            with patch("sys.stdout", new=io.StringIO()):
                self.assertEqual(admission.main(["--spec", str(self.spec_path), "--out", str(self.out)]), 0)
        self.assertFalse(self.out.exists())

    def test_report_configuration_defaults_and_validation_are_independent_of_judge(self):
        self.spec.pop("report_analysis")
        self.spec_path.write_text(json.dumps(self.spec))
        settings = self.plan()["report_analysis"]
        self.assertEqual(settings, admission.REPORT_DEFAULTS)
        self.assertNotEqual(settings["model"], self.cfg["judge"]["model"])
        for change in (dict(api_key="dummy-private-value"), dict(api_key_env="invalid-name"),
                       dict(endpoint="https://example.invalid/v1/chat/completions"),
                       dict(endpoint="https://example.invalid/v1/messages?key=dummy-private-value"),
                       dict(model=""), dict(workers=0), dict(max_tokens=True),
                       dict(summary_max_tokens=0), dict(timeout=float("nan")), dict(max_retries=-1)):
            with self.subTest(change=change):
                self.spec["report_analysis"] = change
                self.spec_path.write_text(json.dumps(self.spec))
                with self.assertRaises(ValueError):
                    self.plan()

    def test_presentation_and_report_switches_require_booleans(self):
        original = copy.deepcopy(self.spec)
        for key in ("mark_as_new", "generate_report"):
            for value in ("false", 0, None):
                with self.subTest(key=key, value=value):
                    self.spec = dict(original, **{key: value})
                    self.spec_path.write_text(json.dumps(self.spec))
                    with self.assertRaisesRegex(ValueError, key + " must be a boolean"):
                        self.plan()

    def test_regular_participant_updates_all_board_analysis_and_can_be_next_baseline(self):
        self.classified_catalog()
        self.spec.update(mark_as_new=False, generate_report=False)
        self.spec.pop("report_analysis")
        self.spec_path.write_text(json.dumps(self.spec))
        original = self.battles_path.read_bytes()
        with self.mocks(), \
                patch.object(admission, "focused_report", side_effect=AssertionError("report invoked")), \
                patch.object(category_report_writer, "credentials", side_effect=AssertionError("report credentials loaded")):
            plan = self.plan()
            self.assertIsNone(plan["report_analysis"])
            with patch("sys.stdout", new=io.StringIO()) as stdout:
                self.assertEqual(admission.main(["--spec", str(self.spec_path), "--out", str(self.out)]), 0)
            preview = json.loads(stdout.getvalue())
            self.assertNotIn("report", preview["stages"])
            self.assertIsNone(preview["report_analysis"])
            self.assertEqual(admission.execute(plan, True), 0)
            count = len(self.calls)
            self.assertEqual(admission.execute(self.plan(), False), 0)
            self.assertEqual(len(self.calls), count)
        self.assertEqual(self.report_calls, [])
        self.assertEqual(self.battles_path.read_bytes(), original)
        self.assertFalse((self.out / "model_report").exists())
        self.assertFalse((self.out / "model_report_spec.json").exists())
        state = admission.read(self.out / "pipeline.json")
        self.assertEqual(state["status"], "complete")
        self.assertEqual(state["stages"]["report"]["status"], "skipped")
        self.assertNotIn("report", state["endpoint_sha256"])
        page = (self.out / "leaderboard/leaderboard.html").read_text()
        self.assertNotIn('id="model-report-link"', page)
        data = json.loads(page.split('<script id="data" type="application/json">')[1].split('</script>')[0])
        self.assertFalse(any(m["is_new"] for m in data["models"]))
        self.assertEqual(data["metadata"]["run_policy"]["incremental_model"], "New")
        for section in (data["diagnostics"], data["behavior_metrics"]):
            self.assertEqual(set(section["models"]), {"A", "B", "New"})
        self.assertEqual(data["behavior_metrics"]["models"]["New"]["loss_reasons"]["status"], "complete")
        self.assertEqual(data["dimensions"]["summary"]["battles"], 9)
        for source in ("all", "judge"):
            rows = data["dimensions"]["dimensions"][0]["rows"][source]
            self.assertEqual({r["model"] for r in rows}, {"A", "B", "New"})
            self.assertEqual(next(r for r in rows if r["model"] == "New")["total"], 6)
            self.assertFalse(any(r["is_new"] for r in rows))
        baseline = admission.read(self.out / "baseline_spec.json")
        self.assertEqual(baseline["classification_tasks"], str(self.root / "classification/tasks.jsonl"))
        directory = self.root / "Next"
        directory.mkdir()
        for task in self.tasks:
            self.run_file(directory, "Next", task)
        self.spec.update(baseline_report_spec=str(self.out / "baseline_spec.json"), trajectory_dir="Next")
        self.spec["model"].update(name="Next", model_id="Next")
        self.spec_path = self.root / "next.json"
        self.spec_path.write_text(json.dumps(self.spec))
        next_out = self.root / "next_output"
        with self.mocks(), patch.object(admission, "focused_report", side_effect=AssertionError("report invoked")):
            plan = admission.prepare(self.spec_path, next_out)
            self.assertEqual(set(plan["models"]), {"A", "B", "New"})
            self.assertEqual(admission.execute(plan, True), 0)
        self.assertEqual(len(admission.metrics.read_rows(next_out / "battles.jsonl")), 18)
        board = admission.read(next_out / "leaderboard/leaderboard.json")
        self.assertEqual({r["model"] for r in board["rows_fit"]}, {"A", "B", "New", "Next"})
        imports = admission.read(next_out / "metrics/cache_imports.json")
        self.assertGreater(imports["reusable"], 0)

    def test_disabled_report_stop_is_rejected_before_writes(self):
        self.spec["generate_report"] = False
        self.spec_path.write_text(json.dumps(self.spec))
        with self.assertRaisesRegex(ValueError, "stop stage is disabled"):
            admission.execute(self.plan(), False, "report")
        self.assertFalse(self.out.exists())

    def test_regular_participant_can_generate_a_report_without_new_model_labels(self):
        self.spec["mark_as_new"] = False
        self.spec_path.write_text(json.dumps(self.spec))
        with self.mocks():
            self.assertEqual(admission.execute(self.plan(), True), 0)
        report = admission.read(self.out / "model_report/report.json")
        self.assertFalse(report["focus"]["is_new"])
        self.assertFalse(any(m["is_new"] for m in report["models"]))
        self.assertIn("在本模型参与", report["editorial"]["case_policy"])

    def test_category_selection_ignores_legacy_case_limit(self):
        self.spec["case_limit"] = 1
        self.spec_path.write_text(json.dumps(self.spec))
        def two_categories(prompt, **kwargs):
            result = self.judge(prompt, **kwargs)
            answer = json.loads(result["content"])
            if answer.get("mentions"):
                answer["mentions"].append(dict(category="instruction_missed", quote="Missing file."))
                result["content"] = json.dumps(answer)
            return result
        with self.mocks(), patch.object(admission.metrics, "call_judge", side_effect=two_categories):
            self.assertEqual(admission.execute(self.plan(), True), 0)
        report = admission.read(self.out / "model_report/report.json")
        self.assertEqual(len(report["cases"]), 2)
        self.assertEqual(len({case["battle_uid"] for case in report["cases"]}), 2)
        self.assertEqual({case["target_category"] for case in report["cases"]},
                         {"artifact_problem", "instruction_missed"})

    def test_pending_synthesis_resumes_report_only_without_judge_credentials(self):
        self.classified_catalog()
        with self.mocks():
            self.assertEqual(admission.execute(self.plan(), True, "html"), 0)
        plan = self.plan()
        for filename in ("export_category_report.py", "category_report_writer.py", "track_report_analysis.py",
                         "prompts/zh/model_report_case_v1.md", "prompts/zh/model_report_track_v1.md",
                         "prompts/zh/model_report_summary_v1.md"):
            self.assertIn(str(admission.ARENA / filename), plan["inputs"])
        env = {key: value for key, value in os.environ.items()
               if key not in ("ADMISSION_TEST_URL", "ADMISSION_TEST_KEY")}
        def fail_summary(prompt, **kwargs):
            if "# 模型评测报告：综合分析" in prompt:
                raise RuntimeError("private report failure")
            return self.report_judge(prompt, **kwargs)
        with patch.dict(os.environ, env, clear=True), self.mocks(), \
                patch.object(category_report_writer, "call_messages", side_effect=fail_summary):
            self.assertEqual(admission.execute(plan, True), 3)
        self.assertEqual(admission.read(self.out / "pipeline.json")["stages"]["report"]["status"], "pending")
        report = admission.read(self.out / "model_report/report.json")
        self.assertTrue(report["analysis_generation"]["track_complete"])
        self.assertFalse(report["analysis_generation"]["summary_complete"])
        archives = [self.out / "model_report" / name / "analyses.jsonl"
                    for name in ("analysis_cache", "track_analysis_cache")]
        before = [path.read_bytes() for path in archives]
        self.report_calls.clear()
        with patch.object(category_report_writer, "credentials", side_effect=AssertionError("offline credentials")), \
                patch.object(category_report_writer, "call_messages", side_effect=AssertionError("offline network")):
            self.assertEqual(admission.execute(plan, False), 3)
        with patch.dict(os.environ, env, clear=True), self.mocks():
            self.assertEqual(admission.execute(plan, True), 0)
        self.assertEqual(len(self.report_calls), 1)
        self.assertIn("# 模型评测报告：综合分析", self.report_calls[0]["prompt"])
        self.assertEqual([path.read_bytes() for path in archives], before)
        self.assertNotIn("private report failure",
                         (self.out / "model_report/summary_analysis_cache/analyses.jsonl").read_text())

    def test_report_passes_own_budgets_and_resolved_env_files(self):
        self.classified_catalog()
        self.spec["report_analysis"].update(workers=1, max_tokens=4096, summary_max_tokens=12288,
                                            timeout=15, max_retries=0, max_input_chars=170000)
        self.spec["env_files"] = ["report.local.env"]
        self.spec_path.write_text(json.dumps(self.spec))
        with self.mocks(), patch.object(category_report_writer, "credentials", return_value="custom-placeholder") as credentials:
            self.assertEqual(admission.execute(self.plan(), True), 0)
        cfg, files = credentials.call_args.args
        self.assertEqual(files, [self.root / "report.local.env"])
        self.assertEqual(cfg["api_key_env"], "REPORT_TEST_KEY")
        self.assertEqual(cfg["timeout"], 15)
        self.assertEqual(cfg["max_retries"], 0)
        self.assertEqual([call["cfg"]["max_tokens"] for call in self.report_calls], [4096, 4096, 12288])

    def test_entire_pipeline_refits_all_models_and_resumes_without_calls(self):
        original = self.battles_path.read_bytes()
        with self.mocks():
            plan = self.plan()
            self.assertEqual(admission.execute(plan, True), 0)
            count = len(self.calls)
            self.assertGreater(count, 6)
            self.assertEqual(admission.execute(self.plan(), True), 0)
            self.assertEqual(len(self.calls), count)
        self.assertEqual(self.battles_path.read_bytes(), original)
        combined = admission.metrics.read_rows(self.out / "battles.jsonl")
        self.assertEqual(len(combined), 9)
        self.assertEqual(combined[:3], self.baseline_rows)
        self.assertTrue(all("New" in (r["model_a"], r["model_b"]) for r in combined[3:]))
        new_board = admission.read(self.out / "leaderboard/leaderboard.json")
        self.assertEqual({r["model"] for r in new_board["rows_fit"]}, {"A", "B", "New"})
        page = (self.out / "leaderboard/leaderboard.html").read_text()
        self.assertIn("behavior_metrics", page)
        embedded = page.split('<script id="data" type="application/json">')[1].split('</script>')[0]
        self.assertEqual([m["model"] for m in json.loads(embedded)["models"] if m["is_new"]], ["New"])
        self.assertEqual(admission.read(self.out / "leaderboard/leaderboard.json")["metadata"]["run_policy"]["incremental_models"], ["New"])
        report = admission.read(self.out / "model_report/report.json")
        self.assertFalse(report["new_model_demo"])
        self.assertEqual(report["analysis_generation"]["status"], "complete")
        self.assertEqual(report["source_audit"]["schema_version"], "agent_arena_report_sources.v1")
        self.assertEqual(sum(x["unresolved"] for x in report["source_audit"]["behavior"].values()), 0)
        self.assertEqual(report["analysis_generation"]["model"], "offline-report-strong")
        self.assertEqual(report["analysis_generation"]["api_type"], "anthropic_messages")
        self.assertEqual(report["case_selection"]["policy"].split(';')[0], "Maximum category/battle matching")
        self.assertTrue(all(call["cfg"]["model"] == "offline-report-strong" for call in self.report_calls))
        self.assertTrue(all(call["cfg"]["endpoint"] == "https://report.invalid/v1/messages" for call in self.report_calls))
        self.assertEqual(admission.read(self.out / "pipeline.json")["endpoint_sha256"]["report"],
                         admission.metrics.digest(b"https://report.invalid/v1/messages"))

    def test_sequential_admissions_keep_previous_badges_for_regular_participant(self):
        think = "MiniCPM5-Think"
        nothink = "MiniCPM5-NoThink"
        shared_model_id = "MiniCPM5-checkpoint"
        # The starting baseline's singular field describes a historical
        # admission; only the two newly admitted modes should receive badges.
        diagnostics_path = self.root / "diagnostics.json"
        diagnostics = admission.read(diagnostics_path)
        diagnostics["policy"].update(incremental_model="B", mark_as_new=True)
        diagnostics_path.write_text(json.dumps(diagnostics))
        original_battles = self.battles_path.read_bytes()
        self.spec.update(mark_as_new=True, generate_report=False, trajectory_dir=think)
        self.spec.pop("report_analysis")
        self.spec["model"].update(name=think, model_id=shared_model_id)
        for name in (think, nothink):
            directory = self.root / name
            directory.mkdir()
            for task in self.tasks:
                self.run_file(directory, shared_model_id, task)
        self.spec_path.write_text(json.dumps(self.spec))
        with self.mocks():
            self.assertEqual(admission.execute(self.plan(), True), 0)
        first_board_path = self.out / "leaderboard/leaderboard.json"
        first_board = first_board_path.read_bytes()
        first_policy = json.loads(first_board)["metadata"]["run_policy"]
        self.assertEqual(first_policy["incremental_models"], [think])

        self.spec.update(baseline_report_spec=str(self.out / "baseline_spec.json"),
                         trajectory_dir=nothink)
        self.spec["model"].update(name=nothink)
        self.spec_path = self.root / "nothink.json"
        self.spec_path.write_text(json.dumps(self.spec))
        next_out = self.root / "nothink_output"
        with self.mocks():
            self.assertEqual(admission.execute(admission.prepare(self.spec_path, next_out), True), 0)
        policy = admission.read(next_out / "leaderboard/leaderboard.json")["metadata"]["run_policy"]
        self.assertEqual(policy["incremental_model"], nothink)
        self.assertEqual(policy["incremental_models"], [think, nothink])
        page = (next_out / "leaderboard/leaderboard.html").read_text()
        data = json.loads(page.split('<script id="data" type="application/json">')[1].split('</script>')[0])
        self.assertEqual({m["model"] for m in data["models"] if m["is_new"]}, {think, nothink})
        self.assertEqual({m["model"] for m in data["models"]}, {"A", "B", think, nothink})

        regular = "Regular"
        directory = self.root / regular
        directory.mkdir()
        for task in self.tasks:
            self.run_file(directory, regular, task)
        self.spec.update(baseline_report_spec=str(next_out / "baseline_spec.json"),
                         trajectory_dir=regular, mark_as_new=False)
        self.spec["model"].update(name=regular, model_id=regular)
        self.spec_path = self.root / "regular.json"
        self.spec_path.write_text(json.dumps(self.spec))
        regular_out = self.root / "regular_output"
        with self.mocks():
            self.assertEqual(admission.execute(admission.prepare(self.spec_path, regular_out), True), 0)
        policy = admission.read(regular_out / "leaderboard/leaderboard.json")["metadata"]["run_policy"]
        self.assertEqual(policy["incremental_model"], regular)
        self.assertFalse(policy["mark_as_new"])
        self.assertEqual(policy["incremental_models"], [think, nothink])
        page = (regular_out / "leaderboard/leaderboard.html").read_text()
        data = json.loads(page.split('<script id="data" type="application/json">')[1].split('</script>')[0])
        self.assertEqual({m["model"] for m in data["models"] if m["is_new"]}, {think, nothink})
        self.assertEqual({m["model"] for m in data["models"]}, {"A", "B", think, nothink, regular})
        self.assertEqual(first_board_path.read_bytes(), first_board)
        self.assertEqual(self.battles_path.read_bytes(), original_battles)
        self.assertEqual(self.report_calls, [])

    def test_first_timeout_stays_in_main_board_and_retry_is_separate(self):
        directory = self.root / "New"
        first = directory / "t0__20261014_120000.trajectory.json"
        first.unlink()
        self.run_file(directory, "New", self.tasks[0], status="failed")
        self.run_file(directory, "New", self.tasks[0], retry=True, stamp="121000")
        self.run_file(directory, "New", self.tasks[0], stamp="130000")
        with self.mocks():
            self.assertEqual(admission.execute(self.plan(), True, "leaderboard"), 0)
        manifest = admission.read(self.out / "run_manifest.json")
        self.assertEqual(manifest["selected"]["New"]["t0"]["status"], "failed")
        diag = admission.read(self.out / "diagnostics.json")["models"]["New"]
        self.assertEqual(diag["metrics"]["turn_timeout"]["count"], 1)
        self.assertEqual(diag["recovery"]["completed"], 1)
        rows = [r for r in admission.metrics.read_rows(self.out / "battles.jsonl") if r["task_id"] == "t0" and "New" in (r["model_a"], r["model_b"])]
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["decided_by"] for r in rows}, {"failure_routing"})

    def test_current_reason_taxonomy_reaches_metrics_html_and_report(self):
        taxonomy_path = self.root / "taxonomy.json"
        taxonomy_path.write_bytes((admission.ARENA / "reason_taxonomy_v2.json").read_bytes())
        post_path = self.root / "post.json"
        post = admission.read(post_path)
        post["reason_taxonomy"] = "taxonomy.json"
        post_path.write_text(json.dumps(post))
        with self.mocks():
            plan = self.plan()
            self.assertIn(str(taxonomy_path), plan["inputs"])
            self.assertIn(str(admission.ARENA / "prompts/judge_loss_reasons_v2.md"), plan["inputs"])
            self.assertEqual(admission.execute(plan, True), 0)
        generated = admission.read(self.out / "postprocess_spec.json")
        self.assertEqual(generated["reason_taxonomy"], str(taxonomy_path))
        summary = admission.read(self.out / "metrics/behavior_metrics.json")
        self.assertEqual(summary["reason_taxonomy"]["version"], "loser_reasons_16_v2")
        self.assertEqual(len(summary["category_labels"]), 16)
        report = admission.read(self.out / "model_report/report.json")
        self.assertEqual(report["analysis_generation"]["status"], "complete")
        self.assertEqual(report["behavior_metrics"]["category_labels"], summary["category_labels"])
        self.assertEqual([case["target_category"] for case in report["cases"]], ["F01"])
        taxonomy = admission.read(taxonomy_path)
        taxonomy["categories"][0]["definition"] += " Revised."
        taxonomy_path.write_text(json.dumps(taxonomy))
        with self.assertRaisesRegex(ValueError, "inputs changed"):
            admission.execute(self.plan(), False)

    def classified_catalog(self):
        directory = self.root / "classification"
        directory.mkdir()
        category = dict(code="P01", scenario_domain="Personal", task_direction="Planning")
        (directory / "taxonomy.json").write_text(json.dumps([category]))
        classified = [dict(task, classification_version="reviewed-v1",
                           classification=dict(task_id=task["task_id"], primary_code=category["code"],
                                               scenario_domain=category["scenario_domain"], task_direction=category["task_direction"]))
                      for task in self.tasks]
        path = directory / "tasks.jsonl"
        path.write_text("".join(json.dumps(task) + "\n" for task in classified))
        self.spec["classification_tasks"] = "classification/tasks.jsonl"
        self.spec_path.write_text(json.dumps(self.spec))
        return path, directory / "taxonomy.json"

    def test_optional_classification_reaches_html_report_and_input_audit(self):
        classified, taxonomy = self.classified_catalog()
        with self.mocks():
            plan = self.plan()
            for path in (classified, taxonomy, admission.ARENA / "dimension_section.html"):
                self.assertIn(str(path), plan["inputs"])
            self.assertEqual(admission.execute(plan, True), 0)
        generated = admission.read(self.out / "model_report_spec.json")
        self.assertEqual(generated["classification_tasks"], str(classified))
        self.assertEqual(generated["classification_taxonomy"], str(taxonomy))
        page = (self.out / "leaderboard/leaderboard.html").read_text()
        data = json.loads(page.split('<script id="data" type="application/json">')[1].split('</script>')[0])
        report = admission.read(self.out / "model_report/report.json")
        for document in (data, report):
            self.assertEqual(document["dimensions"]["summary"]["battles"], 9)
            self.assertEqual(document["dimensions"]["models"], [m["model"] for m in document["models"]])
            self.assertEqual(document["dimensions"]["dimensions"][0]["task_count"], 3)
        self.assertIn(str(classified), {item["path"] for item in report["report_sources"]})
        self.assertIn(str(taxonomy), {item["path"] for item in report["report_sources"]})
        self.assertEqual(report["track_analysis"]["status"], "complete")
        self.assertTrue(report["analysis_generation"]["track_complete"])
        self.assertIn("dimension_summary", report["editorial"])
        stages = ["case" if "# 模型评测报告：案例分析" in c["prompt"] else
                  "track" if "# 模型评测报告：赛道能力分析" in c["prompt"] else "summary"
                  for c in self.report_calls]
        self.assertEqual(stages, ["case", "track", "summary"])
        self.assertEqual([c["cfg"]["max_tokens"] for c in self.report_calls], [8192, 8192, 16384])
        for name in ("analysis_cache", "track_analysis_cache", "summary_analysis_cache"):
            self.assertTrue((self.out / "model_report" / name / "writer.json").exists())
        taxonomy.write_text(taxonomy.read_text() + "\n")
        with self.assertRaisesRegex(ValueError, "inputs changed"):
            admission.execute(self.plan(), False)

    def test_classification_rejects_content_changes_and_missing_evaluated_tasks(self):
        classified, taxonomy = self.classified_catalog()
        rows = admission.metrics.read_rows(classified)
        changed = copy.deepcopy(rows)
        changed[0]["turns"][0]["user_message"] = "Different task."
        classified.write_text("".join(json.dumps(task) + "\n" for task in changed))
        with self.assertRaisesRegex(ValueError, "beyond classification"):
            self.plan()
        classified.write_text("".join(json.dumps(task) + "\n" for task in rows[1:]))
        with self.assertRaisesRegex(ValueError, "no classification|every evaluated task"):
            self.plan()
        self.spec.pop("classification_tasks")
        self.spec["classification_taxonomy"] = str(taxonomy)
        self.spec_path.write_text(json.dumps(self.spec))
        with self.assertRaisesRegex(ValueError, "requires classification_tasks"):
            self.plan()

    def test_failed_judge_is_pending_and_only_missing_battle_is_retried(self):
        count = 0
        def fail_once(prompt, **kwargs):
            nonlocal count
            count += 1
            if count == 1:
                raise RuntimeError("credential-bearing error must not be persisted")
            return self.judge(prompt, **kwargs)
        with patch.object(admission.metrics, "call_judge", side_effect=fail_once):
            plan = self.plan()
            self.assertEqual(admission.execute(plan, True, "battles"), 3)
            self.assertEqual(count, 6)
            self.assertEqual(admission.execute(plan, True, "battles"), 0)
            self.assertEqual(count, 7)
        full = (self.out / "incremental/battles_full.jsonl").read_text()
        self.assertNotIn("credential-bearing", full)
        self.assertEqual(admission.read(self.out / "incremental/coverage.json")["unresolved"], 0)

    def test_offline_stops_pending_and_never_calls_judge(self):
        with patch.object(admission.metrics, "call_judge", side_effect=AssertionError("network request")):
            self.assertEqual(admission.execute(self.plan(), False), 3)
        state = admission.read(self.out / "pipeline.json")
        self.assertEqual(state["stages"]["battles"]["status"], "pending")
        self.assertNotIn("leaderboard", state["stages"])

    def test_input_output_and_run_drift_are_rejected(self):
        with self.mocks():
            self.assertEqual(admission.execute(self.plan(), True, "selection"), 0)
        plan = self.plan()
        self.spec["workers"] = 3
        self.spec_path.write_text(json.dumps(self.spec))
        with self.assertRaisesRegex(ValueError, "inputs changed"):
            admission.execute(self.plan(), True)
        path = self.out / "run_manifest.json"
        path.write_text(path.read_text() + " ")
        with self.assertRaisesRegex(ValueError, "output changed"):
            admission.execute(plan, True)

    def test_generation_selects_raw_first_attempt_instead_of_published_retry(self):
        plan = self.plan()
        plan["spec"].pop("trajectory_dir")
        task = self.tasks[0]
        root = self.out / "trajectories/.generation/attempts/New/t0"
        for number in (1, 2):
            directory = root / str(number)
            directory.mkdir(parents=True)
            (directory / "request.json").write_text(json.dumps(dict(started_ns=number)))
            self.run_file(directory, "New", task, status="failed" if number == 1 else "completed")
            if number == 1:
                self.run_file(directory, "New", task, retry=True, stamp="121000")
        selected, retries, audit = admission.select_new(plan)
        self.assertEqual(selected["t0"]["status"], "failed")
        self.assertIn("/1/", selected["t0"]["path"])
        self.assertEqual(retries["t0"]["status"], "completed")

    def test_endpoint_drift_is_rejected_before_resuming_judging(self):
        with self.mocks():
            plan = self.plan()
            self.assertEqual(admission.execute(plan, True, "battles"), 0)
            with patch.dict(os.environ, {"ADMISSION_TEST_URL": "https://changed.invalid/v1"}):
                with self.assertRaisesRegex(ValueError, "endpoint changed"):
                    admission.execute(plan, True)

    def test_task_text_drift_is_rejected_before_judging(self):
        plan = self.plan()
        path = self.root / "New/t0__20261014_120000.trajectory.json"
        record = admission.read(path)
        record["task"]["turns"][0]["user_message"] = "Different task."
        path.write_text(json.dumps(record))
        with self.assertRaisesRegex(ValueError, "task turns differ"):
            admission.selection(plan)

    def test_generation_uses_explicit_service_mode_full_smoke_and_fixed_image(self):
        plan = self.plan()
        plan["spec"].pop("trajectory_dir")
        env = dict(NEW_TEST_URL="https://model.invalid/v1", NEW_TEST_KEY="test-placeholder", E2B_API_KEY="test-cloud-placeholder")
        with patch.object(admission.generation, "load_environment", return_value=env), patch.object(admission.generation, "execute", return_value=[{"status": "completed"}, {"status": "failed"}]) as execute:
            admission.generate(plan, True)
        generated, passed = execute.call_args.args
        self.assertEqual(generated.smoke_level, "full")
        self.assertEqual(generated.connection_mode, "direct")
        self.assertEqual(generated.turn_wait, 300)
        self.assertEqual({t["task_id"] for t in generated.tasks}, {"t0", "t1", "t2"})
        self.assertEqual(passed["EVAL_IMAGE"], self.image)
        self.assertEqual(passed["EVAL_LLM_BASE_URL"], env["NEW_TEST_URL"])
        self.assertEqual(passed["EVAL_OPENCODE_MODEL"], "openai/New")

    def test_interrupted_attempt_without_terminal_record_does_not_block_resume(self):
        plan = self.plan()
        plan["spec"].pop("trajectory_dir")
        root = self.out / "trajectories/.generation/attempts/New/t0"
        for number in (1, 2):
            directory = root / str(number)
            directory.mkdir(parents=True)
            (directory / "request.json").write_text(json.dumps(dict(started_ns=number)))
        self.run_file(root / "2", "New", self.tasks[0], status="failed")
        selected, retries, audit = admission.select_new(plan)
        self.assertEqual(selected["t0"]["status"], "failed")
        self.assertEqual(audit["t0"]["attempts_without_terminal_records"], [str(root / "1")])

    def test_metrics_reuse_only_verified_matching_baseline_jobs(self):
        base = admission.read(self.root / "baseline.json")
        base_spec = dict(leaderboard=str(self.root / base["leaderboard"]), battles=[str(self.battles_path)],
            run_manifest=str(self.manifest_path), tasks=str(self.task_path), correction_labels=str(self.root / "labels"),
            judge_config=str(self.config_path), workers=1, full_archives=[str(self.battles_path)])
        base_spec_path = self.root / "base_post.json"
        base_spec_path.write_text(json.dumps(base_spec))
        destination = self.root / "baseline_metrics"
        with self.mocks():
            self.assertEqual(admission.metrics.main(["--spec", str(base_spec_path), "--out", str(destination), "--run"]), 0)
            old_requests = len(self.calls)
            self.assertEqual(admission.execute(self.plan(), True, "metrics"), 0)
        archive = admission.metrics.read_rows(self.out / "metrics/judgments.jsonl")
        imported = [row for row in archive if row.get("imported_from")]
        self.assertEqual(len(imported), old_requests)
        current = admission.read(self.out / "metrics/plan.json")
        old_ids = {j["id"] for j in admission.read(destination / "plan.json")["jobs"] if j["status"] == "pending"}
        new_pending = [j for j in current["jobs"] if j["status"] == "pending" and j["id"] not in old_ids]
        self.assertEqual(len(self.calls) - old_requests, 6 + len(new_pending))

    def prepare_split_caches(self):
        base_spec = dict(leaderboard=str(self.root / "leaderboard/leaderboard.json"), battles=[str(self.battles_path)],
            run_manifest=str(self.manifest_path), tasks=str(self.task_path), correction_labels=str(self.root / "labels"),
            judge_config=str(self.config_path), workers=1, full_archives=[str(self.battles_path)])
        base_path = self.root / "base_post.json"
        base_path.write_text(json.dumps(base_spec))
        with self.mocks():
            self.assertEqual(admission.metrics.main(["--spec", str(base_path), "--out", str(self.root / "baseline_metrics"), "--run"]), 0)
        reasons = []
        for battle in self.baseline_rows[:2]:
            side = "b" if battle["outcome"] == "A比B好" else "a"
            reasons.append(dict(battle, loser_side=side, loser_model=battle["model_" + side]))
        source = self.root / "reasons.jsonl"
        source.write_text("".join(json.dumps(r) + "\n" for r in reasons))
        cache = self.root / "classified"
        with self.mocks():
            self.assertEqual(classify_loss_reasons.main(["--spec", str(base_path), "--reasons", str(source),
                "--behavior-metrics", str(self.root / "baseline_metrics/behavior_metrics.json"),
                "--out", str(cache), "--run"]), 0)
        post = admission.read(self.root / "post.json")
        post["reason_taxonomy"] = str(admission.ARENA / "reason_taxonomy_v2.json")
        (self.root / "post.json").write_text(json.dumps(post))
        self.spec["loss_reason_cache_dir"] = "classified"
        self.spec_path.write_text(json.dumps(self.spec))
        return cache

    def test_split_caches_reuse_old_behavior_and_16_categories_through_report(self):
        cache = self.prepare_split_caches()
        originals = {p: p.read_bytes() for d in (cache, self.root / "baseline_metrics") for p in d.glob("*.json*")}
        self.calls.clear()
        with self.mocks():
            plan = self.plan()
            self.assertEqual(admission.execute(plan, True), 0)
            calls = len(self.calls)
            self.assertEqual(admission.execute(self.plan(), True), 0)
            self.assertEqual(len(self.calls), calls)
        current = admission.read(self.out / "metrics/plan.json")
        rows = admission.metrics.read_rows(self.out / "metrics/judgments.jsonl")
        imported = {r["job_id"]: r for r in rows if r.get("imported_from")}
        old_jobs = [j for j in current["jobs"] if j["model"] != "New" and j["status"] == "pending"
                    and (j["kind"] != "loss_reasons" or j["evidence"]["battle_uid"].startswith("old-"))]
        self.assertEqual(set(imported), {j["id"] for j in old_jobs})
        self.assertEqual(sum(r["imported_from"]["path"] == str(cache / "judgments.jsonl") for r in imported.values()), 2)
        new_requests = [j for j in current["jobs"] if j["status"] == "pending" and j["id"] not in imported]
        report = admission.read(self.out / "model_report/report.json")
        self.assertEqual(len(self.calls), 6 + len(new_requests) + len(report["cases"]) + 1)
        summary = admission.read(self.out / "metrics/behavior_metrics.json")
        self.assertEqual(len(summary["category_labels"]), 16)
        self.assertEqual(summary["models"]["A"]["loss_reasons"]["categories"]["F01"]["count"], 3)
        for p, content in originals.items():
            self.assertEqual(p.read_bytes(), content)

    def test_import_is_append_only_and_resumes_a_partial_metrics_archive(self):
        self.prepare_split_caches()
        with self.mocks():
            plan = self.plan()
            self.assertEqual(admission.execute(plan, True, "leaderboard"), 0)
        with self.assertRaises(admission.Pending):
            admission.detailed_metrics(plan, False)
        current = admission.metrics.build_plan(self.out / "postprocess_spec.json")
        archive = self.out / "metrics/judgments.jsonl"
        rows = admission.metrics.read_rows(archive)
        archive.write_text(admission.metrics.dumps(rows[0]) + "\n")
        prefix = archive.read_bytes()
        admission.seed_metrics(plan, current, self.out / "metrics")
        self.assertTrue(archive.read_bytes().startswith(prefix))
        self.assertEqual(len(admission.metrics.read_rows(archive)), len(rows))
        before = archive.read_bytes()
        admission.seed_metrics(plan, current, self.out / "metrics")
        self.assertEqual(archive.read_bytes(), before)
        report = admission.read(self.out / "metrics/cache_imports.json")
        self.assertEqual(report["appended"], 0)
        self.assertEqual(report["reusable_by_kind"]["loss_reasons"], 2)

    def test_reason_cache_rejects_changed_source_request_taxonomy_and_battle_identity(self):
        cache = self.prepare_split_caches()
        self.plan()
        for path in (self.root / "reasons.jsonl", cache / "requests.jsonl", cache / "signature.json"):
            with self.subTest(path=path.name):
                content = path.read_bytes()
                path.write_text("{}\n")
                with self.assertRaises((ValueError, KeyError)):
                    self.plan()
                path.write_bytes(content)
        path = cache / "plan.json"
        content = path.read_bytes()
        for key in ("taxonomy_sha256", "prompt_sha256", "judge_model", "battle_pool_sha256"):
            with self.subTest(field=key):
                old = json.loads(content)
                old["provenance"][key] = "changed"
                path.write_text(json.dumps(old))
                with self.assertRaisesRegex(ValueError, "cache taxonomy, prompt, judge or battle pool mismatch"):
                    self.plan()
        path.write_bytes(content)
        source = self.root / "reasons.jsonl"
        reasons = admission.metrics.read_rows(source)
        reasons[0]["run_choice"]["a"]["file"] = "wrong.trajectory.json"
        source.write_text("".join(json.dumps(r) + "\n" for r in reasons))
        old = json.loads(content)
        old["provenance"]["reason_source_sha256"] = admission.generation.file_sha256(source)
        path.write_text(json.dumps(old))
        admission.write(cache / "signature.json", dict(signature=admission.metrics.digest(old["provenance"])))
        with self.assertRaisesRegex(ValueError, "original battle and runs"):
            self.plan()

    def test_cache_endpoint_mismatch_is_rejected_before_metric_requests(self):
        self.prepare_split_caches()
        with self.mocks():
            plan = self.plan()
            self.assertEqual(admission.execute(plan, True, "leaderboard"), 0)
        self.calls.clear()
        with patch.dict(os.environ, {"ADMISSION_TEST_URL": "https://other.invalid/v1"}), self.mocks():
            with self.assertRaisesRegex(ValueError, "cache endpoint mismatch"):
                admission.detailed_metrics(plan, True)
        self.assertEqual(self.calls, [])

    def test_missing_or_wrong_judge_success_is_not_imported(self):
        cache = self.prepare_split_caches()
        rows = admission.metrics.read_rows(cache / "judgments.jsonl")
        rows[0]["judge_model"] = "other-judge"
        (cache / "judgments.jsonl").write_text("".join(admission.metrics.dumps(r) + "\n" for r in rows))
        with self.mocks():
            plan = self.plan()
            self.assertEqual(admission.execute(plan, True, "metrics"), 0)
        report = admission.read(self.out / "metrics/cache_imports.json")
        self.assertEqual(report["reusable_by_kind"]["loss_reasons"], 1)

    def test_invalid_quote_in_successful_reason_cache_is_rejected(self):
        cache = self.prepare_split_caches()
        rows = admission.metrics.read_rows(cache / "judgments.jsonl")
        rows[0]["result"]["mentions"][0]["quote"] = "invented quotation"
        (cache / "judgments.jsonl").write_text("".join(admission.metrics.dumps(r) + "\n" for r in rows))
        with self.mocks():
            plan = self.plan()
            self.assertEqual(admission.execute(plan, True, "leaderboard"), 0)
        with self.assertRaisesRegex(ValueError, "nonverbatim quote"):
            admission.detailed_metrics(plan, False)

    def test_changed_judge_context_image_and_model_are_rejected(self):
        for mutate in (
            lambda s: s["model"].update(name="A"),
            lambda s: s["model"].update(supported_context=8192),
            lambda s: s.update(runtime={"EVAL_IMAGE": "registry/image@sha256:" + "b" * 64}),
            lambda s: s["model"].update(api_key="dummy-must-not-be-in-config"),
        ):
            spec = copy.deepcopy(self.spec)
            mutate(spec)
            self.spec_path.write_text(json.dumps(spec))
            with self.assertRaises(ValueError):
                self.plan()


if __name__ == "__main__":
    unittest.main()
