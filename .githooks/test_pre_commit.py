"""Exercise credential checks against a real temporary Git index."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HOOK = Path(__file__).with_name("pre-commit")


class CredentialHookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def stage(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", "--", name], cwd=self.root, check=True)
        return path

    def scan(self):
        return subprocess.run([sys.executable, str(HOOK)], cwd=self.root,
                              text=True, capture_output=True)

    def test_python_call_and_keyword_references_are_allowed(self):
        field = "api_" + "key"
        self.stage("runner.py", f"base_url, {field} = load_endpoint(cfg)\n"
                   f"call_judge(prompt, {field}={field})\n"
                   f"config = dict({field}=settings[key_name])\n")
        self.assertEqual(self.scan().returncode, 0)

    def test_inline_markdown_boolean_is_not_a_credential(self):
        self.stage("README.md", "Use `E2B_VALIDATE_API_KEY=false`\u3001\u7136\u540e\u8fd0\u884c\u68c0\u67e5\n")
        self.assertEqual(self.scan().returncode, 0)

    def test_explicit_change_me_template_is_allowed(self):
        self.stage(".env.example", "DATABASE_PASSWORD=change-me\n")
        self.assertEqual(self.scan().returncode, 0)

    def test_literal_credentials_are_blocked_without_echoing_values(self):
        secret = "R" + "7" * 30
        sources = {
            "settings.py": 'api_key = "' + secret + '"\n',
            "settings.json": '{"api_key": "' + secret + '"}\n',
            "settings.env": "SERVICE_API_KEY=" + secret + "\n",
        }
        for name, content in sources.items():
            self.stage(name, content)
        result = self.scan()
        self.assertEqual(result.returncode, 1)
        for name in sources:
            self.assertIn(name, result.stderr)
        self.assertNotIn(secret, result.stdout + result.stderr)

    def test_provider_tokens_are_blocked_even_in_comments(self):
        secret = "sk-" + "8" * 32
        self.stage("runner.py", "# " + secret + "\n")
        result = self.scan()
        self.assertEqual(result.returncode, 1)
        self.assertIn("provider credential", result.stderr)
        self.assertNotIn(secret, result.stdout + result.stderr)

    def test_scanner_uses_staged_content_not_working_tree(self):
        secret = "sk-" + "9" * 32
        path = self.stage("note.txt", "safe note\n")
        path.write_text(secret)
        self.assertEqual(self.scan().returncode, 0)
        self.stage("note.txt", secret)
        path.write_text("safe note\n")
        self.assertEqual(self.scan().returncode, 1)

    def test_invalid_python_does_not_allow_literal_credentials(self):
        secret = "S" + "6" * 30
        self.stage("broken.py", 'api_key = "' + secret + '"\ninvalid (\n')
        self.assertEqual(self.scan().returncode, 1)


if __name__ == "__main__":
    unittest.main()
