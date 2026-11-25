from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from arena.gandalf_judge import openhands_worker
from arena.gandalf_judge.worker_process import WorkerCancelled, _socket_is_live, run_worker

ROOT = Path(__file__).resolve().parents[2]


def _wait_for(predicate, timeout: float = 3) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("timed out waiting for test child")
        time.sleep(0.01)


class WorkerConversationCleanupTests(unittest.TestCase):
    def _run_with_conversation(self, root: Path, conversation: mock.Mock) -> Path:
        sdk = types.ModuleType("openhands.sdk")
        sdk.Agent = mock.Mock()
        sdk.Conversation = mock.Mock(return_value=conversation)
        sdk.LLM = mock.Mock(return_value=types.SimpleNamespace(metrics=types.SimpleNamespace(
            accumulated_cost=0, accumulated_token_usage=None,
        )))
        sdk.Tool = mock.Mock()
        editor = types.ModuleType("openhands.tools.file_editor")
        editor.FileEditorTool = types.SimpleNamespace(name="file_editor")
        terminal = types.ModuleType("openhands.tools.terminal")
        terminal.TerminalTool = types.SimpleNamespace(name="terminal")
        gandalf_editor = types.ModuleType("gandalf.file_editor")
        gandalf_editor.GANDALF_FILE_EDITOR_TOOL = "gandalf_editor"
        payload = root / "input.json"
        output = root / "output.json"
        payload.write_text(json.dumps({
            "model": "openai/test", "prompt": "judge", "workdir": str(root),
            "verdict_path": str(root / "verdict.json"),
        }))
        with mock.patch.dict(sys.modules, {
            "openhands.sdk": sdk, "openhands.tools.file_editor": editor,
            "openhands.tools.terminal": terminal, "gandalf.file_editor": gandalf_editor,
        }), mock.patch.dict(os.environ, {"LLM_API_KEY": "dummy-key"}), mock.patch(
            "arena.gandalf_judge.openhands_worker.shutil.which", return_value="/usr/bin/tmux",
        ):
            self.assertEqual(openhands_worker.run(payload, output), 0)
        return output

    def test_conversation_closes_after_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conversation = mock.Mock()
            output = self._run_with_conversation(Path(tmp), conversation)
            conversation.close.assert_called_once_with()
            self.assertEqual(json.loads(output.read_text())["status"], "success")

    def test_conversation_closes_on_send_run_and_termination_errors(self) -> None:
        for method, error in (
            ("send_message", RuntimeError("send failed")),
            ("run", ValueError("model failed")),
            ("run", SystemExit(143)),
        ):
            with self.subTest(method=method, error=type(error).__name__), tempfile.TemporaryDirectory() as tmp:
                conversation = mock.Mock()
                getattr(conversation, method).side_effect = error
                with self.assertRaises(type(error)) as caught:
                    self._run_with_conversation(Path(tmp), conversation)
                self.assertIs(caught.exception, error)
                conversation.close.assert_called_once_with()

    def test_close_failure_preserves_original_model_error_and_success(self) -> None:
        for model_error in (None, ValueError("primary model error")):
            with self.subTest(model_error=model_error), tempfile.TemporaryDirectory() as tmp:
                conversation = mock.Mock()
                conversation.run.side_effect = model_error
                conversation.close.side_effect = RuntimeError("close failed")
                with mock.patch("sys.stderr"):
                    if model_error is None:
                        output = self._run_with_conversation(Path(tmp), conversation)
                        self.assertEqual(json.loads(output.read_text())["cleanup_error"]["error_type"], "RuntimeError")
                    else:
                        with self.assertRaises(ValueError) as caught:
                            self._run_with_conversation(Path(tmp), conversation)
                        self.assertIs(caught.exception, model_error)
                conversation.close.assert_called_once_with()


@unittest.skipUnless(os.name == "posix", "judge process cleanup requires POSIX")
class JudgeWorkerProcessTests(unittest.TestCase):
    def _run(self, code: str, cleanup: dict, *, timeout: float = 2, stop_event=None):
        return run_worker(
            [sys.executable, "-c", code], cwd=str(ROOT),
            env={"PATH": os.environ.get("PATH", "")}, timeout=timeout,
            cleanup=cleanup, stop_event=stop_event,
        )

    def test_timeout_allows_finally_and_preserves_partial_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            closed = Path(tmp) / "closed"
            code = (
                "import sys, time\nfrom pathlib import Path\nfrom unittest import mock\n"
                "from arena.gandalf_judge import openhands_worker\n"
                "def fake_run(*_):\n    print('worker started', flush=True)\n    try:\n        time.sleep(30)\n"
                f"    finally:\n        Path({str(closed)!r}).write_text('closed')\n"
                "sys.argv = ['worker', '--input', '/dev/null', '--output', '/dev/null']\n"
                "with mock.patch.object(openhands_worker, 'run', side_effect=fake_run):\n"
                "    raise SystemExit(openhands_worker.main())\n"
            )
            cleanup = {}
            with self.assertRaises(subprocess.TimeoutExpired) as caught:
                self._run(code, cleanup, timeout=0.5)
            self.assertIn("worker started", caught.exception.stdout)
            self.assertTrue(closed.is_file())
            self.assertEqual(cleanup["worker_stop"], "sigterm")
            self.assertEqual(cleanup["errors"], [])
            self.assertTrue(cleanup["scope_removed"])

    def test_uncooperative_worker_is_killed(self) -> None:
        cleanup = {}
        with mock.patch("arena.gandalf_judge.worker_process.TERMINATE_GRACE_SECONDS", 0.1):
            with self.assertRaises(subprocess.TimeoutExpired) as caught:
                self._run(
                    "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                    "print('ignoring SIGTERM', flush=True); time.sleep(30)",
                    cleanup, timeout=0.5,
                )
        self.assertIn("ignoring SIGTERM", caught.exception.stdout)
        self.assertEqual(cleanup["worker_stop"], "sigkill")
        self.assertEqual(cleanup["errors"], [])
        self.assertTrue(cleanup["scope_removed"])

    def test_launch_failure_removes_scope(self) -> None:
        cleanup = {}
        with self.assertRaises(FileNotFoundError):
            run_worker(["/no/such/judge/python"], cwd=str(ROOT), env={}, timeout=1, cleanup=cleanup)
        self.assertEqual(cleanup["errors"], [])
        self.assertTrue(cleanup["scope_removed"])

    def test_cancellation_before_launch_does_not_start_process(self) -> None:
        stop = threading.Event()
        stop.set()
        cleanup = {}
        with mock.patch("arena.gandalf_judge.worker_process.subprocess.Popen") as popen:
            with self.assertRaises(WorkerCancelled):
                self._run("pass", cleanup, stop_event=stop)
        popen.assert_not_called()
        self.assertTrue(cleanup["scope_removed"])

    def test_cli_sigterm_requests_cancellation_and_restores_handlers(self) -> None:
        # Isolate the actual signal from the unittest process.  No tasks,
        # OpenHands dependencies or model API are needed for this check.
        code = (
            "import json, os, signal\nfrom unittest import mock\n"
            "from arena.gandalf_judge import runner\n"
            "before = signal.getsignal(signal.SIGTERM)\n"
            "def fake_run(**kwargs):\n"
            "    os.kill(os.getpid(), signal.SIGTERM)\n"
            "    assert kwargs['stop_event'].is_set()\n"
            "    raise runner.RunnerError('test stop')\n"
            "with mock.patch.object(runner, 'load_tasks', return_value={}), "
            "mock.patch.object(runner, 'build_jobs', return_value=[]), "
            "mock.patch.object(runner, 'run', side_effect=fake_run):\n"
            "    code = runner.main(['--tasks', '/dev/null', '--out', '/tmp/unused', "
            "'--model', 'test', '--env-file', '/dev/null'])\n"
            "print(json.dumps({'handlers_restored': signal.getsignal(signal.SIGTERM) == before}))\n"
            "raise SystemExit(code)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=str(ROOT), env={"PATH": os.environ.get("PATH", "")},
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 143, result.stderr)
        self.assertTrue(json.loads(result.stdout)["handlers_restored"])

    @unittest.skipUnless(shutil.which("tmux"), "tmux is not installed")
    def test_real_tmux_cleanup_on_exit_error_timeout_and_stop_is_scoped(self) -> None:
        # -D starts a real foreground tmux server with no session/PTY.  The
        # parent owns these Popen objects so tests can reap them even if a
        # cleanup assertion fails.  Each server has a separate process group,
        # just as SDK-daemonized servers do.
        def start_server(scope: Path, name: str):
            process = subprocess.Popen(
                [shutil.which("tmux"), "-D", "-f", "/dev/null", "-L", name],
                env={"PATH": os.environ.get("PATH", ""), "TMUX_TMPDIR": str(scope)},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
            path = scope / f"tmux-{os.getuid()}" / name
            try:
                _wait_for(lambda: path.exists() or process.poll() is not None)
                self.assertIsNone(process.poll(), "test tmux server did not start")
            except BaseException:
                stop_server(process)
                raise
            return process, path

        def stop_server(process):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)

        with tempfile.TemporaryDirectory(prefix="agj_test_", dir="/tmp") as tmp:
            root = Path(tmp)
            unrelated_scope = root / "unrelated"
            unrelated_scope.mkdir()
            unrelated, unrelated_socket = start_server(unrelated_scope, "unrelated")
            try:
                scopes = set()
                for mode in ("success", "error", "timeout", "cancel"):
                    with self.subTest(mode=mode):
                        marker, gate = root / f"scope_{mode}", root / f"gate_{mode}"
                        code = (
                            "import os, time\nfrom pathlib import Path\n"
                            f"Path({str(marker)!r}).write_text(os.environ['TMUX_TMPDIR'])\n"
                            f"while not Path({str(gate)!r}).exists(): time.sleep(0.01)\n"
                            "print('worker ready', flush=True)\n"
                            + ("time.sleep(30)\n" if mode in ("timeout", "cancel") else f"raise SystemExit({7 if mode == 'error' else 0})\n")
                        )
                        cleanup, stop = {}, threading.Event()
                        owned = None
                        with ThreadPoolExecutor(max_workers=1) as pool:
                            future = pool.submit(self._run, code, cleanup, timeout=1.5 if mode == "timeout" else 10, stop_event=stop)
                            try:
                                _wait_for(marker.is_file)
                                scope = Path(marker.read_text())
                                self.assertNotIn(scope, scopes)
                                scopes.add(scope)
                                owned, _ = start_server(scope, "owned")
                                gate.touch()
                                if mode == "cancel":
                                    stop.set()
                                if mode in ("timeout", "cancel"):
                                    with self.assertRaises(subprocess.TimeoutExpired if mode == "timeout" else WorkerCancelled):
                                        future.result(timeout=10)
                                else:
                                    result = future.result(timeout=10)
                                    self.assertEqual(result.returncode, 7 if mode == "error" else 0)
                                self.assertEqual(cleanup["errors"], [], cleanup)
                                self.assertEqual(cleanup["tmux_sockets_found"], 1)
                                self.assertFalse(scope.exists(), cleanup)
                                owned.wait(timeout=2)
                                self.assertTrue(_socket_is_live(unrelated_socket))
                                self.assertIsNone(unrelated.poll())
                            finally:
                                stop.set()
                                gate.touch()
                                if owned is not None:
                                    stop_server(owned)
            finally:
                stop_server(unrelated)


if __name__ == "__main__":
    unittest.main()
