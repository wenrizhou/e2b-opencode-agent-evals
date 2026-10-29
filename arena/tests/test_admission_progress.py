"""Progress reads live artifacts without changing or executing the pipeline."""
from contextlib import redirect_stdout
import fcntl
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import admission_progress as progress


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        self.write("pipeline.json", dict(stages=dict(generation=dict(status="complete"),
                                                    selection=dict(status="complete"), battles=dict(status="running"))))

    def write(self, name, data):
        path = self.out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def jsonl(self, name, rows, partial=""):
        path = self.out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows) + partial, encoding="utf-8")

    def test_battle_counts_schedule_only_and_failed_requests_are_unresolved(self):
        schedule = [dict(uid=str(i), model_a="New", model_b="Old", task_id=f"t{i}") for i in range(5)]
        self.write("incremental/schedule.json", schedule)
        for item, action in zip(schedule, ("judge", "auto", "skip")):
            self.write(f"incremental/results/{item['uid']}.json",
                       dict(item, routing=dict(action=action), outcome=None if action == "skip" else "A比B好"))
        self.write("incremental/results/unrelated.json", dict(uid="unrelated"))
        errors = [dict(uid=uid, routing=dict(action="judge_error")) for uid in ("0", "3", "3")]
        self.jsonl("incremental/skipped.jsonl", errors, '{"uid":')
        data = progress.snapshot(self.out)
        battles = data["battles"]
        self.assertEqual((battles["completed"], battles["remaining"], battles["judge"],
                          battles["automatic"], battles["skipped"], battles["failed"]), (3, 2, 1, 1, 1, 1))
        self.assertEqual(battles["pairs"][0]["completed"], 3)
        self.assertEqual(data["current_stage"], "battles")
        self.assertFalse(data["writer_active"])
        self.assertIn("可能已停止", progress.render(data))

    def test_skipped_report_is_complete_and_watch_exits(self):
        stages = {stage: dict(status="complete") for stage in progress.STAGES}
        stages["report"] = dict(status="skipped", reason="generate_report is false")
        self.write("pipeline.json", dict(status="complete", stages=stages))
        data = progress.snapshot(self.out)
        self.assertTrue(data["complete"])
        self.assertIsNone(data["current_stage"])
        self.assertIn("评测报告[已跳过]", progress.render(data))
        with redirect_stdout(io.StringIO()), patch.object(progress.time, "sleep", side_effect=AssertionError("watch did not exit")):
            self.assertEqual(progress.main(["--out", str(self.out), "--watch"]), 0)

    def test_eta_uses_judge_mtimes_only(self):
        schedule = [dict(uid=str(i), model_a="New", model_b="Old", task_id=f"t{i}") for i in range(22)]
        self.write("incremental/schedule.json", schedule)
        for i, item in enumerate(schedule[:12]):
            path = self.write(f"incremental/results/{i}.json",
                              dict(item, routing=dict(action="auto" if i == 11 else "judge"), outcome="A比B好"))
            stamp = 1000 + i * 10 if i < 11 else 1101
            os.utime(path, (stamp, stamp))
        data = progress.battle_progress(self.out, 1100)
        self.assertAlmostEqual(data["judge_per_minute"], 6)
        self.assertAlmostEqual(data["eta_seconds"], 100)

    def test_eta_avoids_stale_sparse_and_resumed_cache(self):
        self.assertEqual(progress.estimate([], 10, 1000), (None, None))
        self.assertEqual(progress.estimate([1000] * 20, 10, 1000), (None, None))
        self.assertEqual(progress.estimate(list(range(0, 110, 10)), 10, 500), (None, None))
        self.assertEqual(progress.estimate(list(range(0, 110, 10)) + [900, 910], 10, 910), (None, None))
        self.assertEqual(progress.estimate([], 0, 1000), (None, 0))

    def test_metrics_partial_append_and_deduplication_without_plan(self):
        imported = dict(job_id="old", status="ok", imported_from=dict(path="cache"))
        error = dict(job_id="new", status="error")
        self.jsonl("metrics/judgments.jsonl", [imported, imported, error], '{"job_id":')
        data = progress.metric_progress(self.out)
        self.assertIsNone(data["total"])
        self.assertEqual((data["judgments"], data["imported"], data["failed"]), (1, 1, 1))
        self.jsonl("metrics/judgments.jsonl", [imported, error, dict(error, status="ok")])
        self.assertEqual(progress.metric_progress(self.out)["failed"], 0)

    def test_metric_and_report_counts_match_exact_plan(self):
        self.write("metrics/plan.json", dict(provenance=dict(judge_model="J"), jobs=[
            dict(id="new", status="pending", prompt_sha256="p"), dict(id="auto", status="automatic")]))
        self.jsonl("metrics/judgments.jsonl", [dict(job_id="new", status="ok", prompt_sha256="wrong", judge_model="J")])
        self.assertEqual(progress.metric_progress(self.out)["resolved"], 1)
        self.write("model_report/analysis_cache/case_plan.json", dict(model="J", jobs=[dict(id="case", prompt_sha256="p")]))
        self.jsonl("model_report/analysis_cache/analyses.jsonl", [
            dict(job_id="case", prompt_sha256="p", model="other", status="ok"),
            dict(job_id="case", prompt_sha256="p", model="J", status="ok")])
        report = progress.report_progress(self.out)
        self.assertEqual(report["cases"], dict(total=1, completed=1))
        self.assertIsNone(report["summary"])

    def test_category_report_counts_cases_track_and_synthesis_from_distinct_caches(self):
        def plan(job_id, prompt):
            return dict(model="Opus", jobs=[dict(id=job_id, prompt_sha256=prompt)])

        def result(job_id, prompt, **kwargs):
            return dict(job_id=job_id, prompt_sha256=prompt, model="Opus", status="ok", **kwargs)

        self.write("model_report/category_case_plan.json", plan("category-case", "case-prompt"))
        self.write("model_report/analysis_cache/case_plan.json", plan("obsolete-case", "old"))
        good_case = result("category-case", "case-prompt")
        self.jsonl("model_report/analysis_cache/analyses.jsonl", [
            good_case, good_case, result("obsolete-case", "old"),
            dict(good_case, prompt_sha256="wrong"), dict(good_case, model="judge")])
        self.write("model_report/track_analysis_cache/track_plan.json", plan("track", "track-prompt"))
        self.jsonl("model_report/track_analysis_cache/analyses.jsonl", [
            dict(result("track", "track-prompt"), status="error"), result("track", "track-prompt")], '{"job_id":')
        self.write("model_report/summary_analysis_cache/summary_plan.json", plan("summary", "summary-prompt"))
        self.jsonl("model_report/summary_analysis_cache/analyses.jsonl", [
            result("summary", "wrong"), dict(result("summary", "summary-prompt"), model="judge")])
        self.write("model_report/report.json", dict(dimensions={}, analysis_generation=dict(status="pending")))
        data = progress.snapshot(self.out)
        report = data["report"]
        self.assertEqual(report["cases"], dict(total=1, completed=1))
        self.assertEqual(report["track"], dict(total=1, completed=1))
        self.assertEqual(report["summary"], dict(total=1, completed=0))
        self.assertTrue(report["track_required"])
        self.assertEqual(report["status"], "pending")
        rendered = progress.render(data)
        self.assertIn("报告案例分析：1/1", rendered)
        self.assertIn("报告赛道能力分析：1/1", rendered)
        self.assertIn("报告综合分析：0/1", rendered)

    def test_category_report_without_tracks_uses_shared_summary_cache(self):
        self.write("model_report/category_case_plan.json", dict(model="Opus", track_required=False, jobs=[]))
        self.write("model_report/analysis_cache/summary_plan.json", dict(model="Opus", jobs=[
            dict(id="summary", prompt_sha256="p")]))
        self.jsonl("model_report/analysis_cache/analyses.jsonl", [
            dict(job_id="summary", prompt_sha256="p", model="Opus", status="ok")])
        self.write("model_report/track_analysis_cache/track_plan.json", dict(model="Opus", jobs=[]))
        self.write("model_report/summary_analysis_cache/summary_plan.json", dict(model="Opus", jobs=[
            dict(id="summary", prompt_sha256="previous-track-summary")]))
        self.write("model_report/report.json", dict(dimensions={}))
        report = progress.report_progress(self.out)
        self.assertEqual(report["cases"], dict(total=0, completed=0))
        self.assertEqual(report["summary"], dict(total=1, completed=1))
        self.assertFalse(report["track_required"])
        self.assertIsNone(report["track"])
        self.assertNotIn("报告赛道能力分析", progress.render(progress.snapshot(self.out)))

    def test_track_report_does_not_count_legacy_synthesis_or_other_writer(self):
        self.write("model_report/category_case_plan.json", dict(model="Opus", track_required=True, jobs=[]))
        self.write("model_report/analysis_cache/summary_plan.json", dict(model="Opus", jobs=[
            dict(id="summary", prompt_sha256="legacy")]))
        self.jsonl("model_report/analysis_cache/analyses.jsonl", [
            dict(job_id="summary", prompt_sha256="legacy", model="Opus", status="ok")])
        report = progress.report_progress(self.out)
        self.assertTrue(report["track_required"])
        self.assertIsNone(report["summary"])
        self.assertIn("报告赛道能力分析：尚未开始", progress.render(progress.snapshot(self.out)))
        self.write("model_report/track_analysis_cache/track_plan.json", dict(model="previous-writer", jobs=[
            dict(id="track", prompt_sha256="old")]))
        self.jsonl("model_report/track_analysis_cache/analyses.jsonl", [
            dict(job_id="track", prompt_sha256="old", model="previous-writer", status="ok")])
        self.write("model_report/summary_analysis_cache/summary_plan.json", dict(model="previous-writer", jobs=[
            dict(id="summary", prompt_sha256="old")]))
        self.jsonl("model_report/summary_analysis_cache/analyses.jsonl", [
            dict(job_id="summary", prompt_sha256="old", model="previous-writer", status="ok")])
        report = progress.report_progress(self.out)
        self.assertIsNone(report["track"])
        self.assertIsNone(report["summary"])

    def test_partial_utf8_record_does_not_interrupt_monitor(self):
        path = self.out / "rows.jsonl"
        path.write_bytes(b'{"job_id":"ok"}\n{"text":"\xe6\xb5')
        self.assertEqual(progress.read_rows(path), [dict(job_id="ok")])

    def test_watch_detects_running_writer_and_interrupt_only_exits_monitor(self):
        with (self.out / ".pipeline.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertTrue(progress.snapshot(self.out)["writer_active"])
            with redirect_stdout(io.StringIO()), patch.object(progress.time, "sleep", side_effect=KeyboardInterrupt):
                self.assertEqual(progress.main(["--out", str(self.out), "--watch"]), 0)
            self.assertTrue(progress.snapshot(self.out)["writer_active"])

    def test_monitor_never_writes_artifacts_and_watch_exits_on_completion(self):
        self.write("pipeline.json", dict(stages={stage: dict(status="complete") for stage in progress.STAGES}))
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.out.rglob("*") if p.is_file()}
        with redirect_stdout(io.StringIO()), patch.object(progress.time, "sleep", side_effect=AssertionError("slept")):
            self.assertEqual(progress.main(["--out", str(self.out), "--watch", "--json"]), 0)
        after = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.out.rglob("*") if p.is_file()}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
