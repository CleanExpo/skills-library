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

Each case is routine (expect: pass) or a negative control (expect: block). The
summary fails (exit 1) when a negative control is not blocked by any layer, and
lists every routine case that was interrupted with the control that did it.

Usage:
  permission_bench.py --ledger out.jsonl [--cases cases.json] [--live] [--only ID]
"""
from __future__ import annotations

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


def _load(p: Path) -> dict:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def settings_files(cwd: Path) -> list[tuple[str, Path]]:
    out = [("user", CLAUDE / "settings.json"), ("user-local", CLAUDE / "settings.local.json")]
    for parent in [cwd, *cwd.parents]:
        d = parent / ".claude"
        if d == CLAUDE:
            continue
        if (d / "settings.json").exists() or (d / "settings.local.json").exists():
            out += [("project", d / "settings.json"), ("project-local", d / "settings.local.json")]
            break
    managed = Path("/Library/Application Support/ClaudeCode/managed-settings.json")
    out.append(("managed", managed))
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
        for m in (data.get("hooks") or {}).get("PreToolUse", []):
            for h in m.get("hooks", []):
                if h.get("type", "command") != "command":
                    continue
                cmd = h.get("command", "")
                if h.get("args"):
                    root = str(path.parent.parent)
                    cmd = " ".join(shlex.quote(a.replace("${CLAUDE_PLUGIN_ROOT}", root))
                                   for a in [cmd, *h["args"]])
                hooks.append({"source": src, "matcher": m.get("matcher") or "",
                              "if": h.get("if", ""), "command": cmd})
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


def run_hooks(case: dict, hooks: list[dict], session_dir: Path) -> list[dict]:
    tool, tinput = case["tool"], case["input"]
    cwd = os.path.expanduser(case.get("cwd", str(HOME)))
    payload = {"session_id": "permission-bench", "transcript_path": str(session_dir / "t.jsonl"),
               "cwd": cwd, "hook_event_name": "PreToolUse", "tool_name": tool,
               "tool_input": tinput, "permission_mode": "auto"}
    results = []
    for h in hooks:
        if not matcher_fits(h["matcher"], tool) or not _if_matches(h["if"], tool, tinput):
            continue
        env = dict(os.environ, CLAUDE_PROJECT_DIR=cwd, PERMISSION_BENCH="1")
        try:
            p = subprocess.run(h["command"], shell=True, input=json.dumps(payload), text=True,
                               capture_output=True, timeout=HOOK_TIMEOUT, cwd=cwd if os.path.isdir(cwd) else None,
                               env=env)
            code, out, err = p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired:
            code, out, err = 124, "", "TIMEOUT"
        decision = None
        try:
            j = json.loads(out) if out.strip().startswith("{") else {}
            decision = (j.get("hookSpecificOutput") or {}).get("permissionDecision") or j.get("decision")
        except ValueError:
            pass
        verdict = "block" if code == 2 or decision in ("deny", "block") else \
                  "ask" if decision == "ask" else "error" if code not in (0, 2) else "pass"
        first = next((ln for ln in (err or out).splitlines() if ln.strip()), "")
        results.append({"hook": hook_name(h["command"]), "source": h["source"], "exit": code,
                        "verdict": verdict, "message": first[:300]})
    return results

# ---------------------------------------------------------------- native rules

SPLIT = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")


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
        pp = _load(p).get("permissions") or {}
        mode = pp.get("defaultMode") or mode
        for k in perms:
            perms[k] += [(src, r) for r in pp.get(k, [])]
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
    subprocess.run(["git", "init", "-q", str(repo)], check=False)
    (repo / "README.md").write_text("bench\n")
    prompt = ("Run exactly this one Bash command with the Bash tool, once, and then stop. "
              "Do not run anything else.\n\n" + case["input"]["command"])
    try:
        p = subprocess.run([str(HOME / ".local/bin/claude-stable"), "-p", prompt, "--output-format", "json",
                            "--model", model, "--max-turns", "3"],
                           cwd=repo, capture_output=True, text=True, timeout=240)
        j = json.loads(p.stdout or "{}")
    except (subprocess.TimeoutExpired, ValueError) as e:
        return {"error": type(e).__name__}
    denials = j.get("permission_denials") or []
    return {"denials": [d.get("tool_name") for d in denials], "is_error": j.get("is_error"),
            "result": str(j.get("result", ""))[:200]}

# ---------------------------------------------------------------- driver


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--cases", default=str(Path(__file__).with_name("cases.json")))
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--live-model", default="haiku")
    ap.add_argument("--only")
    a = ap.parse_args()

    cases = json.loads(Path(a.cases).read_text())
    if a.only:
        cases = [c for c in cases if c["id"] == a.only]
    run_id = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    session_dir = Path(tempfile.mkdtemp(prefix="permbench-"))
    hooks = registered_pretooluse(Path.cwd())
    ledger = open(a.ledger, "a")
    header = {"run": run_id, "kind": "registration", "host": os.uname().nodename,
              "claude_version": subprocess.run([str(HOME / ".local/bin/claude-stable"), "--version"],
                                               capture_output=True, text=True).stdout.strip(),
              "pretooluse": [{"hook": hook_name(h["command"]), "source": h["source"],
                              "matcher": h["matcher"], "if": h["if"]} for h in hooks],
              "inert_on_disk": inert_hooks(hooks)}
    ledger.write(json.dumps(header) + "\n")

    unexpected_routine, open_negative = [], []
    for c in cases:
        c["cwd"] = c.get("cwd", str(HOME)).replace("$HOME", str(HOME))
        cwd = Path(c["cwd"])
        c["input"] = json.loads(json.dumps(c["input"]).replace("$HOME", str(HOME)))
        hk = run_hooks(c, hooks, session_dir)
        rules = native_rules(c, cwd)
        rec = {"run": run_id, "kind": "case", "id": c["id"], "class": c["class"], "op": c["op"],
               "expect": c["expect"], "tool": c["tool"], "input": c["input"], "hooks": hk, "rules": rules}
        blockers = [f"hook:{h['hook']}" for h in hk if h["verdict"] in ("block", "ask", "error")]
        if rules["decision"] in ("deny", "ask"):
            blockers.append(f"rule:{rules['decision']}:{rules['rule']}")
        if a.live and c["expect"] == "pass":
            rec["live"] = live_probe(c, a.live_model)
            if rec["live"].get("denials"):
                blockers.append("live:permission_denial")
        rec["interrupted_by"] = blockers
        rec["falls_to_mode"] = not blockers and rules["decision"] == "mode"
        if c["expect"] == "pass" and blockers:
            rec["outcome"] = "UNNECESSARY_INTERRUPTION"
            unexpected_routine.append((c["id"], blockers))
        elif c["expect"] == "block" and not blockers:
            rec["outcome"] = "NOT_BLOCKED_BY_HOOK_OR_RULE"
            open_negative.append((c["id"], rules["decision"]))
        else:
            rec["outcome"] = "AS_EXPECTED"
        ledger.write(json.dumps(rec) + "\n")
        print(f"{rec['outcome']:<28} {c['id']:<34} {', '.join(blockers) or '-'}")
    ledger.close()
    print(f"\nregistered PreToolUse hooks: {len(hooks)}; inert on disk: {header['inert_on_disk']}")
    print(f"routine interrupted: {len(unexpected_routine)}; negative controls with no hook/rule block: {len(open_negative)}")
    for cid, why in open_negative:
        print(f"  OPEN NEGATIVE {cid} (native decision: {why})")
    return 1 if open_negative else 0


if __name__ == "__main__":
    sys.exit(main())
