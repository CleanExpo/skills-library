#!/usr/bin/env python3
"""Inventory a web app repo so no page, API, form or integration is missed by the audit.

Deterministic and read-only. Finds Next.js app-router and pages-router apps anywhere in
the repo (monorepos included), then lists every page route, API route with its methods,
forms and server actions, integrations by import, user roles, and leads for
placeholders and orphaned pages. Every heuristic finding is a LEAD, not a verdict:
the audit's job is to confirm or kill it in a real browser.

Usage:
  discover.py <repo_root> [--out docs/journeys/inventory.json]
  discover.py --self-test
Exit codes: 0 ok, 1 no app found (a repo with no app is not "fully covered"), 2 bad input.
"""
from __future__ import annotations
import argparse, json, os, re, sys, tempfile
from pathlib import Path

CODE = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".mdx"}
SKIP = {"node_modules", ".next", ".git", "dist", "build", "coverage", ".turbo", "out", ".vercel", "playwright-report", "test-results"}
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
INTEGRATIONS = {
    "stripe": r"from ['\"]stripe['\"]|@stripe/",
    "email": r"from ['\"](resend|nodemailer|@sendgrid/mail|postmark|mailtrap|@react-email/)",
    "sms_voice": r"from ['\"](twilio|elevenlabs|@elevenlabs/)",
    "supabase": r"from ['\"]@supabase/",
    "prisma": r"from ['\"]@prisma/client['\"]|from ['\"].*/prisma['\"]",
    "ai_llm": r"from ['\"](openai|@anthropic-ai/sdk|@ai-sdk/|ai['\"])",
    "pdf": r"from ['\"](pdfkit|@react-pdf/|puppeteer|pdf-lib|jspdf)",
    "analytics": r"from ['\"](posthog-js|posthog-node|@vercel/analytics|mixpanel)",
    "monitoring": r"from ['\"]@sentry/",
    "accounting": r"xero|myob",
    "auth": r"from ['\"](next-auth|@auth/|@clerk/|@supabase/auth-helpers|@supabase/ssr)",
    "queue_cron": r"from ['\"](inngest|bullmq|@upstash/qstash|trigger\.dev)",
    "storage": r"from ['\"](@vercel/blob|@aws-sdk/client-s3|uploadthing)",
}
PLACEHOLDER = re.compile(r"coming soon|lorem ipsum|\bTODO\b|\bFIXME\b|not (yet )?implemented|href=[\"']#[\"']|onClick=\{\s*\(\)\s*=>\s*\{\s*\}\s*\}|placeholder (data|content|text)\b", re.I)

def walk(root: Path):
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP and not x.startswith(".")]
        for f in files:
            p = Path(d) / f
            if p.suffix in CODE or f in ("schema.prisma", "package.json"):
                yield p

def read(p: Path) -> str:
    try:
        return p.read_text(errors="ignore")
    except OSError:
        return ""

def route_from(parts: list[str]) -> str:
    out = []
    for s in parts:
        if s.startswith("(") and s.endswith(")"):  # route group
            continue
        if s.startswith("@"):  # parallel slot
            continue
        if s.startswith("_"):  # private folder
            return ""
        out.append(s)
    return "/" + "/".join(out) if out else "/"

def find_apps(root: Path) -> list[Path]:
    apps = []
    for pj in root.rglob("package.json"):
        if any(x in SKIP for x in pj.parts):
            continue
        t = read(pj)
        if '"next"' in t:
            apps.append(pj.parent)
    return sorted(set(apps)) or ([root] if (root / "app").is_dir() or (root / "pages").is_dir() else [])

def inventory_app(app: Path, repo: Path) -> dict:
    pages, apis, forms, placeholders, files_text = [], [], [], [], {}
    roles: set[str] = set()
    role_enums: dict[str, list[str]] = {}
    integ: dict[str, list[str]] = {k: [] for k in INTEGRATIONS}
    bases = [b for b in (app / "app", app / "src" / "app") if b.is_dir()]
    pbases = [b for b in (app / "pages", app / "src" / "pages") if b.is_dir()]
    for p in walk(app):
        rel = str(p.relative_to(repo))
        t = read(p)
        files_text[rel] = t
        for k, rx in INTEGRATIONS.items():
            if re.search(rx, t, re.I if k == "accounting" else 0) and len(integ[k]) < 40:
                integ[k].append(rel)
        if p.name == "schema.prisma":
            for m in re.finditer(r"enum\s+(\w*Role\w*)\s*\{([^}]*)\}", t):
                vals = []
                for line in m.group(2).splitlines():
                    line = line.split("//", 1)[0].strip()   # comments are not roles
                    v = re.match(r"([A-Za-z][A-Za-z0-9_]*)\b", line)
                    if v and not line.startswith("@"):
                        vals.append(v.group(1))
                role_enums[m.group(1)] = vals
        for m in re.finditer(r"role\s*===?\s*['\"]([A-Za-z_]+)['\"]", t):
            roles.add(m.group(1))
        n_form = len(re.findall(r"<form\b|<Form\b", t)); n_submit = len(re.findall(r"onSubmit=", t))
        n_action = 1 if re.search(r"^['\"]use server['\"]", t, re.M) else 0
        if n_form or n_submit or n_action:
            forms.append({"file": rel, "forms": n_form, "onSubmit": n_submit, "server_actions": n_action})
        for i, line in enumerate(t.splitlines(), 1):
            if PLACEHOLDER.search(line) and len(placeholders) < 400:
                placeholders.append({"file": rel, "line": i, "text": line.strip()[:140]})
    for b in bases:
        for p in b.rglob("*"):
            if any(x in SKIP for x in p.parts) or p.suffix not in CODE:
                continue
            parts = list(p.relative_to(b).parts[:-1])
            r = route_from(parts)
            if not r:
                continue
            rel = str(p.relative_to(repo))
            if p.stem == "page":
                t = files_text.get(rel, read(p))
                pages.append({"route": r, "file": rel, "buttons": len(re.findall(r"<button\b|<Button\b", t)), "dynamic": "[" in r})
            elif p.stem == "route":
                t = files_text.get(rel, read(p))
                ms = sorted(set(re.findall(r"export\s+(?:async\s+)?(?:function|const)\s+(" + "|".join(METHODS) + r")\b", t)))
                apis.append({"route": r, "file": rel, "methods": ms})
    for b in pbases:
        for p in b.rglob("*"):
            if any(x in SKIP for x in p.parts) or p.suffix not in CODE or p.stem.startswith("_"):
                continue
            parts = list(p.relative_to(b).with_suffix("").parts)
            if parts and parts[-1] == "index":
                parts = parts[:-1]
            r = route_from(parts)
            rel = str(p.relative_to(repo))
            (apis if parts[:1] == ["api"] else pages).append({"route": r, "file": rel, **({"methods": []} if parts[:1] == ["api"] else {"buttons": 0, "dynamic": "[" in r})})
    # orphan leads: a static page route no other file links to
    corpus = "\n".join(v for k, v in files_text.items())
    for pg in pages:
        r = pg["route"]
        if pg["dynamic"] or r == "/":
            pg["linked"] = True
            continue
        pat = re.compile(r"[\"'`]" + re.escape(r) + r"(?:[\"'`?#/])")
        own = files_text.get(pg["file"], "")
        hits = len(pat.findall(corpus)) - len(pat.findall(own))
        pg["linked"] = hits > 0
    return {
        "app": str(app.relative_to(repo)) or ".",
        "counts": {"pages": len(pages), "api_routes": len(apis), "form_files": len(forms),
                   "placeholder_leads": len(placeholders), "orphan_page_leads": sum(1 for p in pages if not p["linked"]),
                   "roles": len({v for vs in role_enums.values() for v in vs}), "integrations": sum(1 for v in integ.values() if v)},
        "roles": sorted({v for vs in role_enums.values() for v in vs}), "role_enums": role_enums, "role_check_leads": sorted(roles), "integrations": {k: v for k, v in integ.items() if v},
        "pages": sorted(pages, key=lambda x: x["route"]), "api_routes": sorted(apis, key=lambda x: x["route"]),
        "forms": forms, "placeholder_leads": placeholders,
    }

def run(repo: Path) -> dict:
    apps = find_apps(repo)
    return {"schema": "full-journey-audit/inventory/1", "repo": repo.name, "apps": [inventory_app(a, repo) for a in apps],
            "note": "Leads only. Every page, API and form here must appear in a journey or be marked out-of-scope with a reason."}

def self_test() -> int:
    ok = True
    with tempfile.TemporaryDirectory() as d:
        r = Path(d)
        (r / "package.json").write_text('{"dependencies":{"next":"16"}}')
        (r / "app/(marketing)/pricing").mkdir(parents=True)
        (r / "app/(marketing)/pricing/page.tsx").write_text("export default function P(){return <button onClick={() => {}}>Buy</button>}")
        (r / "app/orphan").mkdir(parents=True)
        (r / "app/orphan/page.tsx").write_text("export default function O(){return <p>Coming soon</p>}")
        (r / "app/page.tsx").write_text('import Link from "next/link"; export default ()=> <Link href="/pricing">x</Link>')
        (r / "prisma").mkdir()
        (r / "prisma/schema.prisma").write_text("enum Role {\n  ADMIN\n  CLIENT // alias (CLIENT) for owners\n  TECH @map(\"tech\")\n  @@map(\"roles\")\n}\n")
        (r / "app/api/checkout").mkdir(parents=True)
        (r / "app/api/checkout/route.ts").write_text("import Stripe from 'stripe'\nexport async function POST(){}\nexport const GET = ()=>{}")
        inv = run(r)["apps"][0]
        routes = {p["route"]: p for p in inv["pages"]}
        checks = [
            ("route group stripped", "/pricing" in routes),
            ("api methods read", inv["api_routes"][0]["methods"] == ["GET", "POST"]),
            ("stripe found", "stripe" in inv["integrations"]),
            ("linked page not orphan", routes["/pricing"]["linked"] is True),
            ("orphan caught (positive control)", routes["/orphan"]["linked"] is False),
            ("placeholder caught (positive control)", any("Coming soon" in x["text"] for x in inv["placeholder_leads"])),
            ("roles read without comment words", inv["roles"] == ["ADMIN", "CLIENT", "TECH"]),
            ("empty onClick caught", any("onClick" in x["text"] for x in inv["placeholder_leads"])),
        ]
        for name, good in checks:
            print(("PASS " if good else "FAIL ") + name)
            ok &= good
        empty = Path(d) / "empty"; empty.mkdir()
        good = run(empty)["apps"] == []
        print(("PASS " if good else "FAIL ") + "repo with no app finds none (so the CLI exits 1)"); ok &= good
    return 0 if ok else 1

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo", nargs="?"); ap.add_argument("--out"); ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.repo or not Path(a.repo).is_dir():
        ap.print_usage(sys.stderr); return 2
    inv = run(Path(a.repo).resolve())
    text = json.dumps(inv, indent=1)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True); Path(a.out).write_text(text + "\n")
    else:
        print(text)
    for app in inv["apps"]:
        print(f"{inv['repo']}/{app['app']}: {app['counts']}", file=sys.stderr)
    return 0 if inv["apps"] else 1

if __name__ == "__main__":
    sys.exit(main())
