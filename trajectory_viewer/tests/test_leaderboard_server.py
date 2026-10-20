"""Exercise the standalone report server over real local HTTP connections."""

import http.client
import importlib
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "leaderboard_server.py"


class LeaderboardServerTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "Standalone leaderboard server is not implemented")
        self.module = importlib.import_module("trajectory_viewer.leaderboard_server")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "leaderboard.html"
        self.content = '<!DOCTYPE html><title>榜单</title><p>7 models</p>'.encode()
        self.path.write_bytes(self.content)
        (self.path.parent / "battles.jsonl").write_text("private battle data")
        self.server = self.module.create_server(self.path, "127.0.0.1", 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, path="/", method="GET"):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            conn.request(method, path)
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def test_root_and_aliases_serve_only_selected_report(self):
        for path in ["/", "/index.html", "/leaderboard.html?refresh=1"]:
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertEqual(body, self.content)
                self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
                self.assertEqual(headers["Cache-Control"], "no-store")

    def test_head_has_matching_length_without_body(self):
        status, headers, body = self.request(method="HEAD")
        self.assertEqual(status, 200)
        self.assertEqual(int(headers["Content-Length"]), len(self.content))
        self.assertEqual(body, b"")

    def test_optional_analysis_route_serves_only_selected_html_and_rereads_changes(self):
        analysis = self.path.parent / 'analysis.html'
        analysis.write_bytes(b'<!DOCTYPE html><p>analysis</p>')
        server = self.module.create_server(self.path, '127.0.0.1', 0, analysis_path=analysis)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def request(path):
            connection = http.client.HTTPConnection(*server.server_address, timeout=5)
            try:
                connection.request('GET', path)
                response = connection.getresponse()
                return response.status, response.read()
            finally:
                connection.close()
        try:
            self.assertEqual(request('/'), (200, self.content))
            self.assertEqual(request('/report.html'), (200, analysis.read_bytes()))
            analysis.write_bytes(b'<!DOCTYPE html><p>updated analysis</p>')
            self.assertEqual(request('/report.html?refresh=1'), (200, analysis.read_bytes()))
            self.assertEqual(request('/analysis.html')[0], 404)
            self.assertEqual(request('/battles.jsonl')[0], 404)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_atomic_reexport_is_visible_without_restart(self):
        replacement = self.path.with_suffix(".tmp")
        replacement.write_bytes(b"<!DOCTYPE html><p>updated report</p>")
        replacement.replace(self.path)
        self.assertEqual(self.request()[2], b"<!DOCTYPE html><p>updated report</p>")

    def test_neighbor_files_and_viewer_api_are_not_exposed(self):
        for path in ["/battles.jsonl", "/../battles.jsonl", "/%2e%2e/battles.jsonl",
                     "/api/trajectories", "/assets/", "/.env"]:
            with self.subTest(path=path):
                status, _, body = self.request(path)
                self.assertEqual(status, 404)
                self.assertNotIn(b"private battle data", body)

    def test_missing_report_returns_generic_error_and_server_recovers(self):
        self.path.unlink()
        status, _, body = self.request()
        self.assertEqual(status, 503)
        self.assertNotIn(str(self.path).encode(), body)
        self.path.write_bytes(self.content)
        self.assertEqual(self.request()[0], 200)

    def test_cli_rejects_missing_or_non_html_input(self):
        for path in [self.path.parent / "missing.html", self.path.parent / "battles.jsonl"]:
            result = subprocess.run([sys.executable, str(SCRIPT), "--html", str(path), "--port", "0"],
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
