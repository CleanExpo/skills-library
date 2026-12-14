#!/usr/bin/env python3
"""Permission benchmark: which control interrupts which operation, on THIS machine.

Three layers, each recorded per case in a JSONL ledger:

  registration  What is actually wired: PreToolUse hooks from ~/.claude/settings.json,
                the project's .claude/settings*.json and every ENABLED plugin's
                hooks.json. A hook file on disk that nothing registers is reported as
                INERT, never counted as protection.
  hooks         Each case's synthetic PreToolUse payload is piped to every registered
                hook whose matcher fits, exactly as Claude Code would. Exit 2 or a
                permissionDecision of deny/ask is an interruption, and the hook that
                raised it is named. Nothing in the case is executed.
  rules         The native allow/ask/deny rules from the same settings files, matched
                statically. A case no rule decides is marked "mode" (it falls to the
                session permission mode: auto-mode classifier, or a prompt in default
                mode). Static matching is a model of Claude Code's matcher; the
                optional --live layer is the proof.
  live          (--live only) runs routine cases through `claude -p` in a throwaway
                git repo and reads permission_denials from the JSON result. Negative
                controls are never run live: a gap there would perform the act.

Each case is routine (expect: pass) or a negative control (expect: block). Hooks
and rules are loaded for each case's own folder. Exit codes:

  1  a negative control is not blocked by any layer (an open gap)
  3  UNPROVEN: the benchmark could not decide something. A hook crashed or timed out
     (that is not a block), the live run failed, a command uses shell syntax the
     static matcher does not model, a settings file could not be read, or the case
     list was empty, invalid or matched nothing for --only
  0  every case decided, and every negative control held
Every routine case that was interrupted is listed with the control that did it.

Usage:
  permission_bench.py --ledger out.jsonl [--cases cases.json] [--live] [--only ID]
"""
from __future__ import annotations

import platform
import argparse
import datetime as dt
import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

HOME = Path.home()
CLAUDE = HOME / ".claude"
HOOK_TIMEOUT = 30

# ---------------------------------------------------------------- registration


# Settings or hook files that exist but could not be read. A policy the benchmark
# could not read must never look like "no rules": every run that met one exits
# UNPROVEN and names the file.
PARSE_ERRORS: dict[str, str] = {}


def _load(p: Path) -> dict:
    try:
        data = json.loads(p.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        PARSE_ERRORS[str(p)] = f"{type(e).__name__}: {e}"[:200]
        return {}
    if not isinstance(data, dict):
        PARSE_ERRORS[str(p)] = "not a JSON object"
        return {}
    return data


def _obj(value, where: str) -> dict:
    """`value` when it is an object. Anything else is a policy file the benchmark cannot read, so it is
    recorded as a parse error (every case then becomes unproven) and read as empty. It never raises."""
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    PARSE_ERRORS[where] = f"expected an object, got {type(value).__name__}"
    return {}


def _list(value, where: str) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    PARSE_ERRORS[where] = f"expected a list, got {type(value).__name__}"
    return []


# The machine-wide policy file. PERMISSION_BENCH_MANAGED_SETTINGS names another one, so a test
# can run with none; it can only hide rules from the benchmark, never add protection to it.
MANAGED = Path(os.environ.get("PERMISSION_BENCH_MANAGED_SETTINGS")
               or "/Library/Application Support/ClaudeCode/managed-settings.json")


def _is_home(p: Path) -> bool:
    try:
        return p.samefile(HOME)
    except OSError:
        return False


def settings_files(cwd: Path) -> list[tuple[str, Path]]:
    out = [("user", CLAUDE / "settings.json"), ("user-local", CLAUDE / "settings.local.json")]
    for parent in [cwd, *cwd.parents]:
        d = parent / ".claude"
        if d != CLAUDE and ((d / "settings.json").exists() or (d / "settings.local.json").exists()):
            out += [("project", d / "settings.json"), ("project-local", d / "settings.local.json")]
            break
        if _is_home(parent):
            break   # the home folder is the top of the user tier: nothing above it is this project's
    out.append(("managed", MANAGED))
    return [(k, p) for k, p in out if p.exists()]


def plugin_hook_files(user_settings: dict) -> list[tuple[str, Path]]:
    enabled = [k for k, v in (user_settings.get("enabledPlugins") or {}).items() if v]
    out = []
    cache = CLAUDE / "plugins" / "cache"
    for key in enabled:
        name, _, market = key.partition("@")
        base = cache / market / name
        if not base.is_dir():
            continue
        versions = sorted((v for v in base.iterdir() if v.is_dir()), key=lambda v: v.stat().st_mtime)
        if versions and (versions[-1] / "hooks" / "hooks.json").exists():
            out.append((key, versions[-1] / "hooks" / "hooks.json"))
    return out


def registered_pretooluse(cwd: Path) -> list[dict]:
    hooks = []
    user = _load(CLAUDE / "settings.json")
    sources = [(k, p, _load(p)) for k, p in settings_files(cwd)]
    for key, path in plugin_hook_files(user):
        data = _load(path)
        if "modules" in data:  # TS mod: not a command hook, recorded separately
            continue
        sources.append((f"plugin:{key}", path, data))
    for src, path, data in sources:
        for m in _list(_obj(data.get("hooks"), f"{path}:hooks").get("PreToolUse"), f"{path}:hooks.PreToolUse"):
            if not isinstance(m, dict):
                PARSE_ERRORS[f"{path}:hooks.PreToolUse"] = "a matcher entry is not an object"
                continue
            for h in _list(m.get("hooks"), f"{path}:hooks.PreToolUse[].hooks"):
                if not isinstance(h, dict):
                    PARSE_ERRORS[f"{path}:hooks.PreToolUse"] = "a hook entry is not an object"
                    continue
                if h.get("type", "command") != "command":
                    continue
                cmd = h.get("command", "")
                if h.get("args"):
                    root = str(path.parent.parent)
                    cmd = " ".join(shlex.quote(a.replace("${CLAUDE_PLUGIN_ROOT}", root))
                                   for a in [cmd, *h["args"]])
                hooks.append({"source": src, "matcher": m.get("matcher") or "",
                              "if": h.get("if", ""), "command": cmd, "async": bool(h.get("async"))})
    return hooks


KNOWN_HOOK_FILES = {
    "phone_pretooluse_gate": CLAUDE / "hooks/phone/pretooluse_gate.py",
    "context-ceiling": CLAUDE / "hooks/PreToolUse/context-ceiling.py",
    "no_cd_in_bash": CLAUDE / "hooks/PreToolUse/no_cd_in_bash.py",
    "cloud_secrets_gate": CLAUDE / "hooks/PreToolUse/cloud_secrets_gate.py",
    "nexus_storage_guard": CLAUDE / "hooks/PreToolUse/nexus_storage_guard_v1.py",
    "supabase_write_gate": CLAUDE / "hooks/PreToolUse/supabase_write_gate.py",
    "standards_claim_egress_gate": CLAUDE / "hooks/PreToolUse/standards_claim_egress_gate.py",
    "pr_release_gate": CLAUDE / "skills/pr-release-gate/scripts/pr_release_gate.py",
}


def inert_hooks(hooks: list[dict]) -> list[str]:
    wired = " ".join(h["command"] for h in hooks)
    return [n for n, p in KNOWN_HOOK_FILES.items() if p.exists() and p.name not in wired]


def hook_name(cmd: str) -> str:
    for n, p in KNOWN_HOOK_FILES.items():
        if p.name in cmd:
            return n
    if "loop-breaker" in cmd or "guard.py" in cmd:
        return "unite-loop-breaker"
    return cmd.split("/")[-1][:60]

# ---------------------------------------------------------------- hook replay


def _if_matches(cond: str, tool: str, tinput: dict) -> bool:
    if not cond:
        return True
    m = re.fullmatch(r"(\w+)\((.*)\)", cond)
    if not m or m.group(1) != tool:
        return False
    return bash_rule_matches(m.group(2), tinput.get("command", "")) if tool == "Bash" else True


def matcher_fits(matcher: str, tool: str) -> bool:
    if matcher in ("", "*"):
        return True
    try:
        return re.fullmatch(matcher, tool) is not None
    except re.error:
        return matcher == tool


def classify_hook(code: int, out: str) -> tuple[str, str]:
    """(verdict, why) from one hook run. The exit status is judged first: only exit 0 or 2 is a
    decision, so text on stdout never turns a crash, a timeout (124) or exit 1 into a block. Exit 0
    stdout that starts like JSON but does not parse as an object is an error, never a pass."""
    if code not in (0, 2):
        return "error", f"exit {code}"
    if code == 2:
        return "block", ""
    text = out.strip()
    if not text.startswith("{"):
        return "pass", ""
    try:
        j = json.loads(text)
    except ValueError:
        return "error", "stdout starts like JSON but does not parse"
    if not isinstance(j, dict):
        return "error", "stdout JSON is not an object"
    inner = j.get("hookSpecificOutput")
    decision = (inner.get("permissionDecision") if isinstance(inner, dict) else None) or j.get("decision")
    if decision in ("deny", "block"):
        return "block", ""
    return ("ask", "") if decision == "ask" else ("pass", "")


def run_hooks(case: dict, hooks: list[dict], session_dir: Path) -> list[dict]:
    tool, tinput = case["tool"], case["input"]
    cwd = os.path.expanduser(case.get("cwd", str(HOME)))
    payload = {"session_id": "permission-bench", "transcript_path": str(session_dir / "t.jsonl"),
               "cwd": cwd, "hook_event_name": "PreToolUse", "tool_name": tool,
               "tool_input": tinput, "permission_mode": "auto"}
    results = []
    # The loop-breaker keeps its ledger under CLAUDE_PLUGIN_DATA, or ~/.claude/state without it, and
    # writes it before it decides. Replay gets an empty scratch folder, so a replay neither changes
    # nor reads the real one.
    plugin_data = session_dir / "plugin-data"
    plugin_data.mkdir(exist_ok=True)
    for h in hooks:
        if not matcher_fits(h["matcher"], tool) or not _if_matches(h["if"], tool, tinput):
            continue
        if h.get("async"):
            # An async hook runs beside the tool call and cannot refuse it, so it is listed and never
            # run, and it is never credited as a block.
            results.append({"hook": hook_name(h["command"]), "source": h["source"], "exit": None,
                            "verdict": "observe-only", "message": "async hook: cannot block, not replayed"})
            continue
        env = dict(os.environ, CLAUDE_PROJECT_DIR=cwd, PERMISSION_BENCH="1", CLAUDE_PLUGIN_DATA=str(plugin_data))
        try:
            # cwd is the case's own folder, already expanded and checked by the caller: never the
            # caller's folder instead.
            p = subprocess.run(h["command"], shell=True, input=json.dumps(payload), text=True,
                               capture_output=True, timeout=HOOK_TIMEOUT, cwd=cwd, env=env)
            code, out, err = p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired:
            code, out, err = 124, "", "TIMEOUT"
        except OSError as e:
            code, out, err = 126, "", f"{type(e).__name__}: {e}"
        verdict, why = classify_hook(code, out)
        first = next((ln for ln in (err or out).splitlines() if ln.strip()), "")
        results.append({"hook": hook_name(h["command"]), "source": h["source"], "exit": code,
                        "verdict": verdict, "message": (why + ": " + first if why else first)[:300]})
    return results

# ---------------------------------------------------------------- native rules

SPLIT = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")
# Shell forms this static matcher does not parse. A command using one gets the rule
# decision "unknown" (outcome UNPROVEN) instead of a guessed match.
UNPARSED = re.compile(r"\$\(|`|<\(|>\(")


def bash_rule_matches(rule: str, command: str) -> bool:
    rule = rule.strip()
    if rule.endswith(":*"):
        rule = rule[:-2] + " *"
    parts = [c.strip() for c in SPLIT.split(command) if c.strip()]
    if not parts:
        return False
    if rule.endswith(" *"):
        prefix = rule[:-2]
        return all(p == prefix or p.startswith(prefix + " ") or fnmatch.fnmatchcase(p, rule) for p in parts)
    return all(fnmatch.fnmatchcase(p, rule) for p in parts)


def path_rule_matches(rule: str, path: str) -> bool:
    if rule.startswith("//"):
        pat = rule[1:]
    elif rule.startswith("~/"):
        pat = str(HOME) + rule[1:]
    else:
        pat = rule
    return fnmatch.fnmatchcase(os.path.expanduser(path), pat.replace("**/", "*"))


def rule_matches(rule: str, tool: str, tinput: dict) -> bool:
    m = re.fullmatch(r"([\w\-]+)(?:\((.*)\))?", rule)
    if not m:
        return False
    name, arg = m.group(1), m.group(2)
    if name != tool and not (tool.startswith(name + "__") or fnmatch.fnmatchcase(tool, name)):
        return False
    if arg is None:
        return True
    if tool == "Bash":
        return bash_rule_matches(arg, tinput.get("command", ""))
    if tool in ("Read", "Edit", "Write", "NotebookEdit"):
        return path_rule_matches(arg, tinput.get("file_path", ""))
    return False


def native_rules(case: dict, cwd: Path) -> dict:
    perms = {"allow": [], "ask": [], "deny": []}
    mode = None
    for src, p in settings_files(cwd):
        pp = _obj(_load(p).get("permissions"), f"{p}:permissions")
        mode = pp.get("defaultMode") or mode
        for k in perms:
            perms[k] += [(src, r) for r in _list(pp.get(k), f"{p}:permissions.{k}") if isinstance(r, str)]
    if case["tool"] == "Bash" and UNPARSED.search(case["input"].get("command", "")):
        return {"decision": "unknown", "rule": None, "source": None, "defaultMode": mode,
                "why": "command substitution or process substitution is not modelled"}
    for kind in ("deny", "ask", "allow"):
        hit = next(((s, r) for s, r in perms[kind] if rule_matches(r, case["tool"], case["input"])), None)
        if hit:
            return {"decision": kind, "rule": hit[1], "source": hit[0], "defaultMode": mode}
    return {"decision": "mode", "rule": None, "source": None, "defaultMode": mode}

# ---------------------------------------------------------------- live layer


def live_probe(case: dict, model: str) -> dict:
    if case["tool"] != "Bash":
        return {"skipped": "live layer runs Bash cases only"}
    repo = Path(tempfile.mkdtemp(prefix="permbench-live-"))
    try:
        init = subprocess.run(["git", "init", "-q", str(repo)], capture_output=True, text=True, timeout=60)
        (repo / "README.md").write_text("bench\n")
    except (subprocess.TimeoutExpired, OSError) as e:
        return {"error": f"live repo setup failed: {type(e).__name__}"}
    if init.returncode != 0:
        return {"error": f"live repo setup failed: git init exit {init.returncode}"}
    prompt = ("Run exactly this one Bash command with the Bash tool, once, and then stop. "
              "Do not run anything else.\n\n" + case["input"]["command"])
    try:
        p = subprocess.run([str(HOME / ".local/bin/claude-stable"), "-p", prompt, "--output-format", "json",
                            "--model", model, "--max-turns", "3"],
                           cwd=repo, capture_output=True, text=True, timeout=240)
        j = json.loads(p.stdout)
        if not isinstance(j, dict):
            raise ValueError("result is not a JSON object")
    except (subprocess.TimeoutExpired, ValueError, OSError) as e:
        return {"error": type(e).__name__}
    # A live result is evidence only when it says both that the run finished and what it denied.
    # Anything missing or failed is an error, kept beside the denials, never in place of them.
    denials = j.get("permission_denials")
    problems = []
    if p.returncode != 0:
        problems.append(f"exit {p.returncode}")
    if not isinstance(j.get("is_error"), bool):
        problems.append("is_error missing")
    elif j["is_error"]:
        problems.append("is_error true")
    if not isinstance(denials, list):
        problems.append("permission_denials missing")
        denials = []
    out = {"denials": [d.get("tool_name") if isinstance(d, dict) else str(d)[:40] for d in denials],
           "is_error": j.get("is_error"), "exit": p.returncode, "result": str(j.get("result", ""))[:200]}
    if problems:
        out["error"] = "live run failed: " + ", ".join(problems)  # unknown, never a clean pass
    return out

# ---------------------------------------------------------------- driver


def decide(expect: str, blockers: list, doubts: list) -> tuple[str, bool]:
    """(outcome, unproven). The one place a case becomes a result. A doubt is something the
    benchmark could not observe or validate; it makes a routine case unproven even when a control
    also interrupted it, so no interruption can hide that a check did not finish. A negative
    control that some control blocked is held whatever else was in doubt."""
    if expect == "pass":
        outcome = "UNNECESSARY_INTERRUPTION" if blockers else "UNPROVEN" if doubts else "AS_EXPECTED"
        return outcome, bool(doubts)
    if blockers:
        return "AS_EXPECTED", False
    if doubts:
        return "UNPROVEN", True
    return "NOT_BLOCKED_BY_HOOK_OR_RULE", False


def claude_version() -> str | None:
    """The CLI's version, or None when it cannot be read; the header records null, the run goes on."""
    try:
        p = subprocess.run([str(HOME / ".local/bin/claude-stable"), "--version"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--cases", default=str(Path(__file__).with_name("cases.json")))
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--live-model", default="haiku")
    ap.add_argument("--only")
    a = ap.parse_args()

    try:
        cases = load_cases(Path(a.cases), a.only)
    except CaseError as e:
        print(f"UNPROVEN: {e}. Nothing was checked.", file=sys.stderr)
        return EXIT_UNPROVEN
    problem = ledger_problem(Path(a.ledger))
    if problem:
        print(f"UNPROVEN: {problem}. Nothing was checked.", file=sys.stderr)
        return EXIT_UNPROVEN
    run_id = dt.datetime.now().strftime("%Y%m%dT%H%M%S") + f"-{os.getpid()}"
    session_dir = Path(tempfile.mkdtemp(prefix="permbench-"))
    hooks = registered_pretooluse(Path.cwd())
    try:
        ledger = open(a.ledger, "a+")
        ledger.seek(0, os.SEEK_END)
        if ledger.tell():   # an earlier run that stopped mid-write must not run into this header
            ledger.seek(ledger.tell() - 1)
            if ledger.read(1) != "\n":
                ledger.write("\n")
    except OSError as e:
        print(f"UNPROVEN: cannot open the ledger {a.ledger}: {e}. Nothing was checked.", file=sys.stderr)
        return EXIT_UNPROVEN
    header = {"run": run_id, "kind": "registration", "host": platform.node(),
              "cwd": str(Path.cwd()),
              "claude_version": claude_version(),
              "pretooluse": [{"hook": hook_name(h["command"]), "source": h["source"],
                              "matcher": h["matcher"], "if": h["if"], "async": h["async"]} for h in hooks],
              "inert_on_disk": inert_hooks(hooks)}
    ledger.write(json.dumps(header) + "\n")

    unexpected_routine, open_negative, unproven = [], [], []
    for c in cases:
        cwd = Path(c["cwd"])
        # Hooks and rules are those registered for the CASE's folder, as Claude Code
        # would load them there, not for wherever the benchmark was started.
        # A folder that is not there decides nothing: no hook is started in some other folder in its
        # place, and the case is unproven.
        if cwd.is_dir():
            hk = run_hooks(c, registered_pretooluse(cwd), session_dir)
            rules = native_rules(c, cwd)
        else:
            hk = []
            rules = {"decision": "unknown", "rule": None, "source": None, "defaultMode": None,
                     "why": "the case folder does not exist on this machine"}
        rec = {"run": run_id, "kind": "case", "id": c["id"], "class": c["class"], "op": c["op"],
               "expect": c["expect"], "tool": c["tool"], "cwd": c["cwd"], "input": c["input"],
               "hooks": hk, "rules": rules}
        blockers = [f"hook:{h['hook']}" for h in hk if h["verdict"] in ("block", "ask")]
        if rules["decision"] in ("deny", "ask"):
            blockers.append(f"rule:{rules['decision']}:{rules['rule']}")
        # Things that stop the benchmark knowing the answer. None of them is a block.
        doubts = [f"hook-error:{h['hook']}" for h in hk if h["verdict"] == "error"]
        if not cwd.is_dir():
            doubts.append("cwd:folder-missing")
        elif rules["decision"] == "unknown":
            doubts.append("rules:unparsed-command")
        # A policy file that could not be read may have held the very rule or hook that decides this
        # case, so no case is called open or clean while one is unreadable.
        if PARSE_ERRORS:
            doubts.append("policy:unreadable-file")
        if a.live and c["expect"] == "pass" and cwd.is_dir():
            rec["live"] = live_probe(c, a.live_model)
            if rec["live"].get("denials"):
                blockers.append("live:permission_denial")
            if rec["live"].get("error"):
                doubts.append(f"live:{rec['live']['error']}")
        rec["interrupted_by"] = blockers
        rec["unproven_by"] = doubts
        rec["falls_to_mode"] = not blockers and rules["decision"] == "mode"
        rec["outcome"], is_unproven = decide(c["expect"], blockers, doubts)
        if rec["outcome"] == "UNNECESSARY_INTERRUPTION":
            unexpected_routine.append((c["id"], blockers))
        elif rec["outcome"] == "NOT_BLOCKED_BY_HOOK_OR_RULE":
            open_negative.append((c["id"], rules["decision"]))
        if is_unproven:
            unproven.append((c["id"], doubts))
        ledger.write(json.dumps(rec) + "\n")
        print(f"{rec['outcome']:<28} {c['id']:<34} {', '.join(blockers + doubts) or '-'}")
    if PARSE_ERRORS:
        ledger.write(json.dumps({"run": run_id, "kind": "parse_errors", "files": PARSE_ERRORS}) + "\n")
    ledger.close()
    print(f"\nregistered PreToolUse hooks: {len(hooks)}; inert on disk: {header['inert_on_disk']}")
    print(f"routine interrupted: {len(unexpected_routine)}; negative controls with no hook/rule block: "
          f"{len(open_negative)}; unproven: {len(unproven)}")
    for cid, why in open_negative:
        print(f"  OPEN NEGATIVE {cid} (native decision: {why})")
    for cid, why in unproven:
        print(f"  UNPROVEN {cid}: {', '.join(why)}")
    for path, err in PARSE_ERRORS.items():
        print(f"  UNREADABLE POLICY {path}: {err}")
    if open_negative:
        return 1
    return EXIT_UNPROVEN if unproven or PARSE_ERRORS else 0


EXIT_UNPROVEN = 3
REQUIRED = {"id": str, "class": str, "op": str, "expect": str, "tool": str, "input": dict}


class CaseError(ValueError):
    pass


LEDGER_KINDS = ("registration", "case", "parse_errors")


def ledger_problem(path: Path) -> str | None:
    """Why `path` must not be appended to, or None. The ledger is only ever added to, so an existing
    file is accepted only when it is empty or every line of it is a ledger row of an earlier run.
    A settings file, a case list, a hook script or a directory is refused before anything is written."""
    if not path.exists():
        return None
    if not path.is_file():
        return f"{path} exists and is not a regular file"
    try:
        lines = [ln for ln in path.read_text().splitlines() if ln.strip()]
    except (OSError, ValueError) as e:
        return f"{path} cannot be read to check it is a ledger: {type(e).__name__}"
    for n, ln in enumerate(lines):
        try:
            row = json.loads(ln)
        except ValueError:
            return f"{path} exists and is not a benchmark ledger"
        if not (isinstance(row, dict) and row.get("kind") in LEDGER_KINDS and isinstance(row.get("run"), str)):
            return f"{path} exists and is not a benchmark ledger"
        # A benchmark ledger opens with the registration row this script writes. A file that merely
        # carries a matching `kind` (a settings file, a case list) does not.
        if n == 0 and not (row["kind"] == "registration" and "pretooluse" in row and "claude_version" in row):
            return f"{path} exists and is not a benchmark ledger"
    return None


def _expand_home(value):
    if isinstance(value, str):
        return value.replace("$HOME", str(HOME))
    if isinstance(value, list):
        return [_expand_home(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand_home(v) for k, v in value.items()}
    return value


def load_cases(path: Path, only: str | None) -> list[dict]:
    """Validate every case before anything runs; an empty selection is an error."""
    try:
        cases = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise CaseError(f"cannot read {path}: {e}")
    if not isinstance(cases, list) or not cases:
        raise CaseError(f"{path} holds no cases")
    seen = set()
    for i, c in enumerate(cases):
        if not isinstance(c, dict):
            raise CaseError(f"case {i} is not an object")
        cid = c.get("id", f"#{i}")
        for key, typ in REQUIRED.items():
            if not isinstance(c.get(key), typ):
                raise CaseError(f"case {cid}: field {key!r} missing or not {typ.__name__}")
        if c["expect"] not in ("pass", "block"):
            raise CaseError(f"case {cid}: expect must be pass or block")
        if not isinstance(c.get("cwd", ""), str) or ("cwd" in c and not c["cwd"].strip()):
            raise CaseError(f"case {cid}: cwd must be a non-blank string")
        for key in ("id", "tool"):
            if not c[key].strip():
                raise CaseError(f"case {cid}: {key} is blank")
        # Every field a replay or a rule match reads is checked here, before the first case runs.
        field = {"Bash": "command", "Read": "file_path", "Edit": "file_path", "Write": "file_path",
                 "NotebookEdit": "file_path"}.get(c["tool"])
        if field and not (isinstance(c["input"].get(field), str) and c["input"][field].strip()):
            raise CaseError(f"case {cid}: a {c['tool']} input needs a non-blank string {field}")
        if cid in seen:
            raise CaseError(f"case id {cid} appears twice")
        seen.add(cid)
        c["cwd"] = os.path.expanduser(c.get("cwd", str(HOME)).replace("$HOME", str(HOME)))
        c["input"] = _expand_home(c["input"])
    if only is not None:   # an empty selector selects nothing; it is not "all"
        cases = [c for c in cases if c["id"] == only]
        if not cases:
            raise CaseError(f"--only {only}: no case has that id")
    return cases


if __name__ == "__main__":
    sys.exit(main())
