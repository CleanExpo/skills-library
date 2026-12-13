"""The storage guard must not read `git worktree add` or `git clone` inside a commit message (UNI-3584).

`git commit -m 'docs: explain git worktree add usage'` was held as a checkout to an unknown place,
because the guard searched the raw command text and split it on `;` and `&&` inside the quotes.

The fix removes ONLY the message value of `git commit` and `git tag` before the existing test runs,
and only when the whole command reads cleanly (balanced quotes, no `$(`, backtick, `<(`, `>(` or
heredoc). Anything else is judged exactly as before. Every case runs the real hook as a process
with a JSON payload and checks the exit code and, for a hold, the guard's own reason text.

Run: python test_nexus_storage_guard_messages.py
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "hooks", "lib"))
from hook_entry import home_env  # noqa: E402

GUARD = os.environ.get("GUARD_PATH") or os.path.join(HERE, "nexus_storage_guard_v1.py")
WIN = os.name == "nt"
OFF = "D:/off-ssd/wt" if WIN else "/Users/nobody/off-ssd/wt"   # a target outside the SSD root
CWD = "C:/x" if WIN else "/tmp"
HOLD_TEXT = "STORAGE GUARD HOLD"
PERMIT, HOLD = 0, 2


def run(command, tool="Bash"):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool,
               "tool_input": {"command": command}, "cwd": CWD}
    import tempfile
    home = tempfile.mkdtemp(prefix="guard-msg-home-")
    done = subprocess.run([sys.executable, GUARD], input=json.dumps(payload), text=True,
                          capture_output=True, env=dict(os.environ, **home_env(home)), timeout=60)
    return done.returncode, done.stderr


CASES = [
    # --- a message that only talks about a checkout: permitted ---------------------------------
    (PERMIT, "single-quoted message names worktree add",
     "git commit -m 'docs: explain git worktree add usage'"),
    (PERMIT, "double-quoted message names worktree add and clone",
     'git commit -m "docs: explain git clone and git worktree add"'),
    (PERMIT, "a separator inside the quotes does not split the message",
     "git commit -am 'x; git worktree add " + OFF + "'"),
    (PERMIT, "--message=TEXT", "git -C /some/repo commit --message='about git clone https://x/y.git ok'"),
    (PERMIT, "two -m values", "git commit -m 'git clone https://x/y.git' -m 'git worktree add y'"),
    (PERMIT, "annotated tag message", "git tag -a v1 -m 'git worktree add'"),
    (PERMIT, "after a real command", "git add -A && git commit -m 'git worktree add thing'"),
    (PERMIT, "a message with a plain dollar variable", "git commit -m 'git worktree add $HOME'"),
    # --- a real checkout, anywhere in the same command: still held ---------------------------
    (HOLD, "real worktree add after a commit", "git commit -m 'x'; git worktree add " + OFF),
    (HOLD, "real clone after a commit", "git commit -m x && git clone https://x/y.git " + OFF),
    (HOLD, "real worktree add before a commit", "git worktree add " + OFF + " && git commit -m 'x'"),
    (HOLD, "substitution in a double-quoted message", 'git commit -m "$(git worktree add ' + OFF + ')"'),
    (HOLD, "backtick in a double-quoted message", 'git commit -m "`git worktree add ' + OFF + '`"'),
    (HOLD, "substitution beside a quoted message", "git commit -m 'x' && echo $(git worktree add " + OFF + ")"),
    (HOLD, "heredoc message", "git commit -F - <<'EOF'\ngit worktree add " + OFF + "\nEOF"),
    (HOLD, "unbalanced quote falls back to the old reading", "git commit -m 'x; git worktree add " + OFF),
    (HOLD, "bash -c carries the command in quotes", "bash -c 'git worktree add " + OFF + "'"),
    (HOLD, "git alias value that runs a checkout",
     "git -c 'alias.x=!git worktree add " + OFF + "' commit -m y"),
    (HOLD, "a flag value is not a message", "git commit --author='git worktree add " + OFF + " <a@b>' -m y"),
    (HOLD, "git push has no message to remove", "git push -o 'git worktree add " + OFF + "'"),
    # named limit, unchanged: only a commit or tag message is read as text
    (HOLD, "echo of the words is still held (named limit)", "echo 'git worktree add " + OFF + "'"),
]

fails = 0
for want, label, command in CASES:
    code, err = run(command)
    if code != want:
        fails += 1
        print(f"FAIL {label}: want exit {want}, got {code} for {command!r}: {err.strip()[:120]!r}")
    elif want == HOLD and HOLD_TEXT not in err:
        fails += 1
        print(f"FAIL {label}: held, but not by the storage guard's own message: {err.strip()[:120]!r}")

other, _ = run("git commit -m 'git worktree add x'", tool="Read")
if other != PERMIT:
    fails += 1
    print("FAIL a tool other than Bash is ignored")

print(f"{len(CASES) + 1 - fails}/{len(CASES) + 1} passed")
sys.exit(1 if fails else 0)
