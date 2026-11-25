"""Bound a judge worker and reclaim only its own terminal resources.

OpenHands' tmux servers daemonize, so terminating the worker process (or its
process group) cannot reclaim them.  A private TMUX_TMPDIR gives every attempt
an independent socket namespace which remains addressable after a worker crash.
This module uses only the standard library; it never imports OpenHands.
"""

from __future__ import annotations

import errno
import os
import shutil
import signal
import socket
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

CLEANUP_POLICY = "conversation_close_and_private_tmux_v1"
TERMINATE_GRACE_SECONDS = 5.0


class WorkerCancelled(RuntimeError):
    def __init__(self, stdout: str = "", stderr: str = "") -> None:
        super().__init__("worker cancelled by stop request")
        self.stdout = stdout
        self.stderr = stderr


def _signal_group(process: subprocess.Popen[str], signum: int) -> None:
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:
        pass


def _stop_worker(process: subprocess.Popen[str], cleanup: dict[str, Any]) -> tuple[str, str]:
    cleanup["worker_stop"] = "sigterm"
    _signal_group(process, signal.SIGTERM)
    try:
        return process.communicate(timeout=TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        cleanup["worker_stop"] = "sigkill"
        _signal_group(process, signal.SIGKILL)
        return process.communicate(timeout=TERMINATE_GRACE_SECONDS)


def _socket_is_live(path: Path) -> bool:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        try:
            probe.connect(str(path))
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ECONNREFUSED):
                return False
            raise
    return True


def _cleanup_tmux(scope: Path, env: dict[str, str], cleanup: dict[str, Any]) -> None:
    """Kill servers by exact socket path, never by a shared server name/PID."""

    try:
        # TMUX_TMPDIR is deliberately short: tmux's generated UUID socket name
        # must still fit Unix's ~108-byte socket path limit.  Do not place this
        # under the deeply nested judge output/workspace directory.
        if scope.is_symlink():
            raise OSError("tmux scope became a symlink")
        socket_dir = scope / f"tmux-{os.getuid()}"
        if socket_dir.is_symlink():
            raise OSError("tmux socket directory became a symlink")
        sockets = list(socket_dir.iterdir()) if socket_dir.is_dir() else []
        tmux = shutil.which("tmux", path=env.get("PATH", ""))
        for path in sockets:
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                continue  # the server may finish exiting during this scan
            if not stat.S_ISSOCK(mode):
                continue
            cleanup["tmux_sockets_found"] += 1
            try:
                if not _socket_is_live(path):
                    continue  # a dead server can leave a stale socket file
                if tmux is None:
                    raise OSError("tmux executable unavailable for cleanup")
                subprocess.run(
                    [tmux, "-S", str(path), "kill-server"],
                    env={"PATH": env.get("PATH", "")},
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    check=False,
                )
                deadline = time.monotonic() + 2
                while _socket_is_live(path):
                    if time.monotonic() >= deadline:
                        raise OSError("tmux server still live after kill-server")
                    time.sleep(0.05)
            except (OSError, subprocess.TimeoutExpired) as exc:
                cleanup["errors"].append(f"{path.name}: {type(exc).__name__}: {str(exc)[:200]}")
    except OSError as exc:
        cleanup["errors"].append(f"tmux cleanup: {type(exc).__name__}: {str(exc)[:200]}")


def run_worker(
    command: list[str],
    *,
    cwd: str,
    env: dict[str, str],
    timeout: float,
    cleanup: dict[str, Any],
    stop_event: threading.Event | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one attempt, including cleanup on success, failure, timeout or stop.

    ``cleanup`` is populated even when an exception is raised.  If resource
    cleanup fails, retain the socket directory for inspection; the caller must
    stop retrying this job instead of accumulating more uncollected servers.
    """

    scope = Path(tempfile.mkdtemp(prefix="agj_", dir="/tmp"))
    cleanup.update({"scope": str(scope), "tmux_sockets_found": 0, "errors": []})
    worker_env = {**env, "TMUX_TMPDIR": str(scope)}
    process = None
    try:
        if stop_event is not None and stop_event.is_set():
            raise WorkerCancelled()
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=worker_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        deadline = time.monotonic() + timeout
        while True:
            if stop_event is not None and stop_event.is_set():
                stdout, stderr = _stop_worker(process, cleanup)
                raise WorkerCancelled(stdout, stderr)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stdout, stderr = _stop_worker(process, cleanup)
                raise subprocess.TimeoutExpired(command, timeout, output=stdout, stderr=stderr)
            try:
                stdout, stderr = process.communicate(
                    timeout=min(remaining, 0.5) if stop_event is not None else remaining,
                )
                return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process is not None and process.poll() is None:
            try:
                _stop_worker(process, cleanup)
            except (OSError, subprocess.TimeoutExpired) as exc:
                cleanup["errors"].append(f"worker stop: {type(exc).__name__}")
        _cleanup_tmux(scope, env, cleanup)
        if not cleanup["errors"]:
            try:
                shutil.rmtree(scope)
            except OSError as exc:
                cleanup["errors"].append(f"scope removal: {type(exc).__name__}: {str(exc)[:200]}")
        cleanup["scope_removed"] = not scope.exists()
