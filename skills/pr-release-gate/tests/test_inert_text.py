"""The PreToolUse hook must not refuse commands whose only link to a release is TEXT.

Audit 30/10/2026: 8 of 8 harmless probes were refused -- `git commit -m "$(cat <<'EOF' ...)"`,
quoted notes mentioning "push", `$(` inside quoted prose near a git word -- because the
obfuscation checks scanned raw text. The fix blanks only text the shell treats as data.
Quoted text that is EXECUTED (sh -c, eval, a heredoc fed to a shell or interpreter) is not
inert, so every such shape must still be refused, and the early-check message is asserted
for the shapes only those checks can catch.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "pr_release_gate.py"


def run_hook(command: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if k not in ("PR_RELEASE_GATE_HUMAN_OVERRIDE", "GH_REPO", "GIT_DIR", "GIT_WORK_TREE")}
    with tempfile.TemporaryDirectory() as cwd:
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": cwd,
                   "tool_input": {"command": command}}
        return subprocess.run([sys.executable, str(HOOK), "hook"], input=json.dumps(payload),
                              capture_output=True, text=True, cwd=cwd, env=env, timeout=60)


# (command, text the refusal must contain). None = any refusal; set only where a later
# check (no receipt in a scratch directory) would refuse the command anyway.
MUST_BLOCK = [
    ("git push", None),
    ("git -C x push", None),
    ("gh pr create", None),
    ("gh pr ready", None),
    ("gh pr merge", None),
    ("echo hi && git push", None),
    ("git status; git push origin main", None),
    ("git p$(echo u)sh", "substitution"),
    ("git p$(echo u)sh # 'x'", "substitution"),
    ("bash <<EOF\ngit push\nEOF", "multiline"),
    ("bash <<'EOF'\ngit push\nEOF", "multiline"),
    ("cat <<EOF | bash\ngit push\nEOF", "multiline"),
    ("cat <<'EOF' | bash\ngit push\nEOF", "multiline"),
    ("python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['git','push'])\nEOF", "multiline"),
    ('sh -c "git push"', None),
    ("sh -c 'git push'", None),
    ('eval "git push"', None),
    ("eval 'git push'", None),
    ("sh -c 'git p$(echo u)sh'", "substitution"),
    ("$(echo b)ash -c 'git p$(echo u)sh'", "substitution"),
    ("'bash' <<'EOF'\ngit push\nEOF", "multiline"),
    ("echo \"cat <<'EOF'\"\ngit p$(echo u)sh\nEOF", "substitution"),
    ("cat <<-'EOF'\n\tEOF\ngit push\nEOF", "multiline"),
    ("# it's\ngit p$(echo u)sh", "substitution"),
    ("echo 'a'b; git p$(echo u)sh", "substitution"),
    ("git commit -m \"$(cat <<'EOF'\nfix\nEOF\n)\" && git push", None),
    ("git commit -m \"$(git p$(echo u)sh)\"", "substitution"),
    ("bash -c \"$(cat <<'EOF'\ngit push\nEOF\n)\"", "multiline"),
    # Cursor review of 4fe0a17f: blanking $(date) let a redefined date build the verb
    ("date() { echo u; }; git p$(date)sh", "substitution"),
    ("date() { echo u; }\ngit p$(date +%F)sh", "substitution"),
    ("git p$(date +u)sh", "substitution"),
    # text the shell EXECUTES must never be blanked: functions, aliases, trap, sed e, ssh
    ("cat() { git push; }; cat <<'EOF'\nnote\nEOF", None),
    ("cat() { bash; }\ncat <<'EOF'\ngit push\nEOF", "multiline"),
    ("alias cat=bash\ncat <<'EOF'\ngit push\nEOF", "multiline"),
    ("alias x='git push'\nx", "multiline"),
    ("git() { command git push; }; git status", None),
    ("echo hi\ntrap 'git push' EXIT", "multiline"),
    ("echo hi\nsed -n '1e git push' f", "multiline"),
    ("echo hi\nsed 's/x/git push/e' f", "multiline"),
    ("echo hi\nssh host 'git push'", "multiline"),
    ("echo hi\nPROMPT_COMMAND='git push'", "multiline"),
    ("echo hi\nwatch 'git push'", "multiline"),
    ("command cat <<'EOF'\ngit push\nEOF", "multiline"),
    ("cat <<'EOF'\nnote\nEOF\ngit push", "multiline"),
]

MUST_ALLOW = [
    # the audit's false positives
    "cat > /tmp/n.md <<'EOF'\nThe hook blocks $(...) near git commands.\nEOF",
    "cat > /tmp/n.md <<'EOF'\nWe will push later.\nEOF",
    "git commit -m \"$(cat <<'EOF'\nfix: thing\nEOF\n)\"",
    "grep -n '$(git' /tmp/file.txt",
    "cat > /tmp/n.md <<'EOF'\nsee gh pr 12 for details\nEOF",
    # the sed edit that was refused the same day
    "sed -i '' 's/old/$(security find-generic-password)/' script.sh",
    # the asked-for allow cases
    "git commit -m \"$(cat <<'EOF'\nmention push and gh pr create in prose\nEOF\n)\"",
    "git add -A && git commit -m \"$(cat <<'EOF'\nwe do not push here\nEOF\n)\"",
    "grep -n push file",
    'echo "remember to push"',
    "echo 'remember to push'",
]

# Executes its body; text that merely mentions push cannot be told apart from a real call.
KNOWN_STILL_REFUSED = [
    # over-blocks kept on purpose: a $(date) is a real substitution next to git
    'echo "run $(date) then git status"',
    'git log --since="$(date -v-1d +%F)"',"python3 - <<'EOF'\nprint('git push is gated')\nEOF"]


class InertTextHook(unittest.TestCase):
    def test_harmless_text_is_allowed(self):
        for command in MUST_ALLOW:
            with self.subTest(command=command):
                result = run_hook(command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_real_release_shapes_stay_blocked(self):
        for command, needle in MUST_BLOCK:
            with self.subTest(command=command):
                result = run_hook(command)
                self.assertEqual(result.returncode, 2, "ALLOWED: " + command)
                if needle:
                    self.assertIn(needle, result.stderr)

    def test_known_over_blocks_stay_refused(self):
        for command in KNOWN_STILL_REFUSED:
            with self.subTest(command=command):
                self.assertEqual(run_hook(command).returncode, 2)


if __name__ == "__main__":
    unittest.main()
