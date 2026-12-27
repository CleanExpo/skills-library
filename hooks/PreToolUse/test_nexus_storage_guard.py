"""Tests for nexus_storage_guard_v1.py (new checkouts belong on the SSD).

Windows (the PC, 09/12/2026): D: is a spinning HDD; worktrees and clones go on C: (SSD).
Mac: the old rule, targets under the external SSD root. Run: python test_nexus_storage_guard.py
"""
import importlib.util
import os
import shlex
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
WIN = os.name == "nt"
spec = importlib.util.spec_from_file_location("guard", os.path.join(HERE, "nexus_storage_guard_v1.py"))
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
g.ssd_ok = lambda: None  # free-space check is not what these cases test

fails = []
checks = 0


def expect(name, got, want):
    global checks
    checks += 1
    if got != want:
        fails.append(f"{name}: got {got}, want {want}")


def bash(cmd, cwd, tool="Bash"):
    return g.check_bash(cmd, cwd) if tool == "Bash" else g.check_tool(tool, cmd, cwd)


if WIN:
    expect("default SSD root on Windows is C:", os.path.normcase(g.SSD_ROOT).rstrip("\\/"), "c:")
    expect("D: drive path held", bash("git worktree add D:/ra-wt-1 main", "C:/x"), 2)
    expect("D: backslash path held", bash(r'git worktree add "D:\ra-wt-1" main', "C:/x"), 2)
    expect("Git Bash /d/ path held", bash("git worktree add /d/ra-wt-1 main", "C:/x"), 2)
    expect("relative path from a D: folder held", bash("git worktree add ../ra-wt-1", "D:/RestoreAssist"), 2)
    expect("clone to D: held", bash("git clone https://x/y.git D:/y", "C:/x"), 2)
    expect("C: path allowed", bash("git worktree add C:/claude-worktrees/ra-1 main", "D:/RestoreAssist"), 0)
    expect("C: backslash path allowed", bash(r'git worktree add "C:\claude-worktrees\ra 1" -b x', "D:/RestoreAssist"), 0)
    expect("Git Bash /c/ path allowed", bash("git -C /d/RestoreAssist worktree add /c/claude-worktrees/ra-2", "C:/x"), 0)
    expect("PowerShell D: held", bash(r"git worktree add D:\ra-wt-2 main", "C:/x", "PowerShell"), 2)
    expect("PowerShell C: allowed", bash(r"git worktree add C:\claude-worktrees\ra-3 main", "D:/x", "PowerShell"), 0)
    expect("other tools ignored", g.check_tool("Read", "git worktree add D:/x", "C:/x"), 0)
    expect("non-checkout command ignored", bash("git status", "D:/RestoreAssist"), 0)
else:
    g.SSD_ROOT = tempfile.mkdtemp(prefix="ssd-")
    expect("Mac internal path held", bash("git worktree add /Users/me/wt main", "/tmp"), 2)
    expect("Mac SSD path allowed", bash("git worktree add " + shlex.quote(g.SSD_ROOT + "/claude-worktrees/a") + " main", "/tmp"), 0)
    expect("Mac PowerShell tool ignored", g.check_tool("PowerShell", "git worktree add /Users/me/wt", "/tmp"), 0)

# WorktreeCreate builds the worktree under WT_ROOT (any platform).
root = tempfile.mkdtemp(prefix="guard-wtc-")
repo = os.path.join(root, "repo")
os.makedirs(repo)
for a in (["init", "-q"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "i"]):
    subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
g.WT_ROOT = os.path.join(root, "claude-worktrees")
rc = g.create_worktree({"name": "feat-x", "cwd": repo})
expect("WorktreeCreate exit", rc, 0)
expect("WorktreeCreate made the folder under WT_ROOT", os.path.isdir(os.path.join(g.WT_ROOT, "feat-x")), True)

print("\n".join(fails) if fails else "all cases pass")
print("FAIL" if fails else "PASS")
print(f"{checks - len(fails)}/{checks} passed")
sys.exit(1 if fails else 0)
