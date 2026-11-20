"""Check browser API paths both directly and behind the cluster ingress."""

import base64
import json
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which('node'), 'requires Node.js for browser URL helpers')
class ViewerAPIPathTest(unittest.TestCase):
    def test_proxy_prefix_is_retained_in_api_and_file_links(self):
        source = Path(__file__).resolve().parents[1] / 'web/js/api.js'
        module = 'data:text/javascript;base64,' + base64.b64encode(source.read_bytes()).decode()
        script = f"""
import assert from 'node:assert/strict';
import {{appURL}} from {json.dumps(module)};
for (const base of ['', '/trajectories', '/beijing/job/1150012/expose', '/beijing/job/1150012/expose/trajectories']) {{
  for (const page of ['/', '/index.html', '/tasks.html', '/file.html']) {{
    assert.equal(appURL('/api/health', base + page), base + '/api/health');
    assert.equal(appURL('/file.html?run=A&path=test.svg', base + page), base + '/file.html?run=A&path=test.svg');
    if (base) assert.equal(appURL(base + '/api/health', base + page), base + '/api/health');
  }}
}}
assert.equal(appURL('https://example.com/file', '/trajectories/'), 'https://example.com/file');
"""
        result = subprocess.run(
            [shutil.which('node'), '--input-type=module', '-e', script],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
