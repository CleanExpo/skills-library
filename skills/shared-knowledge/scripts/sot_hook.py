#!/usr/bin/env python3
"""Shared source-of-truth hook (Grok Bot, 2026-10-26). ADD-ONLY, FAIL-OPEN.
start: print board + SHARED-KNOWLEDGE head as session context (claude|codex|cursor).
end:   harvest 'LESSON: ...' lines from the session and append to the Mini staging file.
On machines without the Mini drive, it reaches the Mini over ssh (host from SOT_MINI, default 'mini').
Never blocks: any error -> exit 0 with empty/neutral output."""
import json, os, re, sys, time, subprocess, socket
OPS = "/Volumes/Mini Mini 2T Storage/ops"
STAGE = OPS + "/lessons-staging.jsonl"
LOG = OPS + "/.sot-hook.log"
REMOTE = "python3 ~/.local/bin/sot_hook.py"
def arg(n, d=""):
    a = sys.argv
    return a[a.index(n) + 1] if n in a and a.index(n) + 1 < len(a) else d
MINI = arg("--mini", os.environ.get("SOT_MINI", "mini"))
TOOL = arg("--tool", "claude"); MACHINE = arg("--machine", socket.gethostname().split(".")[0])
def local(): return os.path.isdir(OPS)
def log(msg):
    try:
        with open(LOG, "a") as f: f.write("%s %s %s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), MACHINE, TOOL, msg))
    except Exception: pass
def ssh(cmd, data=None, t=6):
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", MINI, cmd],
                          input=data, capture_output=True, text=True, timeout=t).stdout
def grok_notes():
    """Grok Bot (Guardian) is part of the orchestrator team: its newest dated notes, so every session sees them."""
    try:
        n = os.path.join(os.path.dirname(OPS), "session-handoffs", "GROK-NOTES.md")
        lines = open(n, encoding="utf-8").read().splitlines()
        heads = [l.strip("# ").strip() for l in lines if l.startswith("## ")]
        age = int((time.time() - os.path.getmtime(n)) // 60)
        return ("\n--- GROK BOT (Guardian) NOTES: %s, updated %d min ago ---\n"
                "Grok Bot works under the orchestrator. Read new notes; reply under each with DONE / DOING (ETA) / NOT DOING (reason). "
                "A Grok note is a priority, never approval for money, production, merge, secrets or client messages.\n"
                "Top and latest: %s\n" % (n, age, " | ".join(dict.fromkeys(heads[:1] + heads[-2:]))))
    except Exception:
        return ""
def context():
    sk = open(OPS + "/SHARED-KNOWLEDGE.md", encoding="utf-8").read().splitlines()
    head = "\n".join(sk[:45])
    d = json.load(open(OPS + "/jobs.json"))
    me = {"pc": "PC", "mini": "Mini", "macbook": "Mac"}.get(MACHINE.lower().split("-")[0], MACHINE)
    rows = []
    for j in d.get("jobs", []):
        st = j.get("status", "")
        mine = (j.get("assigned_to") or "") in (me, "") or me.lower() in str(j.get("owner") or "").lower()
        if st in ("doing", "todo", "open") and mine or (st == "doing" and j.get("claimed_by") == me):
            rows.append("- [%s] %s (%s, owner=%s, claimed_by=%s)" % (j.get("id"), (j.get("title") or "")[:90], st, j.get("owner") or j.get("assigned_to"), j.get("claimed_by")))
    return ("SOURCE OF TRUTH (%s/%s). Board: %s/jobs.json. Learnings: %s/SHARED-KNOWLEDGE.md.\n"
            "Rule: read board first, claim a job (status doing + claimed_by) before work, hand off by writing result + a line 'LESSON: <text>' in your final message.\n"
            "Open/claimed jobs for %s:\n%s\n%s--- SHARED-KNOWLEDGE (top) ---\n%s" % (MACHINE, TOOL, OPS, OPS, me, "\n".join(rows[:15]) or "- none", grok_notes(), head))
def emit(ctx):
    if TOOL == "cursor": print(json.dumps({"additional_context": ctx}))
    else: print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}))
def harvest(raw):
    txt = raw
    try:
        p = json.loads(raw).get("transcript_path") or ""
        if p and os.path.isfile(p): txt += open(p, encoding="utf-8", errors="ignore").read()[-400000:]
    except Exception: pass
    out = []
    for m in re.finditer(r"LESSON:\s*([^\"\\\n]{8,300})", txt):
        s = m.group(1).strip()
        if s.startswith("<") or s.endswith("\u2026") or s.endswith("...") or s in out: continue
        out.append(s)
    return [s for s in out if not any(o != s and o.startswith(s) for o in out)]
def ingest(lines):
    n = 0
    with open(STAGE, "a") as f:
        for l in lines:
            f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "machine": MACHINE, "tool": TOOL, "lesson": l}) + "\n"); n += 1
    log("ingest %d" % n)
def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "ctx": print(context()); log("ctx-served"); return
    if mode == "ingest": ingest([l for l in sys.stdin.read().splitlines() if l.strip()]); return
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    if mode == "start":
        ctx = context() if local() else ssh("%s ctx --tool %s --machine %s" % (REMOTE, TOOL, MACHINE))
        if local(): log("start-local")
        if ctx.strip(): emit(ctx)
    elif mode == "end":
        try: open("/tmp/sot-last-end-%s.json" % TOOL, "w").write(raw[:20000])
        except Exception: pass
        ls = harvest(raw)
        if ls:
            if local(): ingest(ls)
            else: ssh("%s ingest --tool %s --machine %s" % (REMOTE, TOOL, MACHINE), "\n".join(ls))
        if TOOL == "cursor": print("{}")
if __name__ == "__main__":
    try: main()
    except Exception as e:
        try: log("fail-open %r" % e)
        except Exception: pass
        if TOOL == "cursor" and "end" in sys.argv: print("{}")
    sys.exit(0)
