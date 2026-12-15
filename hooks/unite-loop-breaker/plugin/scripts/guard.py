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
  assign          CLI: guard.py assign <key> <owner> <YYYY-MM-DD> [depends-on]
  report          CLI: human-readable ledger dump (every ledger, labelled, when no folder is given)

  The CLI writes a ledger only when CLAUDE_PLUGIN_DATA names it. Otherwise hypothesis,
  resolve and assign are queued in ~/.claude/state/unite-loop-breaker-inbox.jsonl and the
  next hook run applies them to the ledger the hooks use (see ONE OWNER below).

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

# ONE OWNER FOR EVERY LEDGER WRITE (14/11/2026, UNI-2711). The harness gives hooks
# CLAUDE_PLUGIN_DATA; a shell does not. Four times the CLI chose the ledger for itself and
# chose wrong, one kind of defect each time: ~/.claude/state (0 entries while the hooks held
# 325, 08/09/2026); the first sorted plugins/data folder (the dead -inline one, which took
# 127 hypotheses the Stop hook never read); a pointer file the hooks wrote, followed when
# stale; and that pointer checked against hook heartbeats, followed when both writes failed.
# So the CLI no longer chooses. Without CLAUDE_PLUGIN_DATA its writes go to INBOX, and every
# hook run, the only party that knows its ledger, applies each entry to that ledger exactly
# once. A CLI that cannot write INBOX says so and exits 1.
LEDGER_NAME = "unite-loop-ledger.json"


def _home(*parts):
    """A path under ~/.claude with this system's separators, so a report shows one clean path."""
    return os.path.join(os.path.expanduser("~"), ".claude", *parts)


INBOX = _home("state", "unite-loop-breaker-inbox.jsonl")
INBOX_DAYS = 14         # an older inbox entry is not applied, and its id is forgotten (_live)
HOOK_MODES = ("session-start", "pre-bash", "post-bash", "stop")
WRITE_MODES = ("hypothesis", "resolve", "assign")


def _candidates():
    """Every ledger on this machine, for `report` only. Nothing writes by this list."""
    import glob as _glob
    pat = _home("plugins", "data", "unite-loop-breaker*")
    found = [h for h in sorted(_glob.glob(pat)) if os.path.exists(os.path.join(h, LEDGER_NAME))]
    legacy = _home("state")
    if os.path.exists(os.path.join(legacy, LEDGER_NAME)):
        found.append(legacy)
    return found


# A hook always knows its folder: the harness variable, or ~/.claude/state when it is wired
# from settings.json rather than as a plugin. The CLI has a folder only when it is told one.
_MODE = sys.argv[1] if len(sys.argv) > 1 else ""
if os.environ.get("CLAUDE_PLUGIN_DATA"):
    STATE_DIR = os.environ["CLAUDE_PLUGIN_DATA"]
elif _MODE in HOOK_MODES:
    STATE_DIR = _home("state")
else:
    STATE_DIR = None
LEDGER = os.path.join(STATE_DIR, LEDGER_NAME) if STATE_DIR else None
CARDS = os.path.join(STATE_DIR, "blockers") if STATE_DIR else None

# Only watch commands that can actually block a PR.
SCOPE = re.compile(r"(^|\s|;|&|\|)(git|gh|vercel|supabase|npm|pnpm|yarn|bun|make)\b")

# Failure fingerprints. _class() is the only way a pattern gets into CLASSES, and it puts START and
# END around every one, so no class can hold a bare number or match inside a longer name: a commit
# hash, a count, a path, a branch, a version or a URL is not a failure (UNI-3636: hash b1401993b was
# labelled auth; review of 25814f0c: so was docs/403-forbidden.md). `words` match as whole words.
# `codes` match only with their meaning beside them: "HTTP 403", "status: 401", "403 Forbidden",
# "SQLSTATE 42710"; a line number ("x.md:403: forbidden", cat -n, blame) or an exit code is none.
# `marks` are symbols, `lines` are whole-line runner fingerprints. Text is already lower case.
START = r"(?<![\w/\\?&])(?<!\w[-.@#~+:])"    # not inside a name: "a-", "a.", "a:", "/", "?" lead into one
END = r"(?![\w/\\]|[-.@#~+]\w)"              # and "-a", ".a", "/" carry one on
CODE = (r"(?:https?(?:/\d(?:\.\d)?)?|(?:http[ _-]?)?status(?:[ _-]?code)?|(?<!exit )code|(?:http ?)?error|sqlstate)"
        r"[ \t\"':=(\[]{1,5}e?%s")
REASON = r"(?:%s|\(%s\))(?::|,| -)? (?:unauthori[sz]ed|forbidden)"


def _class(name, words=(), codes=(), marks=(), lines=()):
    parts = list(words)
    parts += [CODE % c for c in codes]
    parts += [REASON % (c, c) for c in codes]
    bounded = [START + "(?:%s)" % p + END for p in parts] + ["^(?:%s)" % p + END for p in lines]
    return name, re.compile("|".join(bounded + list(marks)), re.M)


# Ordered most-specific first.
CLASSES = [
    _class("gate-receipt", ["gate receipt", "pr_release_gate(?:_blocked|_heavy_lock_held)?", "release gate",
                            "receipt (?:is )?(?:stale|missing)"]),
    _class("shell-substitution", ["shell substitution", "command substitution not allowed"]),
    _class("branch-protection", ["protected branch", "required status checks?", "review required",
                                 "changes requested", "not mergeable", "blocked by branch protection"]),
    _class("ci-red", ["checks? (?:have )?failed", "some checks were not successful",
                      "workflow run failed"], marks=["❌"]),
    _class("merge-conflict", ["merge conflicts?", "automatic merge failed", "conflict in"]),
    _class("auth", ["permission denied", "authentication failed", "not authorized", "gh auth"],
           codes=("401", "403")),
    _class("no-upstream", ["no upstream", "set-upstream", r"rejected[^\n]{0,300}non-fast-forward", "fetch first"]),
    _class("pg-duplicate", ["already exists"], codes=("42710",)),
    # Line-anchored runner fingerprints only: bare words matched zero-exit commit prose.
    _class("test-fail", lines=[r"(?:error:?\s*)?(?:\d+ )?tests? failed", r"\S{0,2} ?failing tests?:",
                               "assertionerror", r"[= ]*\d+ failed\b[^\n]*\bin \d+(?:\.\d+)?s",
                               r"failed \S+::\S*"]),
    _class("build-fail", ["build failed", "compilation (?:errors?|failed)", r"(?:\w{1,80}\.){0,8}type ?errors?", "tsc"]),
]

# The only part of a command that does not name what it acts on is a commit hash: a retry after a new
# commit is the same attempt. A number names an object (a PR, a run, an issue, a port), so it stays.
# Until UNI-3663 a number of four digits became <n> and PR 2740 and PR 2741 were one command failing
# twice. In 331 real failures on the PC (30/11/2026) that rule joined three pairs, each two objects.
HEX = re.compile(r"\b(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")
WS = re.compile(r"\s+")
ENVPRE = re.compile(r"^(?:[A-Z_][A-Z0-9_]*=\S+\s+)+")


def _now():
    return int(time.time())


# ONE WRITER AT A TIME (review of 6230de89: sessions running at once each read the ledger, changed
# their copy and replaced the file, so records were lost and two writers could share one temporary
# file). Every change holds the file's lock from before the read until the process ends, and the
# system frees it then, however the process ends. hold() is the only way to a held file, and save()
# refuses a file that is not held. A hook that cannot get the lock in time decides from what it
# reads and records nothing; a CLI write fails loudly.
LOCK_WAIT = 3.0         # seconds; the shortest hook timeout in hooks.json is 10
_held = {}


def _try_lock(fd):
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def hold(path):
    """Take `path`'s lock for the rest of this process. False when it is not free within LOCK_WAIT."""
    if path in _held:
        return True
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return False
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            _try_lock(fd)
        except OSError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return False
            time.sleep(0.02)
        else:
            _held[path] = fd
            return True


def _read_ledger(path):
    """The one judge of a ledger file: ("absent", {}), ("ok", dict) or ("unreadable", None)."""
    try:
        with open(path, "r") as f:
            d = json.load(f)
    except FileNotFoundError:
        return "absent", {}
    except Exception:
        return "unreadable", None
    return ("ok", d) if isinstance(d, dict) else ("unreadable", None)


def unread(path):
    """What to say of a ledger that exists and cannot be read, else None. Every mode that shows what
    the ledger holds says this: not read never looks like empty."""
    if _read_ledger(path)[0] != "unreadable":
        return None
    return ("ledger %s cannot be read as a JSON object, so its blockers are unknown; no repeat is "
            "denied or recorded until it is repaired" % path)


def load(path=None, strict=False):
    """A missing ledger is blank. An unreadable one is blank for a hook (never block), and
    save() will not replace it; strict=True (a CLI write) refuses it outright."""
    path = path or LEDGER
    state, d = _read_ledger(path)
    if state == "unreadable":
        if strict:
            raise ValueError("ledger %s cannot be read as a JSON object; it was left unchanged" % path)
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
    """True when the ledger now holds d. Only change() calls this.

    save() is the only writer of the ledger, so it alone refuses to replace a ledger that
    exists but cannot be read (review of be1d52db: a hook read one as blank, drained the inbox
    into it and replaced it, destroying its history). The file stays as it is for repair, and
    queued inbox entries stay pending until then.

    Only the lock holder writes, so one temporary name is enough. It is not the ".tmp" that 1.0.1
    used: a session still running 1.0.1 takes no lock."""
    try:
        if LEDGER not in _held:
            return False
        if _read_ledger(LEDGER)[0] == "unreadable":
            return False
        tmp = LEDGER + ".next"
        with open(tmp, "w") as f:
            json.dump(d, f, indent=1)
        os.replace(tmp, LEDGER)
        return True
    except Exception:
        return False


def change(d, *steps):
    """The only way a ledger changes, in memory or on disk (review of 20799ff6: a queued hypothesis
    that could not be saved still unlocked a denied command, at every run). Each step changes a
    copy and returns True when it changed it. `d` takes the copy only when it is on disk, so
    whatever a mode decides from `d` is on record. False: nothing changed, here or on disk."""
    trial = json.loads(json.dumps(d))
    if not any([step(trial) for step in steps]) or not save(trial):
        return False
    d.clear()
    d.update(json.loads(json.dumps(trial)))
    return True


def acknowledge(what, landed, message):
    """The only place a CLI write is reported as done (review of ceae207c: a swallowed save and
    an append onto a partial line both printed success). `landed` re-reads the result the way
    the hooks read it; if the write is not there, exit 1 and acknowledge nothing."""
    try:
        ok = bool(landed())
    except Exception:
        ok = False
    if not ok:
        sys.stderr.write("unite-loop-breaker: %s did not land; read back found nothing. "
                         "Nothing is acknowledged.\n" % what)
        sys.exit(1)
    print(message)


def normalize(cmd):
    c = ENVPRE.sub("", (cmd or "").strip())
    c = c.replace('"', "").replace("'", "")
    c = HEX.sub("<sha>", c)
    return WS.sub(" ", c).lower()


def same_command(r, norm, repo):
    """The one rule for which command a record is about. It reads the command, not the stored key, so
    a record made under an earlier normalize() still binds, and is cleared by, its own command."""
    return r.get("repo") == repo and normalize(r.get("cmd")) == norm


def classify(text):
    t = (text or "").lower()
    for name, pat in CLASSES:
        if pat.search(t):
            return name
    return "unknown"


# A test runner's own final summary ("Tests  3 failed | 40 passed", "== 3 failed, 2 passed in 1s =="):
# a count of one or more failures at the start of a line. Read only for a command that runs a runner.
RUNNER_CMD = re.compile(r"\b(?:pytest|vitest|jest|(?:npm|pnpm|yarn|bun)(?:\s+run)?\s+test|make\s+test)\b")
RUNNER_SUMMARY = re.compile(r"(?mi)^[ =]*(?:test(?:s| files)\b:?\s+)?[1-9]\d* failed\b")
UNREADABLE_CMD = "<unreadable post-bash hook input>"

# `gh pr checks --help`, additional exit codes: "8: Checks pending". gh exits 1 when a check failed, so
# 8 is a reading that is not finished: not a failure, not a pass (UNI-3663). It means that only when gh
# is all that ran, so the WHOLE command must be that one reading, after at most a `cd`, variables or
# a wsl that only chooses where it runs. Anything else that exits 8 (a pipe, a second command, a substitution) is a failure as before.
PENDING_EXIT = "8"      # compared as text: an exit code that cannot be read as a number is a failure
EXIT_LINE = re.compile(r"\AExit code (\d+)(?:\s|\Z)")  # how the harness starts a failed command's `error`
_SP = r"(?:[ \t]|\\\r?\n)+"                          # a newline ends a command unless a backslash is before it
_ARG = r"(?:\"[^\"`$\\]*\"|'[^']*'|[^\s;&|()<>\"'`\\])+"
_WORD = r"[^\s;&|()<>\"'`\\$]+"        # after `wsl --` a second shell reads the text, so quotes protect nothing


def _gh(arg):
    return (r"gh(?:\.exe)?" + _SP + "pr" + _SP + "(?:(?:-R|--repo)(?:" + _SP + "|=)" + arg + _SP + ")?checks"
            "(?:" + _SP + "(?:" + arg + r"|\d?>>?[ \t]*" + arg + r"|\d?>&\d))*")


PENDING_CMD = re.compile(
    r"\A\s*(?:cd" + _SP + _ARG + r"[ \t]*(?:&&|;)\s*)?(?:[A-Za-z_]\w*=" + _ARG + _SP + r")*"
    r"(?:wsl(?:\.exe)?" + _SP + "(?:(?:-d|--distribution|-u|--user|--cd)" + _SP + _ARG + _SP + ")*--" + _SP + _gh(_WORD) + "|" + _gh(_ARG) + ")"
    r"\s*\Z")  # nothing after it


def still_pending(cmd, code, interrupted):
    """True when this run read checks that are not finished. outcome() is the only caller."""
    return code == PENDING_EXIT and not interrupted and bool(PENDING_CMD.match(cmd))


def outcome(data, cmd):
    """(failed, text, cls) for THIS run, from the harness's structured result only. `failed` is
    True, False, or None when the result is not in yet (still_pending): no failure and no pass.

    PostToolUseFailure means the command did not return success; `error` is its own output.
    PostToolUse means it returned, unless the response carries a nonzero exit code or an
    interrupted flag, or has no readable response (fail closed). Words in the output never
    decide failure: output often quotes an earlier run (a tailed log full of old FAIL lines).
    The one text rule is a test runner's own summary line, for a command that runs a runner,
    because `|| true` or a pipe can turn a red suite into exit 0. `text` only names the class.
    """
    resp = data.get("tool_response")
    if data.get("hook_event_name") == "PostToolUseFailure":
        err = data.get("error")
        text = err if isinstance(err, str) else (resp if isinstance(resp, str) else "")
        line = EXIT_LINE.search(text)
        if still_pending(cmd, line.group(1) if line else None, data.get("is_interrupt") is True):
            return None, text, "unknown"
        return True, text, classify(text)
    if not isinstance(resp, dict):
        return True, "no structured tool_response (fail closed)", "unknown"
    stdout, stderr = resp.get("stdout"), resp.get("stderr")
    text = "%s\n%s" % (stdout if isinstance(stdout, str) else "", stderr if isinstance(stderr, str) else "")
    for key in ("exit_code", "exitCode", "returncode"):
        if resp.get(key) is not None:
            try:
                code = int(resp[key])
            except (TypeError, ValueError, OverflowError):
                return True, "unreadable %s %r (fail closed)" % (key, resp[key]), "unknown"
            if still_pending(cmd, str(resp[key]), resp.get("interrupted") is True):
                return None, text, "unknown"
            if code != 0:
                return True, text, classify(text)
    if resp.get("interrupted") is True:
        return True, text, classify(text)
    if RUNNER_CMD.search(cmd) and isinstance(stdout, str) and RUNNER_SUMMARY.search(stdout):
        return True, text, "test-fail"
    return False, text, "unknown"


def sig(cmd, cls, repo):
    return "%s::%s::%s" % (repo, normalize(cmd), cls)


def repo_of(cwd):
    return os.path.basename((cwd or "").rstrip("/")) or "unknown-repo"


def read_input():
    try:
        raw = sys.stdin.read()
        obj = json.loads(raw) if raw.strip() else {}
    except Exception:
        return {"_unreadable": True}  # post-bash fails closed on this; other modes ignore it
    return obj if isinstance(obj, dict) else {"_unreadable": True}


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


def binding_blockers(d, cwd):
    """The one rule for which blockers bind a session: repeated (>= MAX_REPEAT), not parked, and
    either from this repo or failed within STOP_STALE_DAYS. Stop and session start share it.
    "This repo" is repo_of(cwd), the label the retry denial and clear-on-success compare, never a
    piece of the path: a row labelled with the home folder bound everything under it (UNI-3682)."""
    here = repo_of((cwd or "").replace("\\", "/")).lower()
    now = _now()
    return [r for r in open_blockers(d) if r.get("fails", 0) >= MAX_REPEAT
            and r.get("reassess_on", 0) <= now       # an assigned, parked blocker waits for its date
            and ((r.get("repo") or "").lower() == here
                 or (now - r.get("last_ts", now)) <= STOP_STALE_DAYS * 86400)]


def newest(live):
    """The record whose failure is the latest. Stop decides from it and names it (UNI-3663: it decided
    from the latest failure and named the record with the most)."""
    return max(live, key=lambda r: r.get("seq", 0))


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
    problem = unread(LEDGER)
    if problem:
        out({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                    "additionalContext": "unite-loop-breaker: " + problem + "."}})
    live = binding_blockers(d, data.get("cwd"))
    if not live:
        return
    lines = ["Open blockers carried over from previous sessions (unite-loop-breaker ledger):"]
    for r in live[:6]:
        lines.append("- [%s] %s — failed %d times over %d days. Last error class: %s. Command: %s" % (
            r.get("repo"), r["key"].split("::")[-1], r.get("fails", 0), r.get("age_days", 0),
            r.get("cls"), (r.get("cmd") or "")[:120]))
    if len(live) > 6:
        lines.append("- and %d more that bind this session. Run guard.py report to see all of them." % (len(live) - 6))
    if d["hypotheses"]:
        lines.append("Hypotheses already tried and ruled out:")
        for h in d["hypotheses"][-5:]:
            lines.append("- %s" % h.get("text", "")[:200])
    lines.append("Repeating any of these commands unchanged will be denied. Record a new hypothesis first: "
                 "python3 <plugin>/scripts/guard.py hypothesis \"<theory> | <discriminating test>\"")
    out({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                "additionalContext": "\n".join(lines)}})


_GIT_FLAGS = ("--no-pager", "--no-optional-locks", "--no-replace-objects", "-p", "--bare")
_MESSAGE_SHORT = re.compile(r"-[A-Za-z]*m")   # -m, -am, -sm: the next word is the message


def _plain_words(cmd):
    """The command as shell segments of (start, end, value) words, or None.

    Only the plain shape is read: no double quote, no backslash, balanced single quotes. Anything
    else returns None and the caller judges the whole text."""
    if '"' in cmd or "\\" in cmd or cmd.count("'") % 2:
        return None
    segments, cur, i, n = [[]], None, 0, len(cmd)

    def close():
        nonlocal cur
        if cur is not None:
            segments[-1].append((cur[0], cur[1], "".join(cur[2])))
        cur = None

    while i < n:
        ch = cmd[i]
        if ch == "'":
            j = cmd.index("'", i + 1)
            cur = cur or [i, i, []]
            cur[2].append(cmd[i + 1:j])
            i = cur[1] = j + 1
            continue
        # Text outside single quotes that the shell runs (a substitution, a backtick span, a process
        # substitution) is not a word this reader can blank: the whole text is judged instead.
        if ch == "`" or (ch in "$<>" and cmd[i + 1:i + 2] == "("):
            return None
        if ch in " \t\r<>":
            close()
        elif ch in "&|;\n()":
            close()
            segments.append([])
        else:
            cur = cur or [i, i, []]
            cur[2].append(ch)
            cur[1] = i + 1
        i += 1
    close()
    return segments


def _without_commit_messages(cmd):
    """`cmd` with the message of each `git commit` / `git tag` emptied, because a message is text
    and bash runs nothing inside the single quotes around it (UNI-3584).

    Only the value of -m / -am / --message of a segment whose program is git and whose subcommand
    is commit or tag (after any -C, -c or plain global flag), is blanked, and only when the segment
    holds exactly one message; the estate gate lets no other form through. A single-quoted span
    anywhere else, such as the script of `sh -c '...'` or an alias value, is code a child shell
    runs and stays in the text. Any shape this reader does not judge is returned whole."""
    segments = _plain_words(cmd)
    if segments is None:
        return cmd
    spans = []
    for words in segments:
        vals = [w[2] for w in words]
        k = 0
        while k < len(vals) and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", vals[k]):
            k += 1
        if k >= len(vals) or os.path.basename(vals[k].replace("\\", "/")).lower() not in ("git", "git.exe"):
            continue
        k += 1
        while k < len(vals) and (vals[k] in ("-C", "-c") or vals[k] in _GIT_FLAGS):
            k += 2 if vals[k] in ("-C", "-c") else 1
        if k >= len(vals) or vals[k] not in ("commit", "tag"):
            continue
        found = [idx + 1 for idx in range(k + 1, len(vals) - 1)
                 if vals[idx] == "--message" or _MESSAGE_SHORT.fullmatch(vals[idx])]
        if len(found) == 1:   # the estate gate judges a second message whole, so this does too
            spans.append((words[found[0]][0], words[found[0]][1], "''"))
    for begin, stop, text in sorted(spans, reverse=True):
        cmd = cmd[:begin] + text + cmd[stop:]
    return cmd


def mode_pre_bash(d, data):
    ti = data.get("tool_input") or {}
    cmd = ti.get("command") or ""
    if not cmd or not SCOPE.search(cmd):
        return
    repo = repo_of(data.get("cwd"))
    session = data.get("session_id") or ""

    # Known-bad shape: shell substitution around git/gh. The estate gate rejects this.
    if re.search(r"(\$\(|`)", _without_commit_messages(cmd)) and re.search(r"\b(git|gh)\b", cmd):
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
        if not r.get("resolved") and r.get("fails", 0) >= MAX_REPEAT and same_command(r, norm, repo):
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
    if data.get("_unreadable"):
        cmd, failed, text, cls_guess = UNREADABLE_CMD, True, "hook input was not a readable JSON object", "unknown"
    else:
        ti = data.get("tool_input") or {}
        cmd = ti.get("command") or ""
        if not cmd or not SCOPE.search(cmd):
            return
        failed, text, cls_guess = outcome(data, cmd)
    text = (text or "")[:4000]
    repo = repo_of(data.get("cwd"))
    norm = normalize(cmd)

    if failed is None:
        return
    if not failed:
        # Success clears matching blockers.
        def clear(t):
            mine = [r for r in t["attempts"].values() if not r.get("resolved") and same_command(r, norm, repo)]
            for r in mine:
                r["resolved"] = _now()
            return bool(mine)
        change(d, clear)
        return

    cls = cls_guess
    k = next((k for k, r in d["attempts"].items() if r.get("cls") == cls and same_command(r, norm, repo)),
             sig(cmd, cls, repo))

    def fail(t):
        rec = t["attempts"].get(k) or {"repo": repo, "cmd": cmd, "norm": norm, "cls": cls,
                                       "fails": 0, "first_ts": _now(), "errors": []}
        rec["fails"] = rec.get("fails", 0) + 1
        rec["last_ts"] = _now()
        rec["seq"] = next_seq(t)
        rec["resolved"] = None
        snippet = WS.sub(" ", re.sub(r"[^\x20-\x7e]", "", text))[:160]
        if snippet and snippet not in rec["errors"]:
            rec["errors"].append(snippet)
        t["attempts"][k] = rec
        return True
    # A hypothesis still queued was made before this failure: it goes on record first, or it would
    # be applied after it and unlock an attempt.
    if not change(d, drain_inbox, fail):
        return  # the failure is not on record, so the next attempt will not be denied: say nothing

    rec = d["attempts"][k]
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
    if d["sessions"].get(session, {}).get("stopped_once"):
        return
    live = binding_blockers(d, data.get("cwd"))
    if not live:
        return
    last_h = d["hypotheses"][-1].get("seq", 0) if d["hypotheses"] else 0
    r = newest(live)
    if last_h > r.get("seq", 0):
        return

    def mark(t):
        t["sessions"].setdefault(session, {})["stopped_once"] = True
        return True
    if not change(d, mark):
        return  # an unrecorded block would repeat at every Stop, with no way out
    reason = ("Do not end here. %s still has an unresolved blocker (%s, %d failed attempts, %d days old, "
              "ledger record %d, command: %s) and no new hypothesis has been recorded since the last failure. Before stopping: write the "
              "differential diagnosis, run the second-model audit, and log the result with "
              "guard.py hypothesis \"<theory> | <test>\". If it truly cannot be resolved this session, "
              "record the blocker and the exact question the founder must answer."
              % (r.get("repo"), r.get("cls"), r.get("fails", 0), r.get("age_days", 0), r.get("seq", 0),
                 WS.sub(" ", r.get("cmd") or "")[:120]))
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


def apply_hypothesis(d, argv, ts=None):
    text = " ".join(argv).strip()
    if not text:
        raise ValueError('usage: guard.py hypothesis "<theory> | <discriminating test>"')
    d["hypotheses"].append({"ts": int(ts or _now()), "seq": next_seq(d), "text": text})
    return "logged. one further attempt unlocked."


def apply_resolve(d, argv, ts=None):
    key = (argv[0] if argv else "").strip()
    n = 0
    for k, r in d["attempts"].items():
        if key and key in k and not r.get("resolved"):
            r["resolved"] = _now()
            n += 1
    return "resolved %d blocker(s)" % n


def apply_assign(d, argv, ts=None):
    """assign <key-substring> <owner> <YYYY-MM-DD> [depends-on text]: park a blocker with an owner.

    Until the date the blocker no longer blocks Stop. It still denies a third identical command."""
    if len(argv) < 3:
        raise ValueError("usage: guard.py assign <key-substring> <owner> <YYYY-MM-DD> [depends-on]")
    key, owner, day = argv[0].strip(), argv[1].strip(), argv[2].strip()
    try:
        when = time.mktime(time.strptime(day, "%Y-%m-%d"))
    except ValueError:
        raise ValueError("date must be YYYY-MM-DD")
    n = 0
    for k, r in d["attempts"].items():
        if key and key in k and not r.get("resolved"):
            r["owner"], r["reassess_on"] = owner, when
            if len(argv) > 3:
                r["depends_on"] = " ".join(argv[3:])
            n += 1
    return "assigned %d blocker(s) to %s, reassess %s" % (n, owner, day)


APPLY = {"hypothesis": apply_hypothesis, "resolve": apply_resolve, "assign": apply_assign}


def _blank():
    return {"attempts": {}, "hypotheses": [], "sessions": {}, "seq": 0}


def arg_error(mode, argv):
    """The one argument check: the write applied to a blank ledger, so only the arguments can
    fail. Returns the error message, or None when the arguments are valid. The CLI calls it
    before queuing; drain_inbox calls it to tell a bad entry from a damaged ledger."""
    try:
        APPLY[mode](_blank(), argv)
    except Exception as exc:  # a blank ledger cannot be damaged, so any error is the arguments'
        return str(exc) or type(exc).__name__
    return None


def queue_write(mode, argv):
    """Append one CLI write to INBOX for the hooks to apply. Exit 1 when it cannot be written."""
    import uuid
    entry = {"id": uuid.uuid4().hex, "ts": _now(), "mode": mode, "argv": list(argv)}
    try:
        if not hold(INBOX):
            raise OSError("the inbox lock is not free or cannot be made")
        with open(INBOX, "ab") as f:
            # A crash can leave the last line unterminated; start on a fresh line so this entry
            # is not joined to it. acknowledge() below is what proves the entry is readable.
            lead = b"\n" if f.tell() and not _ends_with_newline(INBOX) else b""
            f.write(lead + (json.dumps(entry) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
    except Exception as exc:
        sys.stderr.write("unite-loop-breaker: %s not queued (%s: %s). No ledger was changed.\n"
                         % (mode, type(exc).__name__, exc))
        sys.exit(1)
    acknowledge(mode, lambda: any(e[0] == entry["id"] for e in _inbox_entries()),
                "queued %s for the hooks (%s). The next hook run, on your next Bash command, applies "
                "it to the ledger the hooks use. This CLI chose no ledger." % (mode, entry["id"][:8]))


def _ends_with_newline(path):
    with open(path, "rb") as f:
        f.seek(-1, os.SEEK_END)
        return f.read(1) == b"\n"


def _live(ts):
    """The inbox's only age rule. The reader uses it; the applied-id memory follows the reader
    (drain_inbox), so it has no age rule of its own."""
    return _now() - ts <= INBOX_DAYS * 86400


def _inbox_entries():
    """Every live entry. A missing inbox is empty; one that cannot be read raises OSError, because
    read as empty it made the ledger forget what it had applied, and a later run applied it again."""
    try:
        with open(INBOX, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        try:
            e = json.loads(line)
            out.append((str(e["id"]), e["mode"], [str(a) for a in e.get("argv", [])], float(e.get("ts", 0))))
        except Exception:
            continue
    return [e for e in out if e[1] in WRITE_MODES and _live(e[3])]


def drain_inbox(d):
    """Apply every inbox entry this ledger has not applied yet. Returns True when d changed.

    The memory of applied ids is DERIVED FROM THE READER, never kept by a rule of its own: after
    each run it is exactly the applied ids that _inbox_entries still returns. So it cannot
    forget an entry the reader returns, whatever the count (review of ceae207c) or the form an
    earlier version stored it in (review of 7eeb6b2f: a list was reset, and a live entry was
    applied again). Any earlier form is read as ids.

    An entry counts as applied only with proof (review of 7ad0b1f3: any error marked it
    applied, so a damaged seq discarded a valid hypothesis for good): it applied to a copy of
    the ledger, which then replaces the ledger; or arg_error, the CLI's own check, says its
    arguments can never apply. Any other failure is the ledger's, so the entry waits for a
    later run. Error types cannot tell the two apart: a damaged seq raises ValueError too."""
    prior = d.get("inbox_applied")
    applied = {str(x) for x in prior} if isinstance(prior, (list, dict)) else set()
    try:
        entries = _inbox_entries()
    except OSError:
        return False  # not read is not empty: keep every applied id and apply nothing
    changed = False
    for eid, mode, argv, ts in entries:
        if eid in applied:
            continue
        if arg_error(mode, argv) is None:
            trial = json.loads(json.dumps(d))
            try:
                APPLY[mode](trial, argv, ts)
            except Exception:
                continue  # the ledger, not the entry, failed: leave the entry for a later run
            d.clear()
            d.update(trial)
        applied.add(eid)
        changed = True
    keep = [e[0] for e in entries if e[0] in applied]
    if keep != prior:
        changed = True
    d["inbox_applied"] = keep
    return changed


def report_all():
    """`report` with no folder given: every ledger, labelled. It picks none and writes nothing."""
    found = _candidates()
    if not found:
        print("no ledger found")
    try:
        entries, missing = _inbox_entries(), None
    except OSError as exc:
        entries, missing = [], "inbox cannot be read: %s" % exc
    for folder in found:
        d = load(os.path.join(folder, LEDGER_NAME))
        waiting = [e for e in entries if e[0] not in set(d.get("inbox_applied", []))]
        print("== %s  (%s)" % (folder, missing or "%d inbox entr%s not yet applied" % (
            len(waiting), "y" if len(waiting) == 1 else "ies")))
        mode_report(d, os.path.join(folder, LEDGER_NAME))


def mode_report(d, path):
    if unread(path):
        print(unread(path))
        return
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
    mode = _MODE
    args = sys.argv[2:]
    if mode in WRITE_MODES:
        if STATE_DIR is None:
            problem = arg_error(mode, args)  # arguments are checked before anything is queued
            if problem:
                print(problem)
                sys.exit(1)
            queue_write(mode, args)
            sys.exit(0)
        hold(LEDGER)  # when it is not free, change() refuses and acknowledge() says so
        d = load(strict=True)
        try:
            msg = []
            landed = change(d, lambda t: msg.append(APPLY[mode](t, args)) or True)
        except ValueError as exc:
            print(exc)
            sys.exit(1)
        acknowledge(mode, lambda: landed and load() == d, "%s\nledger: %s" % (msg[0], LEDGER))
        sys.exit(0)
    if mode == "report":
        if STATE_DIR is None:
            report_all()
        else:
            mode_report(load(), LEDGER)
            print("ledger: %s" % LEDGER)
        sys.exit(0)
    if mode not in HOOK_MODES:
        sys.exit(0)
    data = read_input()  # before the lock: nothing waits on another process while holding it
    hold(LEDGER)         # when it is not free, change() refuses and the hook decides without writing
    d = load()
    change(d, drain_inbox)
    if mode == "session-start":
        mode_session_start(d, data)
    elif mode == "pre-bash":
        mode_pre_bash(d, data)
    elif mode == "post-bash":
        mode_post_bash(d, data)
    elif mode == "stop":
        mode_stop(d, data)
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
    # Fail-open is for hooks only: a hook never blocks the estate on a guard bug. A CLI run fails
    # loudly (review of 3ecf7a2b: this net also caught CLI errors, so a write on a damaged ledger
    # exited 0 having written nothing).
    try:
        sys.exit(_entry())
    except SystemExit:
        raise
    except Exception as exc:
        if _MODE in HOOK_MODES:
            sys.exit(0)
        sys.stderr.write("unite-loop-breaker: %s failed (%s: %s). Nothing is acknowledged.\n"
                         % (_MODE or "guard.py", type(exc).__name__, exc))
        sys.exit(1)
