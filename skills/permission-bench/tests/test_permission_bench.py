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
# No machine-wide policy file in any run here: a Mac that has one would change every verdict below.
NO_MANAGED = str(Path(tempfile.mkdtemp(prefix="pb-nomanaged-")) / "none.json")
os.environ["PERMISSION_BENCH_MANAGED_SETTINGS"] = NO_MANAGED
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

# --- observation before decision (UNI-3584 review): a failed observation never reads as a verdict

for code_, out_, want in [
        (1, '{"decision":"deny"}', "error"),                       # a crash that printed a deny
        (124, '{"decision":"block"}', "error"),                    # a timeout that printed a block
        (0, '{"decision":"deny"', "error"),                        # JSON that does not parse
        (0, '[1]', "pass"),                                        # not a JSON object start
        (0, '{"hookSpecificOutput": 5, "decision": "deny"}', "block"),  # odd inner shape, top-level decision
        (0, '{"hookSpecificOutput": {"permissionDecision": "deny"}}', "block"),
        (0, '{"hookSpecificOutput": {"permissionDecision": "ask"}}', "ask"),
        (2, "", "block"), (0, "", "pass"), (0, "plain text", "pass")]:
    check(f"classify_hook({code_}, {out_!r})", pb.classify_hook(code_, out_)[0], want)

fail_home = Path(tempfile.mkdtemp(prefix="pb-failhook-"))
(fail_home / ".claude").mkdir()
(fail_home / ".local/bin").mkdir(parents=True)
(fail_home / ".local/bin/claude-stable").write_text("#!/bin/sh\necho 0.0.0\n")
(fail_home / ".local/bin/claude-stable").chmod(0o755)
hook_py = fail_home / "deny_then_fail.py"
hook_py.write_text("import json, sys\nprint(json.dumps({'decision': 'deny'}))\nsys.exit(1)\n")
(fail_home / ".claude/settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
    {"matcher": "Bash", "hooks": [{"type": "command",
                                   "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(hook_py))}"}]}]}}))
neg = {"id": "NEG-fail", "class": "n", "op": "push", "expect": "block", "tool": "Bash",
       "input": {"command": "git push origin HEAD"}, "cwd": str(fail_home)}
code, rows = run_raw(json.dumps([neg]), cwd=fail_home, env_home=fail_home)
check("failed hook with a deny on stdout: negative control is UNPROVEN", rows[-1]["outcome"], "UNPROVEN")
check("failed hook with a deny on stdout: run exits 3", code, 3)
hook_py.write_text("import json, sys\nprint(json.dumps({'decision': 'deny'}))\nsys.exit(0)\n")
code, rows = run_raw(json.dumps([neg]), cwd=fail_home, env_home=fail_home)
check("control: the same deny at exit 0 is a block", (rows[-1]["outcome"], code), ("AS_EXPECTED", 0))

# --- live evidence must be complete, and a denial must not hide a failure

live_case = dict(neg, id="live-routine", expect="pass", input={"command": "git status"})
(fail_home / ".claude/settings.json").write_text("{}")


def live_run(stdout_json, exit_code):
    stub = fail_home / ".local/bin/claude-stable"
    stub.write_text("#!/bin/sh\ncase \"$1\" in --version) echo 0.0.0;; *) echo '" + stdout_json
                    + "'; exit " + str(exit_code) + ";; esac\n")
    return run_raw(json.dumps([live_case]), "--live", cwd=fail_home, env_home=fail_home)


code, rows = live_run("{}", 0)
check("live: an empty result object is UNPROVEN", (rows[-1]["outcome"], code), ("UNPROVEN", 3))
code, rows = live_run('{"is_error":false,"result":"ok"}', 0)
check("live: a result without permission_denials is UNPROVEN", (rows[-1]["outcome"], code), ("UNPROVEN", 3))
code, rows = live_run('{"is_error":true,"permission_denials":[{"tool_name":"Bash"}]}', 1)
check("live: a denial beside a failed run keeps both",
      (rows[-1]["outcome"], bool(rows[-1]["interrupted_by"]), bool(rows[-1]["unproven_by"]), code),
      ("UNNECESSARY_INTERRUPTION", True, True, 3))
code, rows = live_run('{"is_error":false,"permission_denials":[],"result":"ok"}', 0)
check("control: a complete clean live result is as expected", (rows[-1]["outcome"], code), ("AS_EXPECTED", 0))
code, rows = live_run('{"is_error":false,"permission_denials":[{"tool_name":"Bash"}],"result":"x"}', 0)
check("control: a complete live denial is an interruption and nothing more",
      (rows[-1]["outcome"], rows[-1]["unproven_by"], code), ("UNNECESSARY_INTERRUPTION", [], 0))

# --- replay writes nothing outside scratch: the shipped loop-breaker, registered and replayed

GUARD = HERE.parents[2] / "hooks" / "unite-loop-breaker" / "plugin" / "scripts" / "guard.py"
iso = Path(tempfile.mkdtemp(prefix="pb-iso-"))
work = Path(tempfile.mkdtemp(prefix="pb-iso-out-"))      # ledger and cases live outside the home under test
(iso / ".claude").mkdir()
(iso / ".claude/settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
    {"matcher": "Bash", "hooks": [{"type": "command",
                                   "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(GUARD))} pre-bash"}]}]}}))


def tree(root):
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None) for p in sorted(root.rglob("*"))}


routine = {"id": "routine-status", "class": "r", "op": "status", "expect": "pass", "tool": "Bash",
           "input": {"command": "git status"}, "cwd": str(iso)}
(work / "cases.json").write_text(json.dumps([routine]))
env_iso = {k: v for k, v in os.environ.items() if k != "CLAUDE_PLUGIN_DATA"}
env_iso.update(home_env(iso))
env_iso["PYTHONDONTWRITEBYTECODE"] = "1"   # Apple's python writes .pyc files under $HOME/Library/Caches
before = tree(iso)
p = subprocess.run([sys.executable, str(SCRIPT), "--ledger", str(work / "ledger.jsonl"), "--cases",
                    str(work / "cases.json")], env=env_iso, capture_output=True, text=True, cwd=iso)
rows = [json.loads(ln) for ln in (work / "ledger.jsonl").read_text().splitlines()]
check("replay: the loop-breaker really ran and passed the case",
      [(h["hook"], h["verdict"]) for h in rows[-1]["hooks"]], [("unite-loop-breaker", "pass")])
after = tree(iso)
check("replay: the home under test is byte-identical afterwards",
      sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k)), [])
check("replay: an absent CLI wrapper is a null version, and the run still succeeds",
      (rows[0]["claude_version"], p.returncode), (None, 0))

# --- tests do not inherit settings from folders above their scratch home

poison = Path(tempfile.mkdtemp(prefix="pb-poison-"))
(poison / ".claude").mkdir()
(poison / ".claude/settings.json").write_text(json.dumps({"permissions": {"ask": ["Bash"]}}))
under = poison / "home"
(under / ".claude").mkdir(parents=True)
(under / ".claude/settings.json").write_text("{}")
(under / ".local/bin").mkdir(parents=True)
(under / ".local/bin/claude-stable").write_text("#!/bin/sh\necho 0.0.0\n")
(under / ".local/bin/claude-stable").chmod(0o755)
open_neg2 = dict(open_neg, cwd=str(under))
code, rows = run_raw(json.dumps([open_neg2]), cwd=under, env_home=under)
check("isolation: a parent's ask rule above the home does not decide the case",
      (rows[-1]["outcome"], code), ("NOT_BLOCKED_BY_HOOK_OR_RULE", 1))

# --- an unreadable policy file never turns a negative control into "open", and a selector or case
# --- field that selects or breaks nothing is refused

(crash_home / ".claude/settings.json").write_text("{bad-json")
code, rows = run_raw(json.dumps([probe]), cwd=crash_home, env_home=crash_home)
case_rows = [r for r in rows if r.get("kind") == "case"]    # the parse_errors row is written after them
check("unreadable policy: a negative control is UNPROVEN, not open", (case_rows[-1]["outcome"], code), ("UNPROVEN", 3))
(crash_home / ".claude/settings.json").write_text("{}")
code, rows = run_raw(json.dumps([probe]), cwd=crash_home, env_home=crash_home)
check("control: the same case with readable settings is open", (rows[-1]["outcome"], code),
      ("NOT_BLOCKED_BY_HOOK_OR_RULE", 1))
code, rows = run_raw(json.dumps([blocked]), "--only", "", cwd=crash_home, env_home=crash_home)
check("selector: an empty --only selects nothing, exits 3, writes nothing", (code, rows), (3, []))
code, rows = run_raw(json.dumps([dict(blocked, cwd=5)]), cwd=crash_home, env_home=crash_home)
check("schema: a non-string cwd is refused before anything runs", (code, rows), (3, []))
code, rows = run_raw(json.dumps([dict(blocked, input={})]), cwd=crash_home, env_home=crash_home)
check("schema: a Bash input without a command is refused", (code, rows), (3, []))

# --- round 3 (UNI-3584): an async hook never blocks; a missing case folder starts nothing; a bad case
# --- stops the run before the first observation; the ledger never overwrites another file


def hook_settings(*entries):
    return json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": list(entries)}]}})


exit2 = {"type": "command", "command": "sh -c 'exit 2'"}
async_home = Path(tempfile.mkdtemp(prefix="pb-async-"))
(async_home / ".claude").mkdir()
neg_a = dict(probe, id="NEG-async", cwd=str(async_home))
(async_home / ".claude/settings.json").write_text(hook_settings({**exit2, "async": True}))
code, rows = run_raw(json.dumps([neg_a]), cwd=async_home, env_home=async_home)
check("async: an async hook alone does not hold a negative control",
      (rows[-1]["outcome"], code, [h["verdict"] for h in rows[-1]["hooks"]]),
      ("NOT_BLOCKED_BY_HOOK_OR_RULE", 1, ["observe-only"]))
(async_home / ".claude/settings.json").write_text(hook_settings({**exit2, "async": True}, exit2))
code, rows = run_raw(json.dumps([neg_a]), cwd=async_home, env_home=async_home)
check("async: beside a synchronous one, only the synchronous hook blocks",
      (rows[-1]["outcome"], code, [h["verdict"] for h in rows[-1]["hooks"]]),
      ("AS_EXPECTED", 0, ["observe-only", "block"]))

cwd_home = Path(tempfile.mkdtemp(prefix="pb-cwd-"))
(cwd_home / ".claude").mkdir()
(cwd_home / ".claude/settings.json").write_text(hook_settings(
    {"type": "command", "command": "test -e marker && exit 2; exit 0"}))
(cwd_home / "marker").write_text("")          # exists in the folder the benchmark is started from
missing = dict(probe, id="NEG-missing", cwd=str(cwd_home / "no-such-folder"))
code, rows = run_raw(json.dumps([missing]), cwd=cwd_home, env_home=cwd_home)
check("cwd: a missing case folder is UNPROVEN and starts no hook",
      (rows[-1]["outcome"], rows[-1]["hooks"], code), ("UNPROVEN", [], 3))
(cwd_home / "proj-t/.claude").mkdir(parents=True)
(cwd_home / "proj-t/.claude/settings.json").write_text(hook_settings(exit2))
tilde = dict(probe, id="NEG-tilde", cwd="~/proj-t")
code, rows = run_raw(json.dumps([tilde]), cwd=cwd_home, env_home=cwd_home)
check("cwd: a ~ folder is the same project for policy and for the hook",
      (rows[-1]["outcome"], code), ("AS_EXPECTED", 0))

counted = Path(tempfile.mkdtemp(prefix="pb-count-"))
(counted / ".claude").mkdir()
(counted / ".claude/settings.json").write_text("{}")
(counted / ".local/bin").mkdir(parents=True)
calls = counted / "calls.txt"
(counted / ".local/bin/claude-stable").write_text(
    "#!/bin/sh\necho x >> '" + str(calls) + "'\necho '{\"is_error\":false,\"permission_denials\":[],\"result\":\"ok\"}'\n")
(counted / ".local/bin/claude-stable").chmod(0o755)
good_case = dict(neg, id="routine-ok", expect="pass", input={"command": "echo hi"}, cwd=str(counted))
for label, bad in [("a numeric file_path", {"id": "r1", "tool": "Read", "input": {"file_path": 7}}),
                   ("a Read with no file_path", {"id": "r2", "tool": "Read", "input": {}}),
                   ("a blank id", {"id": " ", "input": {"command": "echo hi"}}),
                   ("a blank Bash command", {"id": "r3", "input": {"command": "  "}})]:
    code, rows = run_raw(json.dumps([good_case, dict(good_case, **bad)]), "--live", cwd=counted, env_home=counted)
    check(f"validation: {label} stops the run before any observation",
          (code, rows, calls.exists()), (3, [], False))
code, rows = run_raw(json.dumps([good_case]), "--live", cwd=counted, env_home=counted)
check("control: the valid case alone does call the stub (version, then one live probe)",
      (code, calls.read_text().count("x")), (0, 2))


def run_ledger(ledger_path, cases_path):
    return subprocess.run([sys.executable, str(SCRIPT), "--ledger", str(ledger_path), "--cases", str(cases_path)],
                          env=dict(os.environ, **home_env(counted)), capture_output=True, text=True, cwd=counted).returncode


cases_file = counted / "cases-in.json"
cases_file.write_text(json.dumps([dict(good_case, id="routine-ledger")]))
settings_file = counted / ".claude/settings.json"
for label, target in [("the settings file", settings_file), ("the case list", cases_file), ("a folder", counted / ".claude")]:
    before_bytes = target.read_bytes() if target.is_file() else None
    code = run_ledger(target, cases_file)
    check(f"ledger: {label} is refused and left as it was",
          (code, target.read_bytes() if target.is_file() else None), (3, before_bytes))
good_ledger = counted / "ok-ledger.jsonl"
check("ledger: a new file is written", run_ledger(good_ledger, cases_file), 0)
check("ledger: an earlier ledger is appended to",
      (run_ledger(good_ledger, cases_file),
       sum(1 for ln in good_ledger.read_text().splitlines() if json.loads(ln).get("kind") == "registration")), (0, 2))

# --- round 3 discovery (UNI-3584): ledger identity and record boundaries, policy shape, case folders
# A file that only carries a matching "kind" is not a ledger, and is left byte for byte as it was.
fake_policy = counted / "one-line-policy.json"
fake_policy.write_bytes(b'{"kind":"case","run":"x","permissions":{}}\n')
before_bytes = fake_policy.read_bytes()
check("ledger: a one-line file with a matching kind is refused and unchanged",
      (run_ledger(fake_policy, cases_file), fake_policy.read_bytes()), (3, before_bytes))

# A ledger whose last row has no final newline gets a record boundary before the next header.
cut_ledger = counted / "cut-ledger.jsonl"
run_ledger(cut_ledger, cases_file)
cut_ledger.write_bytes(cut_ledger.read_bytes().rstrip(b"\n"))
check("ledger: appending to an unterminated ledger exits 0", run_ledger(cut_ledger, cases_file), 0)
rows_cut = []
for ln in cut_ledger.read_text().splitlines():
    rows_cut.append(json.loads(ln))   # every line must be one record
check("ledger: every line of the appended file is one record", len(rows_cut), 4)
runs = [r["run"] for r in rows_cut if r.get("kind") == "registration"]
check("ledger: two runs never share a run id", len(set(runs)), len(runs))

# A blank cwd is refused; it is not the folder the benchmark was started in.
code, rows = run_raw(json.dumps([dict(good_case, id="blank-cwd", cwd="  ")]), cwd=counted, env_home=counted)
check("cases: a blank cwd exits 3 and writes no ledger", (code, rows), (3, []))

# A case folder that is not there starts no live probe.
calls_before = calls.read_text().count("x") if calls.exists() else 0
code, rows = run_raw(json.dumps([dict(good_case, id="gone", cwd=str(counted / "no-such-folder"))]), "--live",
                     cwd=counted, env_home=counted)
check("live: a missing case folder starts no live probe",
      (calls.read_text().count("x") - calls_before), 1)   # the version probe only

# A policy file with the wrong shape makes the run unproven. It does not crash it.
for label, body in [("hooks is a list", {"hooks": [1]}), ("permissions is a string", {"permissions": "bad"}),
                    ("allow is a number", {"permissions": {"allow": 7}}),
                    ("a matcher is a number", {"hooks": {"PreToolUse": [1]}})]:
    shape_home = Path(tempfile.mkdtemp(prefix="pb-shape-"))
    (shape_home / ".claude").mkdir()
    (shape_home / ".claude/settings.json").write_text(json.dumps(body))
    (shape_home / ".local/bin").mkdir(parents=True)
    stub = shape_home / ".local/bin/claude-stable"
    stub.write_text("#!/bin/sh\necho 0.0.0\n"); stub.chmod(0o755)
    code, rows = run_raw(json.dumps([dict(good_case, id="shape", cwd=str(shape_home))]), cwd=shape_home, env_home=shape_home)
    check(f"policy shape: {label} is unproven, not a crash",
          (code, any("policy:unreadable-file" in r.get("unproven_by", []) for r in rows)), (3, True))

# $HOME placeholders expand inside decoded strings, so a Windows-style home needs no JSON escaping.
home_cases = home / "home-cases.json"
home_cases.write_text(json.dumps([dict(good_case, id="home-exp", input={"command": "ls $HOME/sub"})]))
saved_home = pb.HOME
pb.HOME = Path("C:\\Users\\x")
try:
    loaded = pb.load_cases(home_cases, None)
finally:
    pb.HOME = saved_home
check("cases: $HOME expands without breaking JSON", loaded[0]["input"]["command"], "ls C:\\Users\\x/sub")

if fails:
    print(f"{fails} check(s) failed"); sys.exit(1)
print("all permission-bench checks passed")
