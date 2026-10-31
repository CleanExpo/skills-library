"""The Stop-hook reviewer must boot minimally and must keep its recursion guards (UNI-3113)."""
import importlib.util
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

PATH = pathlib.Path(__file__).resolve().parent.parent / "hooks" / "discipline" / "reviewer.py"


def load():
    spec = importlib.util.spec_from_file_location("discipline_reviewer", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ReviewerBoot(unittest.TestCase):
    def capture(self):
        mod = load()
        role = next(iter(mod.REVIEWER_PROMPTS))
        done = subprocess.CompletedProcess([], 0, '{"verdict":"YES","confidence":"high","reason":"ok"}', "")
        with mock.patch.object(mod.subprocess, "run", return_value=done) as run:
            mod.review(role, "draft text")
        return run.call_args

    def test_no_mcp_plugins_tools_or_project_dir(self):
        call = self.capture()
        argv = call.args[0]
        self.assertIn("--setting-sources", argv)
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
        self.assertIn("--strict-mcp-config", argv)
        self.assertEqual(argv[argv.index("--mcp-config") + 1], '{"mcpServers":{}}')
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertIn("--no-chrome", argv)
        self.assertIn("--disable-slash-commands", argv)
        self.assertEqual(call.kwargs.get("cwd"), tempfile.gettempdir())

    def test_recursion_guards_survive(self):
        call = self.capture()
        argv = call.args[0]
        self.assertEqual(argv[argv.index("--settings") + 1], '{"disableAllHooks": true}')
        self.assertEqual(call.kwargs["env"]["PI_REVIEWER_CHILD"], "1")


if __name__ == "__main__":
    unittest.main()
