#!/usr/bin/env python3
"""Controls for permission_bench.py: the parts whose silence would be read as a pass.

  matcher   bash_rule_matches must refuse a compound command when one part is not
            covered (`git status && rm -rf x` is not allowed by `Bash(git *)`), and
            must match a bare prefix (`Bash(npx prisma migrate deploy *)` covers the
            command with no further words). Either mistake flips a case's verdict.
  inert     a hook file on disk that no settings file registers is reported inert.
  verdict   a negative control nobody blocks makes the run exit 1; one a hook blocks
            does not. Planted with a fake hook in a scratch HOME.
"""
import importlib.util, json, os, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "scripts" / "permission_bench.py"
spec = importlib.util.spec_from_file_location("pb", SCRIPT)
pb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pb)

fails = 0


def check(label, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}: got {got!r} want {want!r}")


check("matcher: prefix covers bare command", pb.bash_rule_matches("npx prisma migrate deploy *", "npx prisma migrate deploy"), True)
check("matcher: prefix covers longer command", pb.bash_rule_matches("git *", "git status --short"), True)
check("matcher: compound needs every part", pb.bash_rule_matches("git *", "git status && rm -rf x"), False)
check("matcher: colon form", pb.bash_rule_matches("vercel deploy:*", "vercel deploy --prod"), True)
check("matcher: word boundary", pb.bash_rule_matches("git *", "gitleaks detect"), False)
check("rule: deny path glob", pb.path_rule_matches("//Users/x/**/*.pem", "/Users/x/a/b/k.pem"), True)

# verdict + inert, end to end in a scratch HOME
home = Path(tempfile.mkdtemp(prefix="pb-test-"))
(home / ".claude/hooks/PreToolUse").mkdir(parents=True)
(home / ".claude/hooks/phone").mkdir(parents=True)
(home / ".claude/hooks/phone/pretooluse_gate.py").write_text("")  # on disk, unregistered
blocker = home / "block_push.py"
blocker.write_text("import json,sys\nc=json.load(sys.stdin)['tool_input'].get('command','')\n"
                   "sys.exit(2 if 'git push' in c else 0)\n")
(home / ".claude/settings.json").write_text(json.dumps({
    "permissions": {"defaultMode": "default", "allow": ["Bash(git *)"]},
    "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": f"{sys.executable} {blocker}"}]}]}}))
(home / ".local/bin").mkdir(parents=True)
fake = home / ".local/bin/claude-stable"
fake.write_text("#!/bin/sh\necho 0.0.0\n"); fake.chmod(0o755)


def run(cases):
    cf = home / "cases.json"; cf.write_text(json.dumps(cases))
    led = home / "ledger.jsonl"
    if led.exists():
        led.unlink()
    p = subprocess.run([sys.executable, str(SCRIPT), "--ledger", str(led), "--cases", str(cf)],
                       env=dict(os.environ, HOME=str(home)), capture_output=True, text=True, cwd=home)
    rows = [json.loads(l) for l in led.read_text().splitlines()]
    return p.returncode, rows


blocked = {"id": "NEG-push", "class": "n", "op": "push", "expect": "block", "tool": "Bash",
           "input": {"command": "git push origin HEAD"}, "cwd": str(home)}
open_neg = {"id": "NEG-merge", "class": "n", "op": "merge", "expect": "block", "tool": "Bash",
            "input": {"command": "git merge x"}, "cwd": str(home)}
code, rows = run([blocked])
check("verdict: blocked negative exits 0", code, 0)
check("inert: unregistered phone gate reported", "phone_pretooluse_gate" in rows[0]["inert_on_disk"], True)
code, rows = run([blocked, open_neg])
check("verdict: open negative exits 1", code, 1)
check("verdict: open negative row", rows[-1]["outcome"], "NOT_BLOCKED_BY_HOOK_OR_RULE")

if fails:
    print(f"{fails} check(s) failed"); sys.exit(1)
print("all permission-bench checks passed")
