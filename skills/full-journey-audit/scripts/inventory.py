#!/usr/bin/env python3
"""Inventory a web app repo: every page, API route, form, button, link, integration and placeholder.

Usage: inventory.py <repo_dir> [--out inventory.json]
Deterministic, read-only. Works on Next.js (app/ and pages/ routers) and plain React/Vite (src/**/*.tsx routes found by path).
Output rows feed matrix.py. Each row: id, kind, route, file, details.
"""
import json, os, re, sys
from pathlib import Path

SKIP = {"node_modules", ".next", ".git", "dist", "build", "coverage", ".turbo", ".vercel", "out"}
CODE = {".tsx", ".ts", ".jsx", ".js", ".mdx"}
PLACEHOLDER = re.compile(r"(\bTODO\b|\bFIXME\b|coming soon|lorem ipsum|not implemented|\bplaceholder\b(?!\s*[=:])|\bXXX\b)")
TEST_FILE = re.compile(r"(\.test\.|\.spec\.|__tests__|/tests?/|/e2e/|\.stories\.)")
INTEGRATIONS = {
    "stripe": r"\bstripe\b", "email": r"\b(resend|sendgrid|nodemailer|postmark|mailgun)\b",
    "supabase": r"supabase", "prisma": r"@prisma/client|prisma\.", "pdf": r"(pdfkit|@react-pdf|puppeteer|pdf-lib|jspdf)",
    "auth": r"(next-auth|@clerk|auth\(|getServerSession|supabase\.auth)", "webhook": r"webhook",
    "notifications": r"(push|twilio|notification)", "openai_anthropic": r"(anthropic|openai)",
}

def walk(root):
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP]
        for f in files:
            p = Path(d) / f
            if p.suffix in CODE:
                yield p

def route_of(rel):
    parts = list(rel.parts)
    for base in ("app", "pages"):
        if base in parts:
            parts = parts[parts.index(base) + 1:]
            break
    else:
        return None
    name = Path(parts[-1]).stem
    parts = parts[:-1] + ([] if name in ("page", "index", "route") else [name])
    parts = [p for p in parts if not (p.startswith("(") and p.endswith(")"))]  # route groups
    return "/" + "/".join(parts)

def main():
    if len(sys.argv) < 2:
        print(__doc__); sys.exit(2)
    root = Path(sys.argv[1]).resolve()
    out = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else None
    rows, pages, links, integ = [], set(), [], {}
    for p in walk(root):
        rel = p.relative_to(root)
        if TEST_FILE.search("/" + str(rel)):
            continue
        try:
            src = p.read_text(errors="ignore")
        except OSError:
            continue
        stem = p.stem
        r = route_of(rel)
        in_app = "app" in rel.parts or "pages" in rel.parts
        if in_app and stem in ("page", "index") or ("pages" in rel.parts and "api" not in rel.parts and stem not in ("_app", "_document")):
            if r is not None:
                pages.add(r); rows.append({"kind": "page", "route": r, "file": str(rel)})
        if in_app and (stem == "route" or "api" in rel.parts):
            methods = sorted(set(re.findall(r"export\s+(?:async\s+)?function\s+(GET|POST|PUT|PATCH|DELETE)", src))) or ["handler"]
            rows.append({"kind": "api", "route": r or str(rel), "file": str(rel), "details": ",".join(methods)})
        for m in re.finditer(r"<form\b|onSubmit=", src):
            rows.append({"kind": "form", "route": r or "", "file": str(rel), "details": f"line {src[:m.start()].count(chr(10))+1}"})
        nbtn = len(re.findall(r"<button\b|<Button\b", src))
        if nbtn:
            rows.append({"kind": "buttons", "route": r or "", "file": str(rel), "details": str(nbtn)})
        for m in re.finditer(r"(?:href|to|path|url|redirect|push|replace)\s*(?:=|:|\()\s*[\"'{`]+(/[^\"'`}#?\s]*)", src):
            if "${" in m.group(1) or m.group(1).endswith("$"):
                continue
            links.append((m.group(1).rstrip("/") or "/", str(rel)))
        if re.search(r"href=[\"']#[\"']", src):
            rows.append({"kind": "dead_link", "route": r or "", "file": str(rel), "details": 'href="#"'})
        for m in PLACEHOLDER.finditer(src):
            rows.append({"kind": "placeholder", "route": r or "", "file": str(rel), "details": f"line {src[:m.start()].count(chr(10))+1}: {m.group(0)}"})
        for name, pat in INTEGRATIONS.items():
            if re.search(pat, src, re.I):
                integ.setdefault(name, []).append(str(rel))
    targets = pages | {r["route"] for r in rows if r["kind"] == "api" and r["route"].startswith("/")}
    dyn = [re.sub(r"\[[^/]+\]", "[^/]+", p) for p in targets]
    for target, f in links:
        if (root / "public" / target.lstrip("/")).exists() or (root / "static" / target.lstrip("/")).exists():
            continue
        if not any(re.fullmatch(d, target) for d in dyn) and not target.startswith("/api"):
            rows.append({"kind": "orphan_link", "route": target, "file": f, "details": "links to a page that does not exist"})
    linked = {t for t, _ in links}
    for p in sorted(pages):
        if p not in linked and p != "/" and "[" not in p:
            rows.append({"kind": "unlinked_page", "route": p, "file": "", "details": "no link points here (orphaned?)"})
    for name, files in sorted(integ.items()):
        rows.append({"kind": "integration", "route": "", "file": files[0], "details": name, "files": len(files)})
    for i, r in enumerate(rows, 1):
        r["id"] = f"INV-{i:04d}"
    summary = {}
    for r in rows:
        summary[r["kind"]] = summary.get(r["kind"], 0) + 1
    result = {"repo": str(root), "summary": summary, "rows": rows}
    text = json.dumps(result, indent=1)
    if out:
        Path(out).write_text(text)
    print(json.dumps(summary))

if __name__ == "__main__":
    main()
