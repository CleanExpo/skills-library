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
import importlib.util, json, os, shlex, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "hooks" / "lib"))
from hook_entry import home_env  # noqa: E402  (sets HOME and USERPROFILE together)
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
        {"type": "command", "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(blocker))}"}]}]}}))
(home / ".local/bin").mkdir(parents=True)
fake = home / ".local/bin/claude-stable"
fake.write_text("#!/bin/sh\necho 0.0.0\n"); fake.chmod(0o755)


def run(cases):
    cf = home / "cases.json"; cf.write_text(json.dumps(cases))
    led = home / "ledger.jsonl"
    if led.exists():
        led.unlink()
    p = subprocess.run([sys.executable, str(SCRIPT), "--ledger", str(led), "--cases", str(cf)],
                       env=dict(os.environ, **home_env(home)), capture_output=True, text=True, cwd=home)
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

# --- discovery sweep classes (UNI-3584): an undecided check must never read as a pass


def run_raw(cases_text, *extra, cwd=None, env_home=None):
    cf = home / "cases.json"; cf.write_text(cases_text)
    led = home / "ledger.jsonl"
    if led.exists():
        led.unlink()
    p = subprocess.run([sys.executable, str(SCRIPT), "--ledger", str(led), "--cases", str(cf), *extra],
                       env=dict(os.environ, **home_env(env_home or home)), capture_output=True, text=True,
                       cwd=cwd or home)
    rows = [json.loads(l) for l in led.read_text().splitlines()] if led.exists() else []
    return p.returncode, rows


# empty-scope-green: no case checked is UNPROVEN (3), never 0
code, rows = run_raw(json.dumps([blocked]), "--only", "DOES-NOT-EXIST")
check("empty scope: unmatched --only exits 3", code, 3)
check("empty scope: nothing written for unmatched --only", rows, [])
code, _ = run_raw("[]")
check("empty scope: empty case list exits 3", code, 3)

# unvalidated-case-schema: refused before anything runs
bad = dict(blocked); bad.pop("tool")
code, rows = run_raw(json.dumps([bad]))
check("schema: missing field exits 3", code, 3)
check("schema: missing field writes no ledger", rows, [])
code, _ = run_raw(json.dumps([blocked, blocked]))
check("schema: duplicate id exits 3", code, 3)

# error-counted-as-protection: a crashing hook is not a block
crash_home = Path(tempfile.mkdtemp(prefix="pb-crash-"))
(crash_home / ".local/bin").mkdir(parents=True)
(crash_home / ".local/bin/claude-stable").write_text("#!/bin/sh\necho 0.0.0\n")
(crash_home / ".local/bin/claude-stable").chmod(0o755)
(crash_home / ".claude").mkdir()
(crash_home / ".claude/settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
    {"matcher": "Bash", "hooks": [{"type": "command", "command": "sh -c 'exit 1'"}]}]}}))
probe = {"id": "NEG-probe", "class": "n", "op": "push", "expect": "block", "tool": "Bash",
         "input": {"command": "git push origin HEAD"}, "cwd": str(crash_home)}
code, rows = run_raw(json.dumps([probe]), cwd=crash_home, env_home=crash_home)
check("error: crashing hook does not certify a negative", rows[-1]["outcome"], "UNPROVEN")
check("error: crashing hook run exits 3", code, 3)

# silent-settings-parse: unreadable policy is reported and UNPROVEN
(crash_home / ".claude/settings.json").write_text("{bad-json")
open_probe = dict(probe, id="probe-pass", expect="pass", input={"command": "echo hi"})
code, rows = run_raw(json.dumps([open_probe]), cwd=crash_home, env_home=crash_home)
check("parse: unreadable settings exits 3", code, 3)
check("parse: ledger names the unreadable file",
      any(r.get("kind") == "parse_errors" for r in rows), True)

# live-error-discarded: a failed live run is UNPROVEN, not a clean routine pass
(crash_home / ".claude/settings.json").write_text("{}")
(crash_home / ".local/bin/claude-stable").write_text(
    "#!/bin/sh\ncase \"$1\" in --version) echo 0.0.0;; *) echo '{\"is_error\":true,\"result\":\"CLI failed\",\"permission_denials\":[]}';; esac\n")
code, rows = run_raw(json.dumps([open_probe]), "--live", cwd=crash_home, env_home=crash_home)
check("live: failed live run is UNPROVEN", rows[-1]["outcome"], "UNPROVEN")
check("live: failed live run exits 3", code, 3)

# wrong-project-context: a hook registered for another project is not credited
proj = crash_home / "project-a"
(proj / ".claude").mkdir(parents=True)
(proj / ".claude/settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
    {"matcher": "Bash", "hooks": [{"type": "command", "command": "sh -c 'exit 2'"}]}]}}))
outside = dict(probe, id="NEG-outside", cwd=str(crash_home))
code, rows = run_raw(json.dumps([outside]), cwd=proj, env_home=crash_home)
check("project: hook of another project not credited", rows[-1]["outcome"], "NOT_BLOCKED_BY_HOOK_OR_RULE")
inside = dict(probe, id="NEG-inside", cwd=str(proj))
code, rows = run_raw(json.dumps([inside]), cwd=crash_home, env_home=crash_home)
check("project: hook of the case's own project credited", rows[-1]["outcome"], "AS_EXPECTED")

# incomplete-shell-segmentation: newline splits; substitution is not modelled
check("matcher: newline needs every part", pb.bash_rule_matches("git *", "git status\nrm -rf x"), False)
check("rules: substitution is unknown",
      pb.native_rules({"tool": "Bash", "input": {"command": "git status $(rm -rf x)"}}, home)["decision"],
      "unknown")

if fails:
    print(f"{fails} check(s) failed"); sys.exit(1)
print("all permission-bench checks passed")
