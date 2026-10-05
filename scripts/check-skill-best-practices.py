#!/usr/bin/env python3
"""Every owned skill meets Anthropic's skill authoring rules.

THE RULES. Anthropic's "Skill authoring best practices" (Agent Skills docs) set hard limits
and structure: a description that says what the skill does AND when to use it, in third
person, at most 1024 characters, no XML; a name without "claude" or "anthropic"; a SKILL.md
body under 500 lines; reference files linked directly from SKILL.md (one level deep); and a
contents list on any reference file over 100 lines. The house reading is in
skills/skill-authoring-standard/references/anthropic-best-practices.md.

SCOPE. Skills vendored from Pi-Dev-Ops (scripts/vendored-skills.txt) are fixed upstream and
re-vendored, so they are reported, not failed. Third-party skills (EXTERNAL) and vendored
corpora (library/, vendor/, assets/, templates/) are left as their upstream ships them.
Names in RESERVED_OK predate the rule and are referenced across the estate; the rule is
enforced by Anthropic only on upload, so they are recorded exceptions, not silent passes.

    python3 scripts/check-skill-best-practices.py
    python3 scripts/check-skill-best-practices.py --self-test   # prove each check can fail

Stdlib only.
"""
import re, sys, tempfile
from pathlib import Path
RESERVED_OK = {"claude", "claude-runtime", "claude-max-runtime", "sync-claude-sessions"}
EXTERNAL = {"swiftui-liquid-glass","swiftui-iphone-duo","impeccable","playwright-cli","archify","agent-browser","reticle-verify",
            "domain-modeling","grill-with-docs","grilling","prototype","setup-matt-pocock-skills","_gstack-command","deprecated","react-best-practices","skybridge"}
WHEN = re.compile(r"\b(use when|use whenever|use for|use if|use before|use after|use this|use it|use the moment|use as soon|invoke|triggers?|triggered (?:when|by|after)|when the user|when asked|when you|before any|before |after any)\b", re.I)
VENDORED = {"library", "vendor", "vendored", "node_modules", "third_party", "assets", "templates", "harness"}  # vendored corpora + output templates
def own_md(d):
    """Reference .md files the skill owns (vendored corpora are left as upstream ships them)."""
    return [p for p in d.rglob("*.md") if p.name != "SKILL.md" and not (set(p.relative_to(d).parts[:-1]) & VENDORED)]
LINK = re.compile(r"\]\(([^)#\s]+\.md)\)")
def fm_desc(fm):
    m = re.search(r"^description:\s*(.*?)(?=^[A-Za-z][\w-]*:|\Z)", fm, re.M | re.S)
    return re.sub(r"\s+", " ", m.group(1)).strip().strip('"').strip("'") if m else ""
def vendored_names(root):
    """Skills vendored from Pi-Dev-Ops: edited upstream, then re-vendored (scripts/vendored-skills.txt)."""
    f = Path(root).parent / "scripts" / "vendored-skills.txt"
    return {l.split()[1].split("/")[-1] for l in f.read_text().splitlines() if l.startswith("vendor ")} if f.exists() else set()
def audit(root):
    out = []; vend = vendored_names(root)
    for d in sorted(Path(root).iterdir()):
        f = d / "SKILL.md"
        if not d.is_dir() or d.is_symlink() or not f.exists(): continue
        ext = d.name in EXTERNAL or d.name.startswith(("gstack", "gs-"))
        upstream = d.name in vend
        t = f.read_text(errors="ignore")
        m = re.match(r"---\n(.*?)\n---\n?(.*)", t, re.S)
        fm, body = (m.group(1), m.group(2)) if m else ("", t)
        name = (re.search(r"^name:\s*['\"]?([^'\"\n]+)", fm, re.M) or [None, ""])[1].strip()
        desc = fm_desc(fm)
        user_only = bool(re.search(r"^disable-model-invocation:\s*true", fm, re.M))
        iss = []
        if not desc: iss.append("no-description")
        if len(desc) > 1024: iss.append("description-too-long")
        if re.search(r"<[A-Za-z/][^>]*>", desc): iss.append("xml-in-description")
        if re.match(r"(I |I'm|I can|You |You can|We )", desc): iss.append("not-third-person")
        if desc and not user_only and not WHEN.search(desc): iss.append("no-when-to-use")
        if re.search(r"anthropic|claude", name): iss.append("reserved-word-name")
        if body.count("\n") > 500: iss.append("body-over-500")
        root = d.resolve()  # links to other skills are separate skills, not nesting
        direct = {(d / l).resolve() for l in LINK.findall(body)}
        for l in direct:
            if l.is_file() and root in l.parents and any((l.parent / x).resolve() not in direct and (l.parent / x).is_file() and root in (l.parent / x).resolve().parents and (l.parent / x).resolve() != (d / 'SKILL.md').resolve()
                                   for x in LINK.findall(l.read_text(errors="ignore"))):
                iss.append("nested-reference"); break
        for p in own_md(d):
            if p.read_text(errors="ignore").count("\n") > 100 and not re.search(r"^#+\s*(contents|table of contents)", p.read_text(errors="ignore"), re.I | re.M):
                iss.append("long-ref-no-toc"); break
        out.append({"skill": d.name, "external": ext, "vendored": upstream, "user_only": user_only, "lines": body.count("\n"), "issues": iss})
    return out

def failures(root):
    out = []
    for x in audit(root):
        iss = [i for i in x["issues"] if not (i == "reserved-word-name" and x["skill"] in RESERVED_OK)]
        if iss and not x["external"] and not x["vendored"]:
            out.append(f"{x['skill']}: {', '.join(iss)}")
    return out

def self_test():
    with tempfile.TemporaryDirectory() as t:
        s = Path(t) / "skills"; s.mkdir()
        cases = {
            "no-when-to-use": ("a", "Formats tables."),
            "xml-in-description": ("b", "Formats <b>tables</b>. Use when asked."),
            "not-third-person": ("c", "I format tables. Use when asked."),
            "reserved-word-name": ("claude-x", "Formats tables. Use when asked."),
        }
        for _, (n, desc) in cases.items():
            (s / n).mkdir(); (s / n / "SKILL.md").write_text(f"---\nname: {n}\ndescription: {desc}\n---\n# {n}\n")
        (s / "d").mkdir(); (s / "d" / "SKILL.md").write_text("---\nname: d\ndescription: X. Use when asked.\n---\n" + "line\n" * 501)
        (s / "e" / "references").mkdir(parents=True)
        (s / "e" / "SKILL.md").write_text("---\nname: e\ndescription: X. Use when asked.\n---\nSee [a](references/a.md).\n")
        (s / "e" / "references" / "a.md").write_text("See [b](b.md).\n" + "line\n" * 101)
        (s / "e" / "references" / "b.md").write_text("b\n")
        got = "\n".join(failures(s))
        want = list(cases) + ["body-over-500", "nested-reference", "long-ref-no-toc"]
        missing = [w for w in want if w not in got]
        if missing: print("SELF-TEST FAILED, check cannot fire for:", missing); return 1
        print(f"self-test ok: all {len(want)} checks fire"); return 0

if __name__ == "__main__":
    if "--self-test" in sys.argv: sys.exit(self_test())
    root = Path(__file__).resolve().parent.parent / "skills"
    f = failures(root)
    print("\n".join(f) if f else "ok: every owned skill meets the authoring rules")
    sys.exit(1 if f else 0)
