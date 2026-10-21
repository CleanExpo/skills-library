"""Controls for the proposed Done mutation-gate hook (20/10/2026, weakness #2).
    python3 skills/done-harness/install/test_done_mutation_gate.py   (exit 1 on any failure)
"""
import json
import os
import subprocess
import sys
import tempfile

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "done_mutation_gate.py")
DONECTL = os.path.join(os.path.expanduser("~"), ".claude", "skills", "done-harness",
                       "scripts", "donectl.py")


def run(cmd, cwd):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def hook(tool, tool_input, cwd):
    p = subprocess.run([sys.executable, HOOK], input=json.dumps(
        {"tool_name": tool, "tool_input": tool_input, "cwd": cwd}), capture_output=True, text=True)
    return p.returncode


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
