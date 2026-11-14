#!/usr/bin/env python3
"""
unite-loop-breaker: stops an agent repeating a failed PR/CI attempt.

Modes (argv[1]):
  session-start   inject the open-blocker ledger into context at session start
  pre-bash        PreToolUse:Bash  -> deny a 3rd identical failed attempt
  post-bash       PostToolUse(+Failure):Bash -> record outcome, warn on repeats
  stop            Stop -> refuse to end a turn that left a blocker with no new hypothesis
  hypothesis      CLI escape hatch: guard.py hypothesis "<new theory> | <how it will be tested>"
  resolve         CLI: guard.py resolve <signature-or-key>   (marks a blocker cleared)
  report          CLI: human-readable ledger dump

Design rules (deliberate):
  * NEVER blocks on internal error. Any exception -> exit 0, silent. A broken guard
    must not become the next 2-week blocker.
  * No jq, no non-stdlib imports, Python 3.9 safe, no PATH assumptions.
  * Blocking always ships the *way out* in the same message.
"""

import json
import os
import re
import sys
import time

MAX_REPEAT = 2          # 1st + 2nd identical failure allowed; 3rd is denied
STOP_STALE_DAYS = 3        # foreign blockers older than this no longer block Stop
STALE_DAYS = 14         # blockers older than this are flagged as chronic

# ONE OWNER FOR WHERE THE LEDGER LIVES (14/11/2026). The harness gives hooks
# CLAUDE_PLUGIN_DATA; a shell does not. The CLI used to guess the folder, twice wrongly:
# ~/.claude/state (0 entries while the hooks held 325, 08/09/2026), then the first sorted
# plugins/data/unite-loop-breaker* folder, which on the PC was `-inline`, dead since
# 14/10/2026, so 127 hypotheses went where the Stop hook never looks. Now every hook run
# records the folder it uses in POINTER, and the CLI reads that. With no pointer and more
# than one candidate the CLI refuses and names them; it never picks one.
#
# A third instance of the same kind (review of dad16c56): a pointer naming a folder that
# still exists but is stale (the hook could not rewrite it) sent CLI writes to the old
# ledger. So the pointer is a claim, never an answer. Every hook run also writes HEARTBEAT
# in its own folder, which it can always write, and the CLI accepts the pointer only when no
# other candidate has a newer heartbeat. Any disagreement refuses.
LEDGER_NAME = "unite-loop-ledger.json"
HEARTBEAT = "hook-heartbeat"
POINTER = os.path.expanduser("~/.claude/state/unite-loop-breaker-ledger.path")
HOOK_MODES = ("session-start", "pre-bash", "post-bash", "stop")
REFUSAL = None  # why the CLI cannot know the folder; set by _resolve_state_dir


def _candidates():
    import glob as _glob
    pat = os.path.expanduser("~/.claude/plugins/data/unite-loop-breaker*")
    return [h for h in sorted(_glob.glob(pat)) if os.path.exists(os.path.join(h, LEDGER_NAME))]


def _beat(folder):
    """When a hook last ran with this folder as its ledger folder; 0 when never recorded."""
    try:
        with open(os.path.join(folder, HEARTBEAT), "r", encoding="utf-8") as f:
            return float(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0.0


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _resolve_state_dir():
    """The folder the hooks use, or None (with REFUSAL set) when that cannot be known."""
    global REFUSAL
    env = os.environ.get("CLAUDE_PLUGIN_DATA")
    if env:
        return env
    found = _candidates()
    recorded = ""
    try:
        with open(POINTER, "r", encoding="utf-8") as f:
            recorded = f.read().strip()
    except OSError:
        pass
    if recorded and os.path.isdir(recorded):
        newer = [h for h in found if not _same(h, recorded) and _beat(h) > _beat(recorded)]
        if not newer:
            return recorded
        REFUSAL = ("%s names %s, but a hook ran more recently with %s, so the pointer is stale."
                   % (POINTER, recorded, " and ".join(newer)))
        return None
    if len(found) == 1:
        return found[0]
    if found:
        REFUSAL = "No hook has recorded its folder in %s yet, and %d ledgers exist." % (POINTER, len(found))
        return None
    return os.path.expanduser("~/.claude/state")


def _record_hook_run(state_dir):
    """A hook run is the only authority on the folder. Leave a heartbeat in it, then point
    the CLI at it. Failures are silent: a hook never blocks on its own bookkeeping, and a
    pointer left stale is caught by the heartbeat check in _resolve_state_dir."""
    try:
        os.makedirs(state_dir, exist_ok=True)
        with open(os.path.join(state_dir, HEARTBEAT), "w", encoding="utf-8") as f:
            f.write("%.6f\n" % time.time())
    except Exception:
        pass
    try:
        try:
            with open(POINTER, "r", encoding="utf-8") as f:
                if f.read().strip() == state_dir:
                    return
        except OSError:
            pass
        os.makedirs(os.path.dirname(POINTER), exist_ok=True)
        tmp = POINTER + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(state_dir + "\n")
        os.replace(tmp, POINTER)
    except Exception:
        pass


def _refuse_ambiguous():
    lines = ["unite-loop-breaker: cannot tell which ledger the hooks use, so nothing was read or written.",
             REFUSAL or "", "Ledgers found:"]
    for h in _candidates():
        lines.append("  %s  (last written %s, last hook run %s)" % (
            h, time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(os.path.join(h, LEDGER_NAME)))),
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(_beat(h))) if _beat(h) else "never recorded"))
    lines.append("Re-run with CLAUDE_PLUGIN_DATA set to the folder the hooks use, for example:")
    lines.append('  export CLAUDE_PLUGIN_DATA="%s"' % (_candidates() or ["<folder>"])[0])
    sys.stderr.write("\n".join(lines) + "\n")
    sys.exit(1)


STATE_DIR = _resolve_state_dir()
LEDGER = os.path.join(STATE_DIR, LEDGER_NAME) if STATE_DIR else None
CARDS = os.path.join(STATE_DIR, "blockers") if STATE_DIR else None

# Only watch commands that can actually block a PR.
SCOPE = re.compile(r"(^|\s|;|&|\|)(git|gh|vercel|supabase|npm|pnpm|yarn|bun|make)\b")

# Failure fingerprints, ordered most-specific first.
CLASSES = [
    ("gate-receipt", r"gate receipt|pr_release_gate|release gate|receipt (is )?(stale|missing)"),
    ("shell-substitution", r"shell substitution|command substitution not allowed"),
    ("branch-protection", r"protected branch|required status check|review required|changes requested|not mergeable|blocked by branch protection"),
    ("ci-red", r"checks? (have )?failed|some checks were not successful|workflow run failed|❌"),
    ("merge-conflict", r"merge conflict|automatic merge failed|conflict in"),
    ("auth", r"permission denied|authentication failed|not authorized|403|401|gh auth"),
    ("no-upstream", r"no upstream|set-upstream|rejected.*non-fast-forward|fetch first"),
    ("pg-duplicate", r"42710|already exists"),
    # Line-anchored runner fingerprints only: bare words matched zero-exit commit prose.
    ("test-fail", r"(?m)^(?:error:?\s*)?(?:\d+ )?tests? failed\b|^\S{0,2} ?failing tests?:|^assertionerror\b|^[= ]*\d+ failed\b[^\n]*\bin \d+(\.\d+)?s|^failed \S+::"),
    ("build-fail", r"build failed|compilation (error|failed)|type ?error|tsc "),
]

HEX = re.compile(r"\b[0-9a-f]{7,40}\b")
NUM = re.compile(r"\b\d{4,}\b")
WS = re.compile(r"\s+")
ENVPRE = re.compile(r"^(?:[A-Z_][A-Z0-9_]*=\S+\s+)+")


def _now():
    return int(time.time())


def load():
    try:
        with open(LEDGER, "r") as f:
            d = json.load(f)
    except Exception:
        d = {}
    d.setdefault("attempts", {})     # signature -> record
    d.setdefault("hypotheses", [])   # list of {ts, session, text}
    d.setdefault("sessions", {})     # session_id -> {"stopped_once": bool}
    d.setdefault("seq", 0)           # monotonic event counter (ordering beats timestamps)
    return d


def next_seq(d):
    d["seq"] = int(d.get("seq", 0)) + 1
    return d["seq"]


def save(d):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = LEDGER + ".tmp"
        with open(tmp, "w") as f:
            json.dump(d, f, indent=1)
        os.replace(tmp, LEDGER)
    except Exception:
        pass


def normalize(cmd):
    c = ENVPRE.sub("", (cmd or "").strip())
    c = c.replace('"', "").replace("'", "")
    c = HEX.sub("<sha>", c)
    c = NUM.sub("<n>", c)
    return WS.sub(" ", c).lower()[:300]


def classify(text):
    t = (text or "").lower()
    for name, pat in CLASSES:
        if re.search(pat, t):
            return name
    return "unknown"


def sig(cmd, cls, repo):
    return "%s::%s::%s" % (repo, normalize(cmd), cls)


def repo_of(cwd):
    return os.path.basename((cwd or "").rstrip("/")) or "unknown-repo"


def read_input():
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return {}


def out(obj):
    sys.stdout.write(json.dumps(obj))
    sys.exit(0)


def open_blockers(d):
    now = _now()
    live = []
    for k, r in d["attempts"].items():
        if r.get("resolved"):
            continue
        if r.get("fails", 0) >= 1:
            r = dict(r)
            r["key"] = k
            r["age_days"] = int((now - r.get("first_ts", now)) / 86400)
            live.append(r)
    live.sort(key=lambda r: (-r.get("fails", 0), -r.get("age_days", 0)))
    return live


def write_card(rec):
    try:
        os.makedirs(CARDS, exist_ok=True)
        name = re.sub(r"[^a-z0-9]+", "-", rec["key"].lower())[:60] + ".md"
        p = os.path.join(CARDS, name)
        with open(p, "w") as f:
            f.write("# Chronic blocker: %s\n\n" % rec.get("cls"))
            f.write("- repo: %s\n- attempts: %s\n- first seen: %s\n- last seen: %s\n\n" % (
                rec.get("repo"), rec.get("fails"),
                time.strftime("%Y-%m-%d %H:%M", time.localtime(rec.get("first_ts", 0))),
                time.strftime("%Y-%m-%d %H:%M", time.localtime(rec.get("last_ts", 0)))))
            f.write("## Command that keeps being retried\n\n```\n%s\n```\n\n" % rec.get("cmd", ""))
            f.write("## Recorded error signatures\n\n")
            for e in rec.get("errors", [])[-5:]:
                f.write("- %s\n" % e)
            f.write("\n## Required next step\n\nCross-model audit. Feed this file plus the last CI log to the second-model auditor and return a differential diagnosis (>=3 candidate causes, each with a cheap discriminating test).\n")
        return p
    except Exception:
        return None


# ---------------------------------------------------------------- modes

def mode_session_start(d, data):
    live = open_blockers(d)
    if not live:
        return
    lines = ["Open blockers carried over from previous sessions (unite-loop-breaker ledger):"]
    for r in live[:6]:
        lines.append("- [%s] %s — failed %d times over %d days. Last error class: %s. Command: %s" % (
            r.get("repo"), r["key"].split("::")[-1], r.get("fails", 0), r.get("age_days", 0),
            r.get("cls"), (r.get("cmd") or "")[:120]))
    if d["hypotheses"]:
        lines.append("Hypotheses already tried and ruled out:")
        for h in d["hypotheses"][-5:]:
            lines.append("- %s" % h.get("text", "")[:200])
    lines.append("Repeating any of these commands unchanged will be denied. Record a new hypothesis first: "
                 "python3 <plugin>/scripts/guard.py hypothesis \"<theory> | <discriminating test>\"")
    out({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                "additionalContext": "\n".join(lines)}})


def mode_pre_bash(d, data):
    ti = data.get("tool_input") or {}
    cmd = ti.get("command") or ""
    if not cmd or not SCOPE.search(cmd):
        return
    repo = repo_of(data.get("cwd"))
    session = data.get("session_id") or ""

    # Known-bad shape: shell substitution around git/gh. The estate gate rejects this.
    if re.search(r"(\$\(|`)", cmd) and re.search(r"\b(git|gh)\b", cmd):
        out({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "Shell substitution around a git/gh command is rejected by the estate release gate, "
                "so this call cannot succeed. Resolve the value in a separate Bash call, then pass "
                "the literal string.")}})

    norm = normalize(cmd)
    hot = []
    for k, r in d["attempts"].items():
        if (not r.get("resolved") and r.get("norm") == norm and r.get("repo") == repo
                and r.get("fails", 0) >= MAX_REPEAT):
            r = dict(r)
            r["key"] = k
            hot.append(r)
    if not hot:
        return

    rec = max(hot, key=lambda r: r.get("fails", 0))
    # A new hypothesis logged after the last failure buys one more attempt.
    last_h = d["hypotheses"][-1].get("seq", 0) if d["hypotheses"] else 0
    if last_h > rec.get("seq", 0):
        return

    card = write_card(rec)
    out({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": (
            "LOOP BREAK. This exact command has already failed %d times in %s with error class '%s'. "
            "Errors seen: %s. Running it again produces no new information.\n"
            "Do these three things instead, in order:\n"
            "1. Read %s and state at least three candidate root causes, each with a cheap test that "
            "distinguishes it from the others.\n"
            "2. Send that file plus the raw failure output to the second-model auditor for an independent "
            "differential diagnosis; treat agreement between models as the only evidence that counts.\n"
            "3. Log the winning theory with: python3 %s hypothesis \"<theory> | <discriminating test>\" "
            "— that unlocks exactly one more attempt.\n"
            "If the error class is 'branch-protection' or 'ci-red', the block is a policy/CI condition, "
            "not a code defect: fix the failing check or the protection rule, do not re-push."
            % (rec.get("fails", 0), rec.get("repo"), rec.get("cls"),
               "; ".join(rec.get("errors", [])[-3:]) or "n/a",
               card or LEDGER, os.path.abspath(__file__)))}})


def mode_post_bash(d, data):
    ti = data.get("tool_input") or {}
    cmd = ti.get("command") or ""
    if not cmd or not SCOPE.search(cmd):
        return
    resp = data.get("tool_response")
    text = json.dumps(resp) if not isinstance(resp, str) else resp
    text = (text or "")[:4000]
    # Failed only if the harness said so, or the output carries a specific CLASSES
    # fingerprint. The old generic word list banked ZERO-EXIT commands whose output
    # merely contained those words, including positive-control pairs.
    cls_guess = classify(text)
    failed = (data.get("hook_event_name") == "PostToolUseFailure") or (cls_guess != "unknown")
    repo = repo_of(data.get("cwd"))
    norm = normalize(cmd)

    if not failed:
        # Success clears matching blockers.
        cleared = 0
        for k, r in d["attempts"].items():
            if r.get("norm") == norm and r.get("repo") == repo and not r.get("resolved"):
                r["resolved"] = _now()
                cleared += 1
        if cleared:
            save(d)
        return

    cls = cls_guess
    k = sig(cmd, cls, repo)
    rec = d["attempts"].get(k) or {"repo": repo, "cmd": cmd, "norm": norm, "cls": cls,
                                   "fails": 0, "first_ts": _now(), "errors": []}
    rec["fails"] = rec.get("fails", 0) + 1
    rec["last_ts"] = _now()
    rec["seq"] = next_seq(d)
    rec["resolved"] = None
    snippet = WS.sub(" ", re.sub(r"[^\x20-\x7e]", "", text))[:160]
    if snippet and snippet not in rec["errors"]:
        rec["errors"].append(snippet)
    d["attempts"][k] = rec
    save(d)

    if rec["fails"] >= MAX_REPEAT:
        carded = dict(rec)
        carded["key"] = k
        card = write_card(carded)
        out({"hookSpecificOutput": {
            "hookEventName": data.get("hook_event_name", "PostToolUse"),
            "additionalContext": (
                "Repeat failure #%d for this command in %s, error class '%s'. The next identical attempt "
                "will be denied. Escalation card: %s. Produce a differential diagnosis and get a second-model "
                "audit before touching this again." % (rec["fails"], repo, cls, card or LEDGER))},
             "systemMessage": "unite-loop-breaker: %s failed %d× (%s)" % (repo, rec["fails"], cls)})


def mode_stop(d, data):
    if data.get("stop_hook_active"):
        return
    session = data.get("session_id") or "s"
    sess = d["sessions"].setdefault(session, {})
    if sess.get("stopped_once"):
        return
    cwd = (data.get("cwd") or "").replace("\\", "/").lower()
    # A foreign blocker whose last failure is over STOP_STALE_DAYS old no longer blocks Stop;
    # it stays in the ledger and in session-start. Same-repo blockers always block.
    live = [r for r in open_blockers(d) if r.get("fails", 0) >= MAX_REPEAT
            and r.get("reassess_on", 0) <= _now()       # an assigned, parked blocker waits for its date
            and ((r.get("repo") or "").lower() in cwd
                 or (_now() - r.get("last_ts", _now())) <= STOP_STALE_DAYS * 86400)]
    if not live:
        return
    last_h = d["hypotheses"][-1].get("seq", 0) if d["hypotheses"] else 0
    newest_fail = max(r.get("seq", 0) for r in live)
    if last_h > newest_fail:
        return
    sess["stopped_once"] = True
    save(d)
    r = live[0]
    reason = ("Do not end here. %s still has an unresolved blocker (%s, %d failed attempts, %d days old) "
              "and no new hypothesis has been recorded since the last failure. Before stopping: write the "
              "differential diagnosis, run the second-model audit, and log the result with "
              "guard.py hypothesis \"<theory> | <test>\". If it truly cannot be resolved this session, "
              "record the blocker and the exact question the founder must answer."
              % (r.get("repo"), r.get("cls"), r.get("fails", 0), r.get("age_days", 0)))
    # Current Claude Code docs (Sep 2026): Stop is blocked by hookSpecificOutput.permissionDecision="deny"
    # or by exit code 2 with the reason on stderr. The legacy top-level decision/reason keys are kept for
    # older CLIs. Exit 2 guarantees the block even if the JSON shape is ever rejected.
    print(json.dumps({
        "decision": "block",
        "reason": reason,
        "hookSpecificOutput": {"hookEventName": "Stop",
                               "permissionDecision": "deny",
                               "additionalContext": reason}}))
    sys.stderr.write(reason + "\n")
    sys.exit(2)


def mode_hypothesis(d, argv):
    text = " ".join(argv).strip()
    if not text:
        print("usage: guard.py hypothesis \"<theory> | <discriminating test>\"")
        sys.exit(1)
    d["hypotheses"].append({"ts": _now(), "seq": next_seq(d), "text": text})
    save(d)
    print("logged. one further attempt unlocked.")


def mode_resolve(d, argv):
    key = (argv[0] if argv else "").strip()
    n = 0
    for k, r in d["attempts"].items():
        if key and key in k and not r.get("resolved"):
            r["resolved"] = _now()
            n += 1
    save(d)
    print("resolved %d blocker(s)" % n)


def mode_assign(d, argv):
    """assign <key-substring> <owner> <YYYY-MM-DD> [depends-on text]: park a blocker with an owner.

    Until the date the blocker no longer blocks Stop. It still denies a third identical command."""
    if len(argv) < 3:
        print("usage: guard.py assign <key-substring> <owner> <YYYY-MM-DD> [depends-on]")
        sys.exit(1)
    key, owner, day = argv[0].strip(), argv[1].strip(), argv[2].strip()
    try:
        when = time.mktime(time.strptime(day, "%Y-%m-%d"))
    except ValueError:
        print("date must be YYYY-MM-DD")
        sys.exit(1)
    n = 0
    for k, r in d["attempts"].items():
        if key and key in k and not r.get("resolved"):
            r["owner"], r["reassess_on"] = owner, when
            if len(argv) > 3:
                r["depends_on"] = " ".join(argv[3:])
            n += 1
    save(d)
    print("assigned %d blocker(s) to %s, reassess %s" % (n, owner, day))


def mode_report(d):
    live = open_blockers(d)
    if not live:
        print("no open blockers")
        return
    for r in live:
        who = ""
        if r.get("owner"):
            who = "  [owner=%s reassess=%s]" % (
                r["owner"], time.strftime("%Y-%m-%d", time.localtime(r.get("reassess_on", 0))))
        print("%-22s %-18s fails=%-3d age=%-3dd  %s%s" % (
            r.get("repo"), r.get("cls"), r.get("fails", 0), r.get("age_days", 0), (r.get("cmd") or "")[:70], who))


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if STATE_DIR is None:
        if mode in HOOK_MODES:
            sys.exit(0)  # a hook never blocks on the guard's own ambiguity
        _refuse_ambiguous()
    if mode in HOOK_MODES and os.environ.get("CLAUDE_PLUGIN_DATA"):
        _record_hook_run(STATE_DIR)
    d = load()
    if mode == "session-start":
        mode_session_start(d, read_input())
    elif mode == "pre-bash":
        mode_pre_bash(d, read_input())
    elif mode == "post-bash":
        mode_post_bash(d, read_input())
    elif mode == "stop":
        mode_stop(d, read_input())
    elif mode == "hypothesis":
        mode_hypothesis(d, sys.argv[2:])
    elif mode == "resolve":
        mode_resolve(d, sys.argv[2:])
    elif mode == "assign":
        mode_assign(d, sys.argv[2:])
    elif mode == "report":
        mode_report(d)
    if mode in ("hypothesis", "resolve", "assign", "report"):
        print("ledger: %s" % LEDGER)
    sys.exit(0)


try:  # one block-log format for every blocking hook: hooks/lib/block_log.py
    sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "..", "lib"))
    sys.path.append(os.path.expanduser("~/.claude/hooks/lib"))  # an installed copy, on a machine with the Library
    from block_log import run_logged
except Exception:  # no usable block log beside this hook: decide exactly as before, unlogged
    def run_logged(_hook, fn):
        return fn()


def _entry():
    # Hook modes only: run_logged reads all of stdin first, which would hang a CLI run at a terminal.
    if (sys.argv[1] if len(sys.argv) > 1 else "") in HOOK_MODES:
        return run_logged("unite_loop_breaker", main)
    return main()


if __name__ == "__main__":
    try:
        sys.exit(_entry())
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)  # never block the estate on a guard bug
