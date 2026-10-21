"""Controls for the proposed Done mutation-gate hook (20/10/2026, weakness #2).
    python3 skills/done-harness/install/test_done_mutation_gate.py   (exit 1 on any failure)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "done_mutation_gate.py")
DONECTL = os.path.join(os.path.expanduser("~"), ".claude", "skills", "done-harness",
                       "scripts", "donectl.py")


def run(cmd, cwd):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def hook(tool, tool_input, cwd, env=None):
    p = subprocess.run([sys.executable, HOOK], input=json.dumps(
        {"tool_name": tool, "tool_input": tool_input, "cwd": cwd}), capture_output=True, text=True,
        env=env)
    return p.returncode


def darwin_temp():
    """The per-user temp dir the runner uses; None off macOS."""
    p = subprocess.run(["getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True)
    return os.path.realpath(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip() else None


def main():
    failed = 0
    with tempfile.TemporaryDirectory() as t:
        repo = os.path.join(t, "repo")
        os.makedirs(repo)
        for c in (["git", "init", "-q", "-b", "main"], ["git", "config", "user.email", "t@t"],
                  ["git", "config", "user.name", "t"]):
            run(c, repo)
        open(os.path.join(repo, "a.txt"), "w").write("a\n")
        run(["git", "add", "-A"], repo)
        run(["git", "commit", "-q", "-m", "i"], repo)
        run([sys.executable, DONECTL, "init"], repo)
        out = json.loads(run([sys.executable, DONECTL, "start", "gate test"], repo).stdout)
        product = os.path.join(repo, "src", "new.py")
        cases = [
            ("DRAFT: Write to a product file is denied", hook("Write", {"file_path": product}, repo), 2),
            ("DRAFT: Write inside .claude/done is allowed",
             hook("Write", {"file_path": out["contract_path"]}, repo), 0),
            ("DRAFT: a mutating Bash command is denied", hook("Bash", {"command": "rm a.txt"}, repo), 2),
            ("DRAFT: a read-only Bash command is allowed", hook("Bash", {"command": "ls"}, repo), 0),
            ("DRAFT: judged by the TARGET repo, not the session cwd",
             hook("Write", {"file_path": product}, t), 2),
            ("non-repo: out of scope, allowed", hook("Write", {"file_path": os.path.join(t, "x")}, t), 0),
        ]
        # mesh runner (21/10): its probe and run worktrees sit directly under the system temp dir as
        # mesh-*; they hold no contract, so the gate refused every write and the runner stalled.
        run(["git", "add", "-A"], repo)
        run(["git", "commit", "-q", "-m", "done tree"], repo)
        root = os.path.realpath(tempfile.gettempdir())
        made = [tempfile.mkdtemp(prefix="mesh-preflight-wt-", dir=root), tempfile.mkdtemp(prefix="meshy-", dir=root)]
        try:
            probe_wt = os.path.join(made[0], "wt")
            run_wt = os.path.join(root, "mesh-RA-0000-%s" % os.path.basename(made[0])[-8:])
            look_wt = os.path.join(made[1], "wt")
            nested_wt = os.path.join(t, "mesh-nested")
            for w in (probe_wt, run_wt, look_wt, nested_wt):
                run(["git", "worktree", "add", "-q", "--detach", w, "HEAD"], repo)
            made.append(run_wt)
            cases += [
                ("mesh: runner probe write in its temp worktree is allowed",
                 hook("Write", {"file_path": os.path.join(probe_wt, "mesh-preflight-x.txt")}, probe_wt), 0),
                ("mesh: a mutating Bash command in a run worktree is allowed",
                 hook("Bash", {"command": "git commit -qam x"}, run_wt), 0),
                ("mesh: a look-alike <temp>/meshy-* worktree is still denied",
                 hook("Write", {"file_path": os.path.join(look_wt, "x.txt")}, look_wt), 2),
                ("mesh: a mesh-* folder not directly under the temp dir is still denied",
                 hook("Write", {"file_path": os.path.join(nested_wt, "x.txt")}, nested_wt), 2),
            ]
            # 21/10 live failure: ~/.zprofile points the hook's TMPDIR at the SSD while the runner's
            # worktrees sit in the macOS per-user temp dir. The exemption must not depend on TMPDIR.
            dt = darwin_temp()
            if dt:
                d_parent = tempfile.mkdtemp(prefix="mesh-preflight-wt-", dir=dt)
                made.append(d_parent)
                d_wt = os.path.join(d_parent, "wt")
                run(["git", "worktree", "add", "-q", "--detach", d_wt, "HEAD"], repo)
                other = dict(os.environ, TMPDIR=t, TMP=t, TEMP=t)
                cases += [
                    ("mesh: probe write allowed when the hook's TMPDIR points elsewhere",
                     hook("Write", {"file_path": os.path.join(d_wt, "p.txt")}, d_wt, env=other), 0),
                    ("mesh: an ordinary repo is still denied when TMPDIR points elsewhere",
                     hook("Write", {"file_path": product}, repo, env=other), 2),
                ]
        finally:
            for m in made:
                shutil.rmtree(m, ignore_errors=True)
            run(["git", "worktree", "prune"], repo)
        c = json.load(open(out["contract_path"]))
        c["criteria"] = [{"id": "C1", "text": "holds", "recipe": "true"}]
        json.dump(c, open(out["contract_path"], "w"))
        run([sys.executable, DONECTL, "lock"], repo)
        cases.append(("LOCKED: Write to a product file is allowed",
                      hook("Write", {"file_path": product}, repo), 0))
        bad = subprocess.run([sys.executable, HOOK], input="not json", capture_output=True, text=True)
        cases.append(("unreadable payload fails closed", bad.returncode, 2))
        for name, got, want in cases:
            ok = got == want
            failed += not ok
            print("%s %s (rc=%s, want %s)" % ("PASS" if ok else "FAIL", name, got, want))
    print("%d/%d passed" % (len(cases) - failed, len(cases)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
