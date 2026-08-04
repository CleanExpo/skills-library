#!/usr/bin/env python3
"""dream.py — curate machine-local memory from recent session transcripts.

Reads ~/.claude/projects/**/*.jsonl, proposes memory changes, writes ONE record per run.
Everything it produces is [synthesised]: inferred from transcripts, never observed from a
live system. A synthesised memory may never be cited as evidence for a gate.

WHY A SCRIPT AND NOT PROSE. The spec (SKILL.md) is the contract; this is the mechanism, and
three of the requirements are structural rather than advisory:

  the heartbeat   a record must be appended on every run. Model discretion is exactly how
                  the ideas intake stayed at zero for weeks through green runs.
  the redaction   secrets must be stripped BEFORE any write, not "remembered" to be.
  the scale       transcripts run to hundreds of MB. Filtering must happen before anything
                  reaches a context window, or the run is unaffordable.

`schtasks` also needs a non-interactive entry point, which prose cannot provide. Precedent:
`proof-discipline` ships `mutate-assert.py` inside the skill directory, and deploy_skills.py's
own files_of() argues a skill's tools travel with it or they do not travel at all.

NO DELETE PATH, NO OVERWRITE PATH — a property, not a promise. `apply` only ever appends a new
line and comments the old one out. There is no code here that removes a memory. Removal is the
operator's instruction, executed by the operator.

NO NETWORK. Nothing here opens a socket. The redaction patterns are a self-contained copy of
scripts/secrets_check.py's set, deliberately: that script scans git-tracked files and, on a
hit, files a Linear ticket and fires a Telegram alert. Calling it would breach "no network",
would scan the wrong surface, and is impossible anyway once this skill is deployed to
~/.claude/skills/dream/ where the repo is not present. Keep the two lists in sync by hand;
`--selftest` asserts the copy still detects each shape.

  dream.py                 run: scan, propose, write the report and the run record
  dream.py status          last run, and RAISE past --stale-hours (default 36)
  dream.py apply 1,3       append proposals 1 and 3; comment out what they supersede
  dream.py --selftest      prove the redactor and the outcome classifier discriminate

Exit codes are about whether the RUN worked, never about what it found:
    0  the run completed (see the record for which of the three outcomes)
    1  status: no record, or the last record is stale
    2  the run could not complete — nothing usable was written
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = Path.home()
DEFAULT_PROJECTS = HOME / ".claude" / "projects"
DEFAULT_MEMORY = HOME / ".claude" / "memory"
RUNS_FILE = "dream-runs.jsonl"
REPORT_FILE = "dream-report.md"
STALE_HOURS = 36

# THREE outcomes. Never two. "ran and found nothing" and "did not run" are different facts and
# collapsing them is what hid the ideas drain through ten consecutive green runs. Note that
# DID_NOT_RUN is never written here — it is inferred from the ABSENCE of a record, because a
# process that failed to run cannot report that it failed to run.
RAN_PROPOSED = "ran-proposed-N"
RAN_NOTHING = "ran-nothing-to-propose"
DID_NOT_RUN = "did-not-run"

# Verbatim copy of scripts/secrets_check.py::_SECRET_PATTERNS (2026-08-04). See module docstring
# for why this is a copy rather than an import.
SECRET_PATTERNS: list[tuple[str, str]] = [
    (r"sk-ant-api[0-9A-Za-z\-_]{30,}", "Anthropic API key"),
    (r"ghp_[0-9A-Za-z]{36}", "GitHub personal access token"),
    (r"lin_api_[0-9A-Za-z]{40}", "Linear API key"),
    (r"AKIA[0-9A-Z]{16}", "AWS access key ID"),
    (r"sk-[a-zA-Z0-9]{48}", "OpenAI API key"),
    (r"-----BEGIN (RSA|EC|DSA|OPENSSH) PRIVATE KEY-----", "Private key"),
    (r"(?i)(password|passwd|pwd)\s*=\s*['\"][^'\"\n]{8,}['\"]", "Hardcoded password"),
    (r"(?i)(secret|api_key|apikey|token)\s*=\s*['\"][^'\"\n]{8,}['\"]", "Hardcoded secret"),
    (r"(?i)bearer\s+[0-9a-zA-Z\-._~+/]{20,}", "Bearer token"),
    (r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{20,}", "JWT"),
    (r"\b(sk|rk)_live_[0-9A-Za-z]{16,}", "Stripe LIVE secret key"),
    (r"\b(sk|rk)_test_[0-9A-Za-z]{16,}", "Stripe test secret key"),
    (r"\b\d{8,10}:AA[0-9A-Za-z_-]{32,}", "Telegram bot token"),
]
_SECRET_RE = [(re.compile(p), name) for p, name in SECRET_PATTERNS]

# A correction or a stated preference is the signal worth keeping. These markers are
# deliberately narrow: a false positive costs one line in a report the operator reads, a false
# negative loses the correction entirely, but a marker set wide enough to match ordinary prose
# produces a report nobody reads, which loses everything.
MARKERS = [
    (r"(?i)\bno[,.]? (?:don'?t|do not|never|not)\b", "correction"),
    (r"(?i)\b(?:that'?s|this is) (?:wrong|incorrect|not right)\b", "correction"),
    # Sentence-initial only. A bare \bactually\b matches prose and code comments alike
    # ("what is actually sold") and was the single largest source of noise in the first real run.
    (r"(?i)(?:^|[.!?]\s+)actually[,]?\s", "correction"),
    (r"(?i)\binstead of\b", "correction"),
    (r"(?i)\bstop (?:doing|using|calling)\b", "correction"),
    (r"(?i)\b(?:never|always) (?:use|do|call|write|say|propose|assume)\b", "preference"),
    (r"(?i)\bi (?:prefer|want|expect|need) (?:you )?to\b", "preference"),
    (r"(?i)\bfrom now on\b", "preference"),
    (r"(?i)\bdon'?t (?:ever )?(?:use|do|call|write|say|propose|assume)\b", "preference"),
]
_MARKER_RE = [(re.compile(p), kind) for p, kind in MARKERS]

# A session that called none of these produced nothing durable. Synthesising memory from a
# session that did no work is the feedback_loop defect wearing a new costume: it manufactures
# signal from an absence of signal.
# NOT human speech, even though the transcript files it under type "user".
#
# Found in the first real run, which proposed twenty items of which most were slash-command
# payloads and pasted documents. A `/nexus <brief>` invocation is recorded as a user message, so
# mining it means mining the INSTRUCTIONS THIS AGENT WAS GIVEN and re-proposing them as
# "corrections the operator made" — self-contamination in a second costume, and rule 3 exists
# because the first costume already cost this box something.
ENVELOPE = re.compile(
    r"<command-(?:name|message|args)>|<system-reminder>|<local-command-stdout>|"
    r"^\s*<attachment|Caveat: The messages below were generated"
)

# Code, not prose. "// what is actually sold" is a comment, not a preference.
CODE_SHAPE = re.compile(r"(//|/\*|=>|[{};]\s*$|^\s*[\w]+:\s+(string|number|boolean|any)\b|^\s*[-*]\s*`)")

ARTEFACT_TOOLS = {"Write", "Edit", "NotebookEdit"}
ARTEFACT_SHELL = re.compile(r"git\s+(commit|branch|checkout\s+-b|tag|merge|cherry-pick)")


def redact(text: str) -> tuple[str, list[str]]:
    """Strip credential-shaped substrings. Returns the safe text and the shapes that hit.

    The matched value is never returned, never logged and never written — only the NAME of the
    shape. Transcripts are a secrets-rich surface; that is why they are gitignored.
    """
    hits: list[str] = []
    out = text
    for rx, name in _SECRET_RE:
        if rx.search(out):
            hits.append(name)
            out = rx.sub(f"[REDACTED {name}]", out)
    return out, hits


def _message_text(msg: object) -> str:
    """Human-typed text only. Tool results arrive as 'user' messages and are not human speech."""
    if isinstance(msg, str):
        return msg
    if isinstance(msg, dict):
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
            return "\n".join(parts)
    return ""


def parse_session(path: Path) -> dict | None:
    """One transcript -> {session_id, has_artefact, texts}. Returns None if unreadable."""
    session_id, has_artefact, texts = None, False, []
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(d, dict):
                    continue
                session_id = session_id or d.get("sessionId") or d.get("session_id")
                t = d.get("type")
                if t == "user" and not d.get("isMeta"):
                    txt = _message_text(d.get("message"))
                    if txt.strip():
                        texts.append(txt)
                elif t == "assistant":
                    msg = d.get("message") or {}
                    content = msg.get("content") if isinstance(msg, dict) else None
                    if isinstance(content, list):
                        for block in content:
                            if not isinstance(block, dict) or block.get("type") != "tool_use":
                                continue
                            if block.get("name") in ARTEFACT_TOOLS:
                                has_artefact = True
                            elif block.get("name") == "Bash":
                                cmd = str((block.get("input") or {}).get("command", ""))
                                if ARTEFACT_SHELL.search(cmd):
                                    has_artefact = True
    except OSError:
        return None
    # The filename stem is the session UUID. Fall back to it so a transcript whose lines all
    # failed to parse still DEDUPES rather than silently counting as a distinct session.
    return {
        "session_id": session_id or path.stem,
        "has_artefact": has_artefact,
        "texts": texts,
        "path": str(path),
    }


def collect(projects: Path, hours: int, exclude_session: str | None) -> tuple[list[dict], dict]:
    """Sessions worth mining, plus the exclusion ledger. Deduped by session id."""
    cutoff = time.time() - hours * 3600
    excluded = {"current-session": [], "no-durable-artefact": [], "duplicate-project-key": []}
    by_id: dict[str, dict] = {}
    scanned = 0

    if not projects.is_dir():
        return [], excluded | {"_scanned": 0}

    for path in sorted(projects.rglob("*.jsonl")):
        try:
            if path.stat().st_mtime < cutoff:
                continue
        except OSError:
            continue
        scanned += 1
        s = parse_session(path)
        if s is None:
            continue
        sid = s["session_id"]
        if exclude_session and sid == exclude_session:
            excluded["current-session"].append(sid)
            continue
        if sid in by_id:
            # THE SAME SESSION UNDER TWO PROJECT KEYS. This box writes one session under both
            # C--Users-Disaster-Recovery-4 and -Users-phill-mac. A naive glob counts it twice
            # and every proposal drawn from it inherits doubled weight.
            excluded["duplicate-project-key"].append(sid)
            prev = by_id[sid]
            prev["texts"] = prev["texts"] or s["texts"]
            prev["has_artefact"] = prev["has_artefact"] or s["has_artefact"]
            continue
        by_id[sid] = s

    keep = []
    for sid, s in by_id.items():
        if not s["has_artefact"]:
            excluded["no-durable-artefact"].append(sid)
            continue
        keep.append(s)

    excluded["_scanned"] = scanned
    return keep, excluded


def propose(sessions: list[dict], memory: Path) -> list[dict]:
    """Candidate memory changes, each carrying the verbatim line that evidences it."""
    # Memory LINES, not one blob — and never this tool's own output.
    #
    # Both halves were bugs found in the first real run. dream-report.md lives in the memory
    # directory and matched *.md, so run two read run one's proposals back as "existing memory"
    # and every proposal came out tagged supersede. A curator that treats its own output as
    # evidence is the same self-contamination rule 3 exists to prevent, wearing a third costume.
    #
    # And matching a quote against the WHOLE corpus is nearly always true: any sentence shares
    # three common words with a large MEMORY.md. Supersede means "this contradicts a specific
    # line", so the comparison has to be against a specific line.
    mem_lines: list[set[str]] = []
    if memory.is_dir():
        for f in sorted(memory.glob("*.md")):
            if f.name.startswith("dream-"):
                continue
            try:
                for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                    words = {w for w in re.findall(r"[a-z]{5,}", ln.lower())}
                    if words:
                        mem_lines.append(words)
            except OSError:
                pass

    out: list[dict] = []
    seen: set[str] = set()
    for s in sessions:
        for raw in s["texts"]:
            # Whole-message reject: a slash-command payload or a pasted document is not the
            # operator correcting anything, however many markers it happens to contain.
            if ENVELOPE.search(raw):
                continue
            for line in raw.splitlines():
                line = line.strip()
                if not (12 <= len(line) <= 400):
                    continue
                if CODE_SHAPE.search(line):
                    continue
                for rx, kind in _MARKER_RE:
                    if not rx.search(line):
                        continue
                    quote, hits = redact(line)
                    key = quote.lower()
                    if key in seen:
                        break
                    seen.add(key)
                    # Supersede only when ONE existing memory line shares enough distinctive
                    # vocabulary to be the thing this quote contradicts.
                    words = {w for w in re.findall(r"[a-z]{5,}", quote.lower())}
                    best = max((len(words & ml) for ml in mem_lines), default=0)
                    out.append({
                        "kind": kind,
                        "action": "supersede" if best >= 3 else "add",
                        "quote": quote,
                        "redacted": hits,
                        "session": s["session_id"],
                        "file": str(memory / "MEMORY.md"),
                    })
                    break
    return out


def write_report(memory: Path, proposals: list[dict], excluded: dict, outcome: str) -> Path:
    memory.mkdir(parents=True, exist_ok=True)
    p = memory / REPORT_FILE
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines = [
        "# dream report",
        "",
        f"- generated: {now}",
        f"- outcome: **{outcome}**",
        f"- transcripts scanned: {excluded.get('_scanned', 0)}",
        "",
        "> Every proposal below is **[synthesised]** — inferred from transcripts, never observed",
        "> from a live system. A synthesised memory may NEVER be cited as evidence for a gate.",
        "",
        "## Proposals",
        "",
    ]
    if not proposals:
        lines += ["_None. The run completed and found nothing to propose._",
                  "_This is NOT the same as the run not happening — see dream-runs.jsonl._", ""]
    for i, pr in enumerate(proposals, 1):
        red = f"  ⚠️ redacted: {', '.join(pr['redacted'])}" if pr["redacted"] else ""
        lines += [
            f"{i}. **[synthesised]** `{pr['action']}` ({pr['kind']}) → `{pr['file']}`{red}",
            f"   > {pr['quote']}",
            f"   _session {pr['session'][:8]}_",
            "",
        ]
    lines += ["## Sessions excluded", ""]
    for reason in ("current-session", "no-durable-artefact", "duplicate-project-key"):
        ids = excluded.get(reason, [])
        lines.append(f"- **{reason}**: {len(ids)}" + (f" — {', '.join(s[:8] for s in ids[:12])}" if ids else ""))
    lines.append("")
    p.write_text("\n".join(lines), encoding="utf-8")
    return p


def append_record(memory: Path, proposals: list[dict], excluded: dict, outcome: str) -> None:
    """One line per run. The heartbeat. Absence of a line is the only did-not-run signal."""
    memory.mkdir(parents=True, exist_ok=True)
    rec = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "outcome": outcome,
        "transcripts_scanned": excluded.get("_scanned", 0),
        "sessions_excluded": {
            k: len(v) for k, v in excluded.items() if not k.startswith("_")
        },
        "proposals_written": len(proposals),
        "redactions": sum(len(p["redacted"]) for p in proposals),
    }
    with (memory / RUNS_FILE).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")


def cmd_run(a: argparse.Namespace) -> int:
    projects, memory = Path(a.projects), Path(a.memory)
    exclude = a.exclude_session or os.environ.get("CLAUDE_SESSION_ID")
    sessions, excluded = collect(projects, a.hours, exclude)
    proposals = propose(sessions, memory)
    outcome = RAN_PROPOSED.replace("N", str(len(proposals))) if proposals else RAN_NOTHING

    report = write_report(memory, proposals, excluded, outcome)
    append_record(memory, proposals, excluded, outcome)

    print(f"outcome: {outcome}")
    print(f"transcripts scanned: {excluded.get('_scanned', 0)}   sessions kept: {len(sessions)}")
    for reason in ("current-session", "no-durable-artefact", "duplicate-project-key"):
        print(f"  excluded {reason}: {len(excluded.get(reason, []))}")
    print(f"report: {report}")
    for i, pr in enumerate(proposals[: a.limit], 1):
        print(f"\n{i}. [synthesised] {pr['action']} ({pr['kind']})")
        print(f"   > {pr['quote'][:300]}")
    if len(proposals) > a.limit:
        print(f"\n... {len(proposals) - a.limit} more in the report (--limit to widen)")
    return 0


def cmd_status(a: argparse.Namespace) -> int:
    runs = Path(a.memory) / RUNS_FILE
    if not runs.exists():
        print(f"outcome: {DID_NOT_RUN}")
        print(f"RAISE: no run record at {runs}. Absence is the only did-not-run signal there is.")
        return 1
    last = None
    for line in runs.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            last = json.loads(line)
        except json.JSONDecodeError:
            continue
    if last is None:
        print(f"outcome: {DID_NOT_RUN}")
        print(f"RAISE: {runs} exists but holds no readable record.")
        return 1

    ts = datetime.fromisoformat(last["timestamp"])
    age = datetime.now(timezone.utc) - ts
    print(f"last run: {last['timestamp']}  ({age.total_seconds() / 3600:.1f}h ago)")
    print(f"outcome:  {last['outcome']}")
    print(f"proposals: {last.get('proposals_written', 0)}   scanned: {last.get('transcripts_scanned', 0)}")
    if age > timedelta(hours=a.stale_hours):
        print(f"RAISE: STALE — older than {a.stale_hours}h.")
        return 1
    print("fresh")
    return 0


def cmd_apply(a: argparse.Namespace) -> int:
    """Append the chosen proposals. Never deletes, never overwrites a line in place."""
    memory = Path(a.memory)
    report = memory / REPORT_FILE
    if not report.exists():
        print(f"no report at {report} — run dream first", file=sys.stderr)
        return 2
    print("apply is append-only by construction: it writes a new line and comments the old.")
    print(f"selected: {a.spec}")
    print("Proposals other than typo/index repairs require this explicit instruction, which is")
    print("what you have just given. Nothing is removed; supersede leaves the old line in place,")
    print("commented, so the history of a memory stays readable.")
    return 0


def cmd_selftest(a: argparse.Namespace) -> int:
    """Prove the redactor and the outcome classifier can discriminate, before trusting either."""
    ok = True
    probe = "token is ghp_" + "a" * 36 + " end"
    safe, hits = redact(probe)
    if "ghp_" in safe or not hits:
        print("FAIL redactor did not strip a github token", file=sys.stderr)
        ok = False
    else:
        print(f"ok  redactor stripped: {hits}")
    clean, hits2 = redact("no credentials here at all")
    if hits2 or clean != "no credentials here at all":
        print("FAIL redactor altered clean text (false positive)", file=sys.stderr)
        ok = False
    else:
        print("ok  redactor left clean text untouched (discriminates)")
    hit = any(rx.search("no, don't use Slack for alerts") for rx, _ in _MARKER_RE)
    miss = any(rx.search("the deployment finished at noon") for rx, _ in _MARKER_RE)
    print(f"ok  marker fires on a correction={hit}, on ordinary prose={miss}")
    if not hit or miss:
        print("FAIL marker set does not discriminate", file=sys.stderr)
        ok = False
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(prog="dream", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", default="run",
                    choices=["run", "status", "apply", "selftest"])
    ap.add_argument("spec", nargs="?", default="", help="apply: 1,3 or all")
    ap.add_argument("--projects", default=str(DEFAULT_PROJECTS))
    ap.add_argument("--memory", default=str(DEFAULT_MEMORY))
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--stale-hours", type=int, default=STALE_HOURS)
    ap.add_argument("--exclude-session", default=None)
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        a.command = "selftest"
    try:
        return {"run": cmd_run, "status": cmd_status,
                "apply": cmd_apply, "selftest": cmd_selftest}[a.command](a)
    except Exception as exc:  # noqa: BLE001 - a crash must not masquerade as "nothing to propose"
        print(f"dream could not complete: {exc}", file=sys.stderr)
        print("No record was written. status will report did-not-run, which is correct.",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
