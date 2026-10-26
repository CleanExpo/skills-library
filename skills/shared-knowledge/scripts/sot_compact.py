#!/usr/bin/env python3
"""Move ops/lessons-staging.jsonl into the quarantine, and merge only founder-approved lessons into
SHARED-KNOWLEDGE.md (AUTO LESSONS block), dedupe, cap 40. Grok Bot 2026-10-26.

26/10/2026 (specialist-board spec AC-14): every staged lesson used to reach SHARED-KNOWLEDGE, which every
session on every machine reads at start. Now a lesson stays in lessons-quarantine.jsonl until an approval
Phill approves it from his own Terminal:
    sot_compact.py list            pending lessons, each with its id, source and outside-content marker
    sot_compact.py approve <id>    approve and merge (refused without a terminal: agents cannot approve)
The unattended launchd compact never promotes and never reads lessons-approvals.jsonl, which is an audit
log only: an event any same-user process can append must not be what the background job acts on (review
r1 P1). Residual: a same-user process can still write SHARED-KNOWLEDGE.md itself; closing that needs an OS
user boundary, which is founder-gated."""
import json, os, re, sys, time, fcntl, hashlib
OPS = os.environ.get("SOT_OPS", "/Volumes/Mini Mini 2T Storage/ops")
SK, ST = OPS + "/SHARED-KNOWLEDGE.md", OPS + "/lessons-staging.jsonl"
Q, APPROVALS = OPS + "/lessons-quarantine.jsonl", OPS + "/lessons-approvals.jsonl"
A, Z = "<!-- AUTO-LESSONS:START -->", "<!-- AUTO-LESSONS:END -->"; CAP = 40
def norm(s): return re.sub(r"[^a-z0-9 ]", "", s.lower()).strip()
def mounted():
    parts = OPS.split("/")
    return os.path.isdir(OPS) and (not OPS.startswith("/Volumes/") or os.path.ismount("/".join(parts[:3])))
def rows(path):
    if not os.path.isfile(path): return []
    out = []
    for l in open(path, encoding="utf-8"):
        try: r = json.loads(l)
        except ValueError: continue
        if isinstance(r, dict) and isinstance(r.get("lesson"), str): out.append(r)
    return out
def rows_any(path):
    if not os.path.isfile(path): return []
    out = []
    for l in open(path, encoding="utf-8"):
        try: r = json.loads(l)
        except ValueError: continue
        if isinstance(r, dict): out.append(r)
    return out
def locked():
    lk = open(OPS + "/.sot-compact.lock", "a"); fcntl.flock(lk, fcntl.LOCK_EX); return lk
def write_rows(path, rs):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        for r in rs: f.write(json.dumps(r) + "\n")
    os.replace(path + ".tmp", path)
def compact():
    if not mounted(): raise SystemExit(0)   # never create the ops tree on the internal disk
    lk = locked()
    q = rows(Q)
    if os.path.isfile(ST) and os.path.getsize(ST):
        # rename first, then read: an ingest waiting on the lock appends to a fresh staging file afterwards
        os.makedirs(OPS + "/.lessons-merged", exist_ok=True)
        moved = OPS + "/.lessons-merged/%s.jsonl" % time.strftime("%Y%m%d-%H%M%S")
        os.rename(ST, moved)
        known = {r.get("id") for r in q}
        for r in rows(moved):
            # whatever an old writer sent: no status means quarantined, no source means unverified
            r["status"] = "quarantined"
            r.setdefault("source", "unverified"); r.setdefault("read_external", ["unknown"])
            r.setdefault("id", hashlib.sha256(("%s|%s|%s|%s" % (r.get("ts"), r.get("machine"), r.get("tool"), r["lesson"])).encode()).hexdigest()[:16])
            if r["id"] not in known: q.append(r); known.add(r["id"])
    write_rows(Q, q)
    lk.close()
    print("pending", len(q))
def merge(q, ok):
    """Write the lessons whose id is in ok into the AUTO LESSONS block; return the rest of q. Caller holds the lock."""
    promote = [r for r in q if r.get("id") in ok]
    if promote:
        sk = open(SK, encoding="utf-8").read()
        if A not in sk: sk = sk.rstrip() + "\n\n## AUTO LESSONS (founder-approved lessons from every machine/agent, merged by sot_compact.py; newest first, max %d)\n%s\n%s\n" % (CAP, A, Z)
        pre, rest = sk.split(A, 1); body, post = rest.split(Z, 1)
        old = [l for l in body.strip().splitlines() if l.startswith("- ")]
        seen = set(norm(re.sub(r"^- \[[^\]]*\] ", "", l)) for l in old)
        seen |= set(norm(l) for l in pre.splitlines())
        add = []
        for r in promote:
            if r["lesson"].endswith("…"): continue
            k = norm(r["lesson"])
            if k and k not in seen: seen.add(k); add.append("- [%s %s/%s] %s" % (str(r.get("ts", ""))[:10], r.get("machine"), r.get("tool"), r["lesson"]))
        lines = (add[::-1] + old)[:CAP]
        open(SK + ".tmp", "w", encoding="utf-8").write(pre + A + "\n" + "\n".join(lines) + "\n" + Z + post); os.replace(SK + ".tmp", SK)
    print("promoted", len(promote))
    return [r for r in q if r.get("id") not in ok]
def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "list":
        for r in rows(Q):
            ext = r.get("read_external") or []
            print("%s  [%s %s/%s] source=%s%s\n    %s" % (r.get("id"), str(r.get("ts", ""))[:10], r.get("machine"), r.get("tool"), r.get("source"),
                  "  OUTSIDE CONTENT: " + ",".join(ext) if ext else "", r["lesson"]))
        return
    if mode == "approve":
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print("refused: approve only from Phill's own Terminal (no terminal attached)", file=sys.stderr); raise SystemExit(2)
        if not mounted(): print("refused: ops folder not mounted: %s" % OPS, file=sys.stderr); raise SystemExit(2)
        ids = sys.argv[2:]
        lk = locked()
        q = rows(Q)
        missing = [i for i in ids if i not in {r.get("id") for r in q}]
        if not ids or missing:
            lk.close(); print("refused: unknown id(s): %s" % (" ".join(missing) or "none given"), file=sys.stderr); raise SystemExit(2)
        write_rows(Q, merge(q, set(ids)))
        with open(APPROVALS, "a") as f:   # audit log only; nothing reads it to decide
            for i in ids: f.write(json.dumps({"id": i, "status": "approved", "by": "founder", "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}) + "\n")
        lk.close()
        return
    compact()
if __name__ == "__main__":
    main()
