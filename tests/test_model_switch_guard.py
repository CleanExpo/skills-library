#!/usr/bin/env python3
"""scripts/model-switch/pre_model_switch_guard.py must let the desktop app move a session
to an approved model, and must refuse every other move off Opus with a reason (UNI-3630).

The desktop app sends a switch with source "sdk" and cannot show a confirm box, so an
"ask" from the guard became a silent refusal: ~/.claude/logs/model-switches.log on the
MacBook holds ten `sdk claude-fable-5-2 -> claude-sonnet-5-5` attempts, every one refused.
Phill approved Sonnet as the model the app may switch to (founder batch, 12/12/2026).

Each case runs the real guard as a child process with a fake HOME (its log goes there)
and reads the decision it prints. The first two cases fail on the old guard, which
answered "ask" for both; that is the positive control that this suite can fail.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(os.environ.get("SKILLS_LIBRARY_ROOT", Path(__file__).resolve().parents[1]))
GUARD = Path(os.environ.get("MODEL_SWITCH_GUARD", ROOT / "scripts/model-switch/pre_model_switch_guard.py"))


def run_guard(source, frm, to, extra_env=None):
    """Return (exit_code, decision). decision is None when the guard printed nothing."""
    with tempfile.TemporaryDirectory() as home:
        env = {k: v for k, v in os.environ.items()
               if k not in ("CLAUDE_KEEP_MODEL_FAMILY", "CLAUDE_SDK_APPROVED_FAMILIES")}
        env["HOME"] = home
        env.update(extra_env or {})
        payload = {"from_model": frm, "to_model": to, "requested_model": to, "source": source,
                   "context_tokens": 1000, "prompt_cache_warm": True,
                   "estimated_cache_write_usd": 0.01}
        proc = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(payload),
                              capture_output=True, text=True, env=env, timeout=30)
        out = proc.stdout.strip()
        if not out:
            return proc.returncode, None
        return proc.returncode, json.loads(out)["hookSpecificOutput"]["permissionDecision"]


def allowed(result):
    code, decision = result
    return code == 0 and decision in (None, "allow")


class DesktopAppSwitches(unittest.TestCase):
    def test_app_can_move_fable_to_sonnet(self):
        # The exact switch Phill was refused on 29/11/2026.
        self.assertTrue(allowed(run_guard("sdk", "claude-fable-5-2", "claude-sonnet-5-5")))

    def test_app_can_move_opus_to_sonnet_with_long_context_suffix(self):
        self.assertTrue(allowed(run_guard("sdk", "claude-opus-5-5[1m]", "claude-sonnet-5-5[1m]")))

    def test_app_switch_to_unapproved_model_is_denied_not_asked(self):
        # An "ask" cannot be shown in the app; an explicit deny carries the reason.
        for to in ("claude-haiku-5-5", "claude-fable-5-2"):
            with self.subTest(to=to):
                self.assertEqual(run_guard("sdk", "claude-opus-5-5", to), (0, "deny"))

    def test_app_switch_to_opus_still_passes(self):
        self.assertTrue(allowed(run_guard("sdk", "claude-fable-5-2", "claude-opus-5-5")))

    def test_approved_list_can_be_widened_by_environment(self):
        env = {"CLAUDE_SDK_APPROVED_FAMILIES": "sonnet, fable"}
        self.assertTrue(allowed(run_guard("sdk", "claude-opus-5-5", "claude-fable-5-2", env)))
        self.assertEqual(run_guard("sdk", "claude-opus-5-5", "claude-haiku-5-5", env), (0, "deny"))


class InteractiveSwitchesUnchanged(unittest.TestCase):
    def test_terminal_and_picker_still_ask_before_leaving_opus(self):
        for source in ("command", "picker"):
            for to in ("claude-sonnet-5-5", "claude-haiku-5-5"):
                with self.subTest(source=source, to=to):
                    self.assertEqual(run_guard(source, "claude-opus-5-5", to), (0, "ask"))

    def test_terminal_switch_to_opus_passes(self):
        self.assertTrue(allowed(run_guard("command", "claude-sonnet-5-5", "claude-opus-5-5")))

    def test_unknown_source_still_asks(self):
        self.assertEqual(run_guard("?", "?", "?"), (0, "ask"))


if __name__ == "__main__":
    unittest.main()
