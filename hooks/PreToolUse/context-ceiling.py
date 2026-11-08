#!/usr/bin/env python3
"""Context ceiling enforcement — Linear RA-7433 (founder directive, Phill, 03/09/2026).

Two lines, whichever fires first:

    soft (WRAP UP) = min(350_000, 50% of window)
    hard (STOP)    = min(400_000, 55% of window)

REVISION 2, after a cross-vendor audit (Codex, 03/09/2026) returned FAIL with 6 P1s against
revision 1. Every one is closed here, and each has a control in test-context-ceiling.sh. The
lesson from that audit is written down because it is the reason this file is shaped as it is:
revision 1's ten controls all passed, and all ten asked only "does it block what I told it to
block?". None asked "do the surrounding paths fail open?" -- and six of them did.

  P1-ESTIMATOR-CRASH-FAILS-OPEN   Claude Code treats EVERY PreToolUse exit except 2 as
                                  non-blocking. Revision 1 caught one exception type, so a
                                  malformed usage field exited 1 and the call proceeded while
                                  armed. Fixed: a top-level boundary converts anything
                                  unexpected into a deny while armed.
  P1-UNKNOWN-WINDOW-FAILS-OPEN    Falling back to absolute-only let an ambiguous 200k session
                                  run to 500k. "Honest about the ambiguity" is not the same as
                                  safe. Fixed: while armed, an unknown window is a refusal.
  P1-HARD-STOP-NOT-LATCHED        Level came from the latest record only, so a compaction
                                  cleared a crossed ceiling. Fixed: a session-bound latch on
                                  disk; once hard is crossed it stays crossed.
  P1-UNRELATED-HANDOFF-UNLOCKS    Any handoff in a rolling 6h window unlocked every tool.
                                  Fixed: the handoff must name this session id and post-date
                                  the recorded crossing.
  P1-BASH-FIRST-VERB-BYPASS       Only the first verb was checked, so `git status; npm test`
                                  passed. Fixed: shlex parse, reject every shell metacharacter,
                                  and drop the arbitrary-execution verbs.
  P1-SOFT-NOT-SURFACED            stderr from an exit-0 hook goes to the debug log and never
                                  reaches Claude, so the soft notice went nowhere. Fixed:
                                  structured JSON on stdout.

Measurement (RA-7433 item 1) is the harness's own accounting, not an estimate. Assistant turns
in the transcript carry `message.usage`. Where a turn has an `iterations` breakdown, the last
executor iteration is used rather than the aggregate: the aggregate sums executor AND advisor
attempts (one observed record read 256,256 aggregate against 129,042 for the last executor),
and the advisor's tokens never occupied this window.

Usage:
    context-ceiling.py                      # hook mode: hook payload as JSON on stdin
    context-ceiling.py --report [PATH]      # status; PATH defaults to $CLAUDE_TRANSCRIPT_PATH
    context-ceiling.py --selftest           # controls; exit 0 only if all pass

Arming: enforcement is gated on ~/.claude/context-ceiling.armed. Unarmed the hook reports and
always allows, so installing it cannot brick a machine before it is proven. Armed it fails
CLOSED -- anything it cannot measure, it denies.
"""

from __future__ import annotations

import json
import os
import pathlib
import shlex
import sys
import time

HOME = pathlib.Path.home()
ARM_MARKER = HOME / ".claude" / "context-ceiling.armed"
CONFIG = HOME / ".claude" / "context-ceiling.json"
# Overridable so the control suite can use a throwaway directory. Revision 2's suite did
# `rm -rf` on the shared latch dir, which would erase other live sessions' hard crossings on
# an armed machine -- a control that damages the system it checks, the second of that family
# in this file's history. Tests must never touch the real one.
LATCH_DIR = pathlib.Path(
    os.environ.get("CONTEXT_CEILING_LATCH_DIR") or (HOME / ".claude" / "context-ceiling-latches")
)
HANDOFF_DIR = HOME / "session-handoffs"

ABS_SOFT = 350_000
ABS_HARD = 400_000
PCT_SOFT = 0.50
PCT_HARD = 0.55

# Tools still permitted past the hard line: exactly what it takes to WRITE the handoff and
# land committed work. "Blocks every further tool call" taken literally would block the very
# tools the block is demanding you use.
HANDOFF_TOOLS = {"Read", "Write", "Edit", "NotebookEdit", "TodoWrite", "Bash"}

# Bash past the hard line. Deliberately excludes python3, gh, cp, mv and echo: the audit
# showed `python3 -c "..."` is arbitrary execution, and the others were never needed to write
# a handoff. Anything not here is denied, so the list errs small on purpose.
HANDOFF_BASH_VERBS = {"git", "ls", "cat", "date", "head", "tail", "wc", "pwd", "mkdir", "test"}

# Any of these means the command is not one simple command, so the verb check cannot speak
# for the whole line. `git status; npm test` is the case that got through revision 1.
SHELL_METACHARACTERS = (";", "&", "|", "\n", "\r", "`", "$(", ">", "<", "(", ")", "{", "}")


class EstimatorUnavailable(Exception):
    """The estimator could not produce a number it is willing to stand behind."""


# --------------------------------------------------------------------------- measurement

def _usage_total(usage: dict) -> int:
    return (
        int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_creation_input_tokens") or 0)
        + int(usage.get("cache_read_input_tokens") or 0)
        + int(usage.get("output_tokens") or 0)
    )


def _occupancy(usage: dict) -> int:
    """Window occupancy for one turn.

    When `iterations` is present, the aggregate spans executor and advisor attempts, and the
    advisor's tokens never sat in this window. The last executor iteration is the current
    response's real occupancy. Falls back to the top-level fields when there is no breakdown.
    """
    iterations = usage.get("iterations")
    if isinstance(iterations, list) and iterations:
        executors = [
            it for it in iterations
            if isinstance(it, dict) and it.get("type") in (None, "message")
        ]
        if executors:
            return _usage_total(executors[-1])
    return _usage_total(usage)


def read_usage(transcript_path: str) -> tuple[int, int, str]:
    """Return (latest_occupancy, observed_max, model). Raises rather than returning a zero."""
    if not transcript_path or not isinstance(transcript_path, str):
        raise EstimatorUnavailable("no transcript path given")
    p = pathlib.Path(transcript_path).expanduser()
    if not p.is_file():
        raise EstimatorUnavailable(f"transcript not found: {transcript_path}")

    latest = None
    observed_max = 0
    model = "unknown"
    try:
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"usage"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                msg = rec.get("message")
                if not isinstance(msg, dict):
                    continue
                usage = msg.get("usage")
                if not isinstance(usage, dict):
                    continue
                try:
                    total = _occupancy(usage)
                except (TypeError, ValueError) as exc:
                    # A malformed usage field is a measurement failure, not a zero.
                    raise EstimatorUnavailable(f"unparseable usage record: {exc}") from exc
                if total <= 0:
                    continue
                latest = total
                observed_max = max(observed_max, total)
                m = msg.get("model")
                if isinstance(m, str) and m != "<synthetic>":
                    model = m
    except OSError as exc:
        raise EstimatorUnavailable(f"transcript unreadable: {exc}") from exc

    if latest is None:
        raise EstimatorUnavailable("no usage records in transcript")
    return latest, observed_max, model


# ----------------------------------------------------------------------------- thresholds

def load_config() -> dict:
    if CONFIG.is_file():
        try:
            data = json.loads(CONFIG.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}
    return {}


def resolve_window(model: str, cfg: dict) -> tuple[int | None, str]:
    """Return (window, provenance). None means unknown -- which, while armed, is a refusal.

    The transcript records `claude-opus-5` for BOTH the 200k and the 1M variant, so the model
    string alone cannot pick between them and this function will not pretend otherwise.
    """
    env = os.environ.get("CLAUDE_CONTEXT_WINDOW")
    if env and env.isdigit() and int(env) > 0:
        return int(env), "env CLAUDE_CONTEXT_WINDOW"

    windows = cfg.get("windows")
    if isinstance(windows, dict) and isinstance(windows.get(model), int):
        return windows[model], f"config windows[{model}]"

    default = cfg.get("default_window")
    if isinstance(default, int) and default > 0:
        return default, "config default_window"

    return None, "unknown -- the model string cannot distinguish 200k from 1M"


def thresholds(window: int) -> tuple[int, int, str]:
    """min(absolute, percentage) -- the tighter of the founder's number and RA-7433's."""
    soft = min(ABS_SOFT, int(window * PCT_SOFT))
    hard = min(ABS_HARD, int(window * PCT_HARD))
    which = "percentage" if int(window * PCT_HARD) < ABS_HARD else "absolute"
    return soft, hard, f"{which} binds (window {window:,})"


# --------------------------------------------------------------------------------- latch

def latch_path(session_id: str) -> pathlib.Path:
    safe = "".join(c for c in session_id if c.isalnum() or c in "-_")[:128] or "unknown"
    return LATCH_DIR / f"{safe}.json"


def read_latch(session_id: str) -> dict | None:
    p = latch_path(session_id)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def write_latch(session_id: str, used: int, hard: int) -> None:
    """Once hard is crossed it STAYS crossed. A compaction lowers the live number; it does
    not mean the session may carry on, which is what revision 1 concluded."""
    try:
        LATCH_DIR.mkdir(parents=True, exist_ok=True)
        latch_path(session_id).write_text(json.dumps({
            "session_id": session_id,
            "crossed_at": time.time(),
            "crossed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "used_at_crossing": used,
            "hard": hard,
        }))
    except OSError:
        pass  # a latch we cannot write must not crash the hook; the live check still denies


def session_handoff(session_id: str, crossed_at: float) -> pathlib.Path | None:
    """A handoff clears the hard line only if it names THIS session and post-dates the
    crossing. Revision 1 accepted any handoff in a rolling 6-hour window, so an unrelated
    session's file unlocked every tool."""
    if not HANDOFF_DIR.is_dir() or not session_id:
        return None
    for f in sorted(HANDOFF_DIR.glob("*.md")):
        try:
            if f.stat().st_mtime < crossed_at:
                continue
            if session_id in f.read_text(encoding="utf-8", errors="replace"):
                return f
        except OSError:
            continue
    return None


# ---------------------------------------------------------------------------- bash policy

def bash_allowed(command: str) -> bool:
    """One simple command whose verb is on the handoff list. Anything with shell
    metacharacters is rejected outright: the verb of a compound command speaks only for its
    first segment, which is how `git status; npm test` passed revision 1."""
    if not isinstance(command, str) or not command.strip():
        return False
    if any(ch in command for ch in SHELL_METACHARACTERS):
        return False
    try:
        parts = shlex.split(command)
    except ValueError:
        return False  # unbalanced quoting: cannot be read, so it is not permitted
    if not parts:
        return False
    return pathlib.Path(parts[0]).name in HANDOFF_BASH_VERBS


# ---------------------------------------------------------------------------- assessment

def assess(payload: dict, armed: bool) -> dict:
    if not isinstance(payload, dict):
        raise EstimatorUnavailable("hook payload was not a JSON object")

    transcript = payload.get("transcript_path")
    session_id = payload.get("session_id") or ""
    if not isinstance(session_id, str):
        session_id = ""

    latest, observed_max, model = read_usage(transcript)
    window, provenance = resolve_window(model, load_config())

    if window is None:
        if armed:
            # Refusing to guess is right; substituting the LOOSER pair is not. An ambiguous
            # 200k session would otherwise run from its real 110k ceiling to 500k.
            raise EstimatorUnavailable(
                f"window unknown for model '{model}' -- set CLAUDE_CONTEXT_WINDOW or "
                f"windows['{model}'] in {CONFIG}"
            )
        soft, hard, binding = ABS_SOFT, ABS_HARD, "absolute only (window unknown, unarmed)"
    else:
        soft, hard, binding = thresholds(window)

    # The level comes from the session HIGH-WATER MARK, not the latest turn. Two distinct
    # ways a compaction could otherwise un-cross the line, and revision 1 had both:
    #   - within one transcript, a 600k turn followed by a 100k turn (observed_max catches it)
    #   - across invocations, if the crossing scrolled out of view (the latch catches it)
    # Fixing only the latch left the first case open -- observed_max was computed and then
    # never consulted, which is exactly how the audit worded the finding.
    latch = read_latch(session_id) if session_id else None
    high_water = max(latest, observed_max)
    if latch is not None:
        high_water = max(high_water, int(latch.get("used_at_crossing") or 0))

    if high_water >= hard:
        level = "HARD"
        if session_id and latch is None:
            write_latch(session_id, high_water, hard)
            latch = read_latch(session_id)
    elif high_water >= soft:
        level = "SOFT"
    else:
        level = "OK"

    return {
        "level": level, "used": latest, "observed_max": observed_max, "model": model,
        "window": window, "window_provenance": provenance, "soft": soft, "hard": hard,
        "binding": binding, "pct": (latest / window * 100) if window else None,
        "transcript": transcript, "session_id": session_id, "latch": latch,
        "high_water": high_water, "latched": high_water > latest,
    }


def format_report(a: dict) -> str:
    pct = f"{a['pct']:.1f}% of {a['window']:,}" if a["pct"] is not None else "window unknown"
    latched = (f"  (HIGH WATER {a['high_water']:,} -- a compaction does not un-cross the line)"
               if a["latched"] else "")
    return (
        f"context-ceiling [{a['level']}] {a['used']:,} tokens ({pct}){latched}\n"
        f"  model      : {a['model']}\n"
        f"  window     : {a['window_provenance']}\n"
        f"  soft / hard: {a['soft']:,} / {a['hard']:,} -- {a['binding']}\n"
        f"  headroom   : {max(0, a['hard'] - a['used']):,} to the hard line"
    )


# --------------------------------------------------------------------------- hook plumbing

def deny(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def soft_notice(a: dict) -> int:
    """Structured stdout. stderr on an exit-0 hook reaches the debug log and nothing else,
    so revision 1's soft warning was never seen by anyone."""
    text = (
        f"{format_report(a)}\n\nSOFT LINE CROSSED (RA-7433). Take no new scope: no new file "
        f"sweeps, no new subagent fan-out, no new review round. Finish only the unit in "
        f"flight, then write a handoff to {HANDOFF_DIR} naming session {a['session_id']} and "
        f"stop. {max(0, a['hard'] - a['used']):,} tokens of headroom remain."
    )
    print(json.dumps({
        "systemMessage": f"Context ceiling: SOFT line crossed ({a['used']:,} tokens). Wrap up.",
        "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text},
    }))
    return 0


def hook_mode() -> int:
    armed = ARM_MARKER.exists()
    try:
        raw = sys.stdin.read()
    except OSError:
        raw = ""

    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        payload = {}

    try:
        a = assess(payload, armed)
    except EstimatorUnavailable as exc:
        if not armed:
            return 0
        return deny(
            f"CONTEXT CEILING: cannot measure this session ({exc}). Failing closed per "
            f"RA-7433 item 4. Write a handoff to {HANDOFF_DIR} and start a fresh session, "
            f"or disarm with: rm {ARM_MARKER}"
        )

    if a["level"] == "OK":
        return 0
    if a["level"] == "SOFT":
        return soft_notice(a)

    # HARD
    if not armed:
        print(f"{format_report(a)}\n\nHARD LINE CROSSED (RA-7433) -- unarmed, not blocking.",
              file=sys.stderr)
        return 0

    crossed_at = (a["latch"] or {}).get("crossed_at", 0) or 0
    handoff = session_handoff(a["session_id"], crossed_at)
    if handoff is not None:
        return 0  # this session's handoff exists; let it land its work

    tool = payload.get("tool_name", "")
    if tool in HANDOFF_TOOLS:
        if tool != "Bash":
            return 0
        tool_input = payload.get("tool_input")
        cmd = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
        if bash_allowed(cmd):
            return 0

    return deny(
        f"{format_report(a)}\n\nHARD LINE CROSSED (RA-7433). Tool '{tool}' is BLOCKED until a "
        f"handoff naming session {a['session_id']} exists in {HANDOFF_DIR}. Permitted "
        f"meanwhile: Read/Write/Edit, and a single simple Bash command from "
        f"{sorted(HANDOFF_BASH_VERBS)} (no pipes, redirects, substitutions or ';'). Write the "
        f"handoff -- goal, state, done-with-evidence, next, blockers, Linear ids -- commit and "
        f"push what is behind a receipt, then stop."
    )


# --------------------------------------------------------------------------------- selftest

def _newest_transcript() -> pathlib.Path | None:
    projects = HOME / ".claude" / "projects"
    newest, newest_mtime = None, 0.0
    if projects.is_dir():
        for f in projects.glob("*/*.jsonl"):
            try:
                m = f.stat().st_mtime
            except OSError:
                continue
            if m > newest_mtime:
                newest, newest_mtime = f, m
    return newest


def selftest() -> int:
    ok = True

    newest = _newest_transcript()
    if newest is None:
        print("POSITIVE CONTROL FAIL: no transcript found to measure", file=sys.stderr)
        ok = False
    else:
        try:
            used, _, model = read_usage(str(newest))
            if used <= 0:
                print(f"POSITIVE CONTROL FAIL: parsed {newest} but got {used}", file=sys.stderr)
                ok = False
            else:
                print(f"POSITIVE CONTROL PASS: {used:,} tokens from {newest.name} ({model})")
        except EstimatorUnavailable as exc:
            print(f"POSITIVE CONTROL FAIL: {exc}", file=sys.stderr)
            ok = False

    try:
        read_usage("/nonexistent/transcript-that-cannot-exist.jsonl")
        print("NEGATIVE CONTROL FAIL: missing transcript did not raise", file=sys.stderr)
        ok = False
    except EstimatorUnavailable:
        print("NEGATIVE CONTROL PASS: missing transcript raises EstimatorUnavailable")

    s1M, h1M, _ = thresholds(1_000_000)
    s200, h200, _ = thresholds(200_000)
    if (s1M, h1M) != (350_000, 400_000) or (s200, h200) != (100_000, 110_000):
        print(f"THRESHOLD CONTROL FAIL: 1M={s1M}/{h1M} 200k={s200}/{h200}", file=sys.stderr)
        ok = False
    else:
        print("THRESHOLD CONTROL PASS: 1M -> 350k/400k (absolute binds); "
              "200k -> 100k/110k (percentage binds)")

    # Regression control for P1-BASH-FIRST-VERB-BYPASS.
    bash_cases = [
        ("git status", True), ("ls -la", True),
        ("git status; npm test", False), ("git status && npm test", False),
        ("git status | tee x", False), ("python3 -c \"print(1)\"", False),
        ("echo $(npm test)", False), ("cat a > b", False), ("npm test", False),
    ]
    bad = [c for c, want in bash_cases if bash_allowed(c) != want]
    if bad:
        print(f"BASH CONTROL FAIL: {bad}", file=sys.stderr)
        ok = False
    else:
        print(f"BASH CONTROL PASS: {len(bash_cases)} cases incl. compound-command bypasses")

    # Regression control for P2-ITERATIONS-ARE-AGGREGATED.
    agg = {"input_tokens": 4, "cache_creation_input_tokens": 2539,
           "cache_read_input_tokens": 253562, "output_tokens": 151,
           "iterations": [
               {"type": "message", "input_tokens": 2, "cache_creation_input_tokens": 810,
                "cache_read_input_tokens": 126376, "output_tokens": 26},
               {"type": "advisor_message", "input_tokens": 128640,
                "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
                "output_tokens": 9556},
               {"type": "message", "input_tokens": 2, "cache_creation_input_tokens": 1729,
                "cache_read_input_tokens": 127186, "output_tokens": 125}]}
    if _occupancy(agg) != 129042:
        print(f"ITERATIONS CONTROL FAIL: got {_occupancy(agg)}, expected 129042", file=sys.stderr)
        ok = False
    else:
        print("ITERATIONS CONTROL PASS: last executor iteration 129,042 used, "
              "not the 256,256 aggregate")

    print("ARMED" if ARM_MARKER.exists() else "NOT ARMED (report-only; enforcement is off)")
    return 0 if ok else 1


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()

    if "--report" in sys.argv:
        args = [a for a in sys.argv[1:] if a != "--report"]
        path = args[0] if args else os.environ.get("CLAUDE_TRANSCRIPT_PATH")
        scoped = True
        if not path:
            # P2-REPORT-CROSS-SESSION-RACE: newest-across-all-projects is a parser smoke
            # test, not current-session evidence, and it is labelled as such.
            n = _newest_transcript()
            path, scoped = (str(n) if n else None), False
        if not path:
            print("context-ceiling: no transcript to report on", file=sys.stderr)
            return 1
        try:
            a = assess({"transcript_path": path, "session_id": ""}, armed=False)
            print(format_report(a))
            if not scoped:
                print("  NOTE       : newest transcript across ALL projects -- this may not "
                      "be your session. Pass a path or set CLAUDE_TRANSCRIPT_PATH.")
            return 0
        except EstimatorUnavailable as exc:
            print(f"context-ceiling: {exc}", file=sys.stderr)
            return 1

    return hook_mode()


try:  # one block-log format for every blocking hook: hooks/lib/block_log.py
    import os as _bl_os
    sys.path.append(_bl_os.path.join(_bl_os.path.dirname(_bl_os.path.realpath(__file__)), '..', 'lib'))
    from block_log import run_logged
except ImportError:  # not installed beside this hook: decide exactly as before, unlogged
    def run_logged(_hook, fn):
        return fn()


if __name__ == "__main__":
    try:
        sys.exit(run_logged("context_ceiling", main))
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 -- deliberate catch-all
        # P1-ESTIMATOR-CRASH-FAILS-OPEN. Every exit code except 2 is non-blocking, so an
        # unhandled exception in revision 1 silently permitted the call while armed.
        if ARM_MARKER.exists():
            print(f"CONTEXT CEILING: internal error ({type(exc).__name__}: {exc}). Failing "
                  f"closed per RA-7433 item 4. Disarm with: rm {ARM_MARKER}", file=sys.stderr)
            sys.exit(2)
        sys.exit(0)
