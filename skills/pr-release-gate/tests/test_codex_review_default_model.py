"""The Codex review lane uses GPT-6.3 Astra by default (UNI-3954).

Phill, 13/12/2026: "make Astra the default for all Codex reviews". Before this change the
lane pinned every review to gpt-6-sol unless CODEX_REVIEW_MODEL said otherwise. The override
must still win, so a round can be moved to Sol when the ChatGPT allowance runs short, and an
empty value must still mean the account default (no -m flag).

Each case imports independent_review in a fresh interpreter, because the default is read
from the environment at import time.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"

PROBE = r"""
import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import independent_review as ir
with tempfile.TemporaryDirectory() as tmp:
    cmd, _ = ir._codex_cmd("/bin/codex", Path(tmp) / "out" / "report.json",
                           protect=Path(tmp) / "candidate")
model = None
if "-m" in cmd:
    i = cmd.index("-m")
    model = cmd[i + 1]
print(json.dumps({"default": ir.CODEX_REVIEW_MODEL, "argv_model": model}))
"""


def _probe(env_value):
    env = {k: v for k, v in os.environ.items() if k != "CODEX_REVIEW_MODEL"}
    if env_value is not None:
        env["CODEX_REVIEW_MODEL"] = env_value
    p = subprocess.run([sys.executable, "-c", PROBE, str(SCRIPTS)], env=env,
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise AssertionError(f"probe failed: {p.stderr[-2000:]}")
    return json.loads(p.stdout.strip().splitlines()[-1])


class CodexReviewDefaultModelTests(unittest.TestCase):
    def test_unset_means_gpt_6_3_astra(self):
        got = _probe(None)
        self.assertEqual(got["default"], "gpt-6.3-astra")
        self.assertEqual(got["argv_model"], "gpt-6.3-astra")

    def test_explicit_value_still_wins(self):
        got = _probe("gpt-6-sol")
        self.assertEqual(got["argv_model"], "gpt-6-sol")

    def test_empty_value_means_account_default(self):
        got = _probe("")
        self.assertIsNone(got["argv_model"])


if __name__ == "__main__":
    unittest.main()
