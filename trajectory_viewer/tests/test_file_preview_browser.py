"""Optional real-browser checks: set VIEWER_TEST_CHROMIUM and provide Playwright."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode

from trajectory_viewer.server import TrajectoryStore, ViewerHandler, ViewerHTTPServer
from trajectory_viewer.task_catalog import TaskCatalog

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(
    sync_playwright and os.environ.get("VIEWER_TEST_CHROMIUM"),
    "requires optional Playwright and VIEWER_TEST_CHROMIUM pointing to a local Chromium",
)
class MarkdownFileBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(
            executable_path=os.environ["VIEWER_TEST_CHROMIUM"],
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.markdown = (
            "# 中文标题\n\n**加粗**和`行内代码`\n\n- 第一项\n- 第二项\n\n"
            "> 引用\n\n| 列名 | 值 |\n| --- | --- |\n| 项目 | 内容 |\n\n"
            "```python\nprint('中文')\n```\n\n[外部链接](https://example.com)\n"
        )
        untrusted = (
            '# 不可信内容\n\n<script>window.markdownExecuted = true</script>\n\n'
            '<img src="https://example.invalid/tracker.png" onerror="window.markdownExecuted = true">\n'
            '<iframe srcdoc="<script>parent.markdownExecuted = true</script>"></iframe>\n'
            '<style>body { display: none }</style>\n<form><input autofocus></form>\n'
            '<svg onload="window.markdownExecuted = true"></svg>\n\n'
            '<a href="javascript:window.markdownExecuted=true" onclick="window.markdownExecuted=true">危险链接</a>\n'
            '<p style="display:none" onmouseover="window.markdownExecuted=true">安全文字</p>\n'
        )
        # Split a fence and table between API pages, with the link definition on page two.
        prefix = '# 分段文档\n\n[引用链接][ref]\n\n<!--' + ('填充分段\n' * 23900) + '-->\n\n```text\n'
        prefix += 'a' * (120000 - len(prefix))
        middle_start, middle_end = '\n```\n\n<!--', '-->\n\n| 列 |'
        padding = '填充分段\n' * 24000
        middle = middle_start + padding[:120000 - len(middle_start) - len(middle_end)] + middle_end
        self.large = prefix + middle + '\n| --- |\n| 单元格 |\n\n[ref]: https://example.com/reference\n'
        sources = {
            "input.md": self.markdown.encode(),
            "UPPER.MD": self.markdown.encode(),
            "legacy.markdown": self.markdown.encode("gb18030"),
            "unsafe.md": untrusted.encode(),
            "large.md": self.large.encode(),
            "long-line.md": ('# 超长单行\n\n' + (' ' * 120000)).encode(),
            "literal.html": b"# Plain text\n<script>window.markdownExecuted = true</script>",
        }
        assets = root / 'task_assets' / 'markdown-task'
        assets.mkdir(parents=True)
        for name, data in sources.items():
            (assets / name).write_bytes(data)
        (assets / 'deleted.md').write_text('# 删除前\n', encoding='utf-8')
        task = {
            "schema_version": "sandbox_task.v1", "task_id": "markdown-task",
            "workspace_files": [{"path": name} for name in [*sources, 'deleted.md']],
            "turns": [{"idx": 1, "user_message": "查看 Markdown", "attachments": [*sources, 'deleted.md']}],
            "expected_artifacts": [],
        }
        tasks_path = root / 'tasks.json'
        tasks_path.write_text(json.dumps(task), encoding='utf-8')
        snapshots = root / 'snapshots' / 'turn_001'
        snapshots.mkdir(parents=True)
        for name, content in {'input.md': '# 修改后\n', 'created.md': '# 新增文档\n'}.items():
            (snapshots / name).write_text(content, encoding='utf-8')
        record = {
            "schema_version": "sandbox_trajectory.v1", "run_status": "completed",
            "model": {"model_id": "browser-test"}, "task": task,
            "turn_logs": [{
                "idx": 1, "assistant_text": ['# 回复标题'],
                "workspace_diff": {"created": ['created.md'], "modified": ['input.md'], "deleted": ['deleted.md']},
                "workspace_snapshot": {
                    "root": str(snapshots.relative_to(root)),
                    "files": [{
                        "path": path.name, "snapshot_path": str(path.relative_to(root)),
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    } for path in snapshots.iterdir()],
                },
            }],
        }
        run_path = root / 'run.json'
        run_path.write_text(json.dumps(record), encoding='utf-8')

        class Handler(ViewerHandler):
            store = TrajectoryStore([run_path])
            task_catalog = TaskCatalog([tasks_path], project_root=root)

        self.entry_id = Handler.task_catalog.listing()['items'][0]['id']
        self.run_id = Handler.store.entries()[0].entry_id
        server = ViewerHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base_url = f'http://127.0.0.1:{server.server_port}'
        self.page = self.browser.new_page(viewport={"width": 1280, "height": 900})
        self.page.set_default_timeout(10000)
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.addCleanup(self.page.close)

    def open_task_file(self, path: str) -> None:
        params = urlencode({"type": "task-preview", "id": self.entry_id, "path": path})
        self.page.goto(f'{self.base_url}/file.html?{params}')
        self.page.wait_for_selector('.file-preview-markdown:not([hidden]), .file-preview-text:not([hidden])')

    def test_task_workspace_and_full_page_render_markdown_and_keep_source(self) -> None:
        self.page.goto(f'{self.base_url}/tasks.html')
        self.page.wait_for_selector('#input-file-detail .file-preview-markdown h1')
        self.assertEqual(self.page.locator('#input-file-detail h1').inner_text(), '中文标题')
        self.assertEqual(self.page.locator('#browse-assistant-text h1').inner_text(), '回复标题')
        for path in ('input.md', 'UPPER.MD', 'legacy.markdown'):
            with self.subTest(path=path):
                self.open_task_file(path)
                content = self.page.locator('.file-preview-markdown')
                self.assertEqual(content.locator('h1').inner_text(), '中文标题')
                self.assertEqual(content.locator('li').count(), 2)
                self.assertEqual(content.locator('table td').count(), 2)
                self.assertEqual(content.locator('pre code').inner_text(), "print('中文')\n")
                self.assertEqual(content.locator('a').get_attribute('target'), '_blank')
                self.assertEqual(content.locator('a').get_attribute('rel'), 'noopener noreferrer')
                self.page.locator('[data-file-view="source"]').click()
                self.assertTrue(content.is_hidden())
                self.assertEqual(self.page.locator('.file-preview-text').text_content(), self.markdown)
                self.page.locator('[data-file-view="preview"]').click()
                self.assertTrue(self.page.locator('.file-preview-text').is_hidden())
        self.assertEqual(self.errors, [])

    def test_untrusted_markdown_is_sanitized_and_html_files_remain_text(self) -> None:
        external_requests = []
        self.page.on('request', lambda request: external_requests.append(request.url) if request.url.startswith('https:') else None)
        self.open_task_file('unsafe.md')
        content = self.page.locator('.file-preview-markdown')
        self.assertEqual(content.locator('script, img, iframe, style, form, input, svg, [onclick], [onmouseover], [style]').count(), 0)
        self.assertIsNone(content.locator('a').get_attribute('href'))
        self.assertIsNone(self.page.evaluate('window.markdownExecuted'))
        self.assertEqual(external_requests, [])
        self.open_task_file('literal.html')
        self.assertEqual(self.page.locator('.file-preview-toolbar, .file-preview-markdown').count(), 0)
        self.assertIn('<script>', self.page.locator('.file-preview-text').text_content())
        self.assertIsNone(self.page.evaluate('window.markdownExecuted'))
        self.assertEqual(self.errors, [])

    def test_diff_links_preview_existing_before_and_after_versions(self) -> None:
        for path, versions in [('input.md', ['before', 'after']), ('created.md', ['after']), ('deleted.md', ['before'])]:
            with self.subTest(path=path):
                params = urlencode({"type": "diff", "run": self.run_id, "turn": 1, "path": path})
                self.page.goto(f'{self.base_url}/file.html?{params}')
                self.page.wait_for_selector('.diff-grid-head')
                links = self.page.locator('.file-preview-toolbar a')
                self.assertEqual(links.count(), len(versions))
                urls = [links.nth(index).get_attribute('href') for index in range(links.count())]
                for url, version in zip(urls, versions):
                    self.assertIn(f'version={version}', url)
                    self.page.goto(self.base_url + url)
                    self.page.wait_for_selector('.file-preview-markdown h1')
                    expected = {'input.md': '中文标题' if version == 'before' else '修改后', 'created.md': '新增文档', 'deleted.md': '删除前'}[path]
                    self.assertEqual(self.page.locator('.file-preview-markdown h1').inner_text(), expected)
        self.assertEqual(self.errors, [])

    def test_pagination_preserves_fences_references_and_source_after_retry(self) -> None:
        self.open_task_file('large.md')
        self.assertEqual(self.page.locator('.file-preview-markdown pre').count(), 1)
        self.assertEqual(self.page.locator('.file-preview-markdown a').count(), 0)
        self.page.route('**/api/task/file/preview?*offset=120000*', lambda route: route.fulfill(status=503, json={"error": "临时错误"}), times=1)
        self.page.locator('.load-more-note').click()
        self.page.wait_for_function("() => document.querySelector('.load-more-note').textContent.includes('点击重试')")
        self.page.locator('.load-more-note').click()
        self.page.wait_for_function("() => !document.querySelector('.load-more-note').disabled")
        self.page.locator('[data-file-view="source"]').click()
        self.page.locator('.load-more-note').click()
        self.page.wait_for_function("() => document.querySelector('.load-more-note').textContent.includes('完整内容')")
        self.assertEqual(self.page.locator('.file-preview-text').text_content(), self.large)
        self.page.locator('[data-file-view="preview"]').click()
        self.assertEqual(self.page.locator('.file-preview-markdown pre').count(), 1)
        self.assertEqual(self.page.locator('.file-preview-markdown td').inner_text(), '单元格')
        self.assertEqual(self.page.locator('.file-preview-markdown a').get_attribute('href'), 'https://example.com/reference')
        self.assertEqual(self.errors, [])

    def test_extremely_long_line_falls_back_to_source_without_blocking_page(self) -> None:
        self.open_task_file('long-line.md')
        self.assertTrue(self.page.locator('.file-preview-markdown').is_hidden())
        self.assertTrue(self.page.locator('[data-file-view="preview"]').is_disabled())
        self.assertIn('过长的单行内容', self.page.locator('.format-warning').inner_text())
        self.assertTrue(self.page.locator('.file-preview-text').text_content().startswith('# 超长单行'))
        self.assertEqual(self.errors, [])


if __name__ == '__main__':
    unittest.main()
