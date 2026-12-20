#!/usr/bin/env python3
"""Coverage matrix and sign-off gate for full-journey-audit.

Usage: matrix.py <matrix.json> [--md matrix.md]
Exit 0 only when every row is LIVE_AND_PROVEN or BLOCKED (external, with owner). Otherwise exit 1 and list what is open.

matrix.json = {"app": "...", "rows": [
  {"id": "J-01", "journey": "Sign up -> trial -> first report PDF", "roles": ["owner"],
   "claude":  {"result": "pass", "evidence": "evidence/J-01/claude.zip", "model": "claude-opus-5-5"},
   "cursor":  {"result": "pass", "evidence": "evidence/J-01/cursor.txt", "model": "grok-4.7-high"},
   "prod":    {"result": "pass", "evidence": "evidence/J-01/prod.png", "url": "https://..."},
   "viewports": ["desktop", "tablet", "mobile"], "linear": "RA-123",
   "blocked": {"reason": "", "owner": ""}, "disagreements": []}
]}
Rules (why): code existing, a build passing or a page loading proves nothing; a row counts only when two different model
families each ran it and it passed in production with evidence files that exist. One agent can never approve its own work.
"""
import json, sys
from pathlib import Path

VIEWPORTS = {"desktop", "tablet", "mobile"}

def family(model):
    m = (model or "").lower()
    for f in ("claude", "gpt", "codex", "grok", "gemini", "llama", "qwen", "deepseek", "mistral"):
        if f in m:
            return "openai" if f in ("gpt", "codex") else f
    return m or "unknown"

def status(row, base):
    b = row.get("blocked") or {}
    if b.get("reason") and b.get("owner"):
        return "BLOCKED", f"{b['reason']} (owner: {b['owner']})"
    why = []
    for k in ("claude", "cursor", "prod"):
        r = row.get(k) or {}
        if r.get("result") != "pass":
            why.append(f"{k} not pass ({r.get('result', 'missing')})")
        elif not r.get("evidence") or not (base / r["evidence"]).exists():
            why.append(f"{k} evidence file missing")
    ma, mb = (row.get("claude") or {}).get("model"), (row.get("cursor") or {}).get("model")
    for k, m in (("claude", ma), ("cursor", mb)):
        if not m or str(m).lower() in ("auto", "default", "unknown"):
            why.append(f"{k} model not named (auto can route to the builder's own family)")
    fa, fb = family(ma), family(mb)
    if ma and mb and fa == fb:
        why.append(f"self-approval: both checks by the same model family ({fa})")
    vp = set(row.get("viewports") or [])
    if not VIEWPORTS <= vp:
        why.append(f"viewports missing: {', '.join(sorted(VIEWPORTS - vp))}")
    if any(not d.get("resolved_by") for d in row.get("disagreements", [])):
        why.append("unresolved disagreement")
    if not row.get("linear"):
        why.append("no Linear ticket")
    return ("LIVE_AND_PROVEN", "") if not why else ("OPEN", "; ".join(why))

def main():
    if len(sys.argv) < 2:
        print(__doc__); sys.exit(2)
    p = Path(sys.argv[1]); base = p.parent
    data = json.loads(p.read_text())
    out, counts = [], {"LIVE_AND_PROVEN": 0, "BLOCKED": 0, "OPEN": 0}
    for row in data.get("rows", []):
        s, why = status(row, base)
        counts[s] += 1
        out.append((row.get("id", "?"), row.get("journey", ""), s, why))
    total = sum(counts.values())
    lines = [f"# Coverage matrix: {data.get('app', '?')}", "",
             f"**{counts['LIVE_AND_PROVEN']}/{total} LIVE AND PROVEN** | blocked {counts['BLOCKED']} | open {counts['OPEN']}", "",
             "| ID | Journey | Status | Why not proven |", "|---|---|---|---|"]
    lines += [f"| {i} | {j} | {s} | {w} |" for i, j, s, w in out]
    md = "\n".join(lines) + "\n"
    if "--md" in sys.argv:
        Path(sys.argv[sys.argv.index("--md") + 1]).write_text(md)
    print(md)
    ok = total > 0 and counts["OPEN"] == 0
    print("GATE:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)

if __name__ == "__main__":
    main()
