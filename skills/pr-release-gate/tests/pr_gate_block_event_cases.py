"""Payloads that drive the release-gate hook down each refusal path, for the block-event tests.

Not a test file. `test_block_events.py` runs these through the real hook entry point
(`pr_release_gate.py hook`, a subprocess), and `python pr_gate_block_event_cases.py <gate> > golden.json`
prints the decision of any copy of the gate, which is how `fixtures/block_events_golden.json`
was made from the gate as it was BEFORE block events were added (origin/main 6db55a1e).

A case is (id, how the payload is built, the command or raw text, the reason id its refusal
must record or None for an allowed command, whether stderr is compared byte for byte).
`exact` is False only where the message holds text from this machine (an OS error).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hook-block-report" / "scripts"))
import block_event_golden as golden  # noqa: E402

P = "git" + " push"
G = "gh" + " pr"

CASES = [
    ("not-json", "raw", "notjson", "malformed-payload", True),
    ("no-input", "raw", json.dumps({"tool_name": "Bash"}), "missing-tool-input", True),
    ("empty-command", "raw", json.dumps({"tool_name": "Bash", "tool_input": {"command": ""}}),
     "missing-command", True),
    ("service-merge", "raw", json.dumps({"tool_name": "mcp__github__merge_pull_request",
                                         "tool_input": {"owner": "a", "repo": "b", "pullNumber": 3}}),
     "service-release", True),
    ("two-folders", "two-folders", "", "folder-invalid", True),
    ("wsl-bad-flag", "bash", "wsl.exe --bogus x -- " + P, "wsl-shape", True),
    ("wsl-behind-env", "bash", "env wsl.exe -- " + P, "wsl-unchained", True),
    ("git-alias", "bash", "git -c alias.p='!" + P + "' p", "hidden-release", True),
    ("substitution-release", "bash", "$(echo " + P + ")", "substitution-hides-release", True),
    ("backtick-release", "bash", "x=`" + P + "`; echo $x", "substitution-hides-release", True),
    ("multiline", "bash", "echo a\n" + P, "multiline-git", True),
    ("substitution-near", "bash", "echo \"$(date)\" " + P, "shell-substitution-near-git", True),
    ("no-verify", "bash", P + " --no-verify", "no-verify-flag", True),
    ("force-push", "bash", P + " --force origin x", "force-push-flag", True),
    ("pr-lookalike", "bash", "gh pr-release merge 3", "gh-pr-lookalike", True),
    ("pr-nonliteral", "bash", G + " $A 3", "gh-pr-nonliteral", True),
    ("pr-no-action", "bash", G + " --draft", "gh-pr-nonliteral", True),
    ("pr-merge", "bash", G + " merge 3", "gh-pr-agent-forbidden", True),
    ("pr-ready", "bash", G + " ready 3", "gh-pr-agent-forbidden", True),
    ("pr-create-not-draft", "bash", G + " create --title t", "pr-create-not-draft", True),
    ("pr-repo-flag", "bash", G + " create --draft --repo a/b", "gh-repo-flag", True),
    ("git-dir", "bash", "GIT_DIR=x " + P, "git-target-override", True),
    ("env-before-push", "bash", "env " + P, "release-not-plain", True),
    ("wsl-env-push", "bash", "wsl.exe -- env " + P, "release-not-plain", True),
    ("wsl-merge", "bash", "wsl.exe -- " + G + " merge 3", "gh-pr-agent-forbidden", True),
    ("wsl-create", "bash", "wsl.exe -- " + G + " create", "pr-create-not-draft", True),
    ("served-shell", "raw", json.dumps({"tool_name": "mcp__x__run_shell", "tool_input": {"command": P}}),
     "served-shell-release", True),
    ("push-no-receipt", "bash-in-repo", P, "receipt-check-refused", False),
    ("update-branch-rebase", "bash", G + " update-branch --rebase", "update-branch-refused", True),
    ("update-branch-no-origin", "bash", G + " update-branch 3", "update-branch-refused", False),
    # allowed: nothing is written
    ("ls", "bash", "ls", None, True),
    ("git-status", "bash", "git status", None, True),
    ("draft-undo", "bash", G + " ready --undo", None, True),
    ("push-note-in-heredoc", "bash", "cat <<'EOF'\nnote: " + P + " later\nEOF", None, True),
]


class Fixture:
    """A throw-away repository and home folder, so no case reads or writes the real ones."""

    def __init__(self) -> None:
        # The name always holds a space: the receipt run on the Mac Mini works under
        # "/Volumes/Mini Mini 2T Storage/...", and a command built from an unquoted path split
        # there and nowhere else (UNI-3814 receipt, 07/12/2026). Every machine now meets it.
        self.tmp = golden.tempdir()
        root = Path(self.tmp.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.home = root / "home"
        self.home.mkdir()
        for args in (["init", "-q", "-b", "main"], ["config", "user.email", "a@b"],
                     ["config", "user.name", "n"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        (self.repo / "f").write_text("x")
        subprocess.run(["git", "add", "f"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "c"], cwd=self.repo, check=True, capture_output=True)

    def close(self) -> None:
        self.tmp.cleanup()

    def env(self, log_dir: str | None) -> dict:
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        for name in ("GH_REPO", "GIT_DIR", "GIT_WORK_TREE", "PR_RELEASE_GATE_HUMAN_OVERRIDE",
                     "CLAUDE_SESSION_ID", "HOOK_BLOCK_LOG_DIR"):
            env.pop(name, None)
        if log_dir is not None:
            env["HOOK_BLOCK_LOG_DIR"] = log_dir
        return env

    def payload(self, kind: str, value: str) -> str:
        repo = str(self.repo)
        if kind == "raw":
            return value
        if kind == "two-folders":
            return json.dumps({"tool_name": "Bash", "cwd": repo,
                               "tool_input": {"command": P, "cwd": repo + "x", "workdir": repo + "y"}})
        command = value
        if kind == "bash-in-repo":
            command = golden.command("git", "-C", repo, "push")
        return json.dumps({"tool_name": "Bash", "cwd": repo, "tool_input": {"command": command}})

    def normal(self, text: str) -> str:
        return golden.neutral(text, (self.tmp.name,))

    def run(self, gate: str, case: tuple, log_dir: str | None = None) -> tuple[int, str]:
        _, kind, value, _, _ = case
        proc = subprocess.run([sys.executable, gate, "hook"], input=self.payload(kind, value),
                              capture_output=True, text=True, env=self.env(log_dir), cwd=self.repo)
        return proc.returncode, self.normal(proc.stderr)


if __name__ == "__main__":
    fixture = Fixture()
    try:
        out = {}
        for case in CASES:
            if case[4]:
                code, stderr = fixture.run(sys.argv[1], case)
                out[case[0]] = {"code": code, "stderr": stderr}
        print(json.dumps(out, indent=1, sort_keys=True))
    finally:
        fixture.close()
