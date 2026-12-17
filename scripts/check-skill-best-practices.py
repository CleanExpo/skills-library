#!/usr/bin/env python3
"""Every owned skill meets Anthropic's skill authoring rules.

THE RULES. Anthropic's "Skill authoring best practices" (Agent Skills docs) set hard limits
and structure: a description that says what the skill does AND when to use it, in third
person, at most 1024 characters, no XML; a name without "claude" or "anthropic"; a SKILL.md
body under 500 lines; reference files linked directly from SKILL.md (one level deep); and a
contents list on any reference file over 100 lines. The house reading is in
skills/skill-authoring-standard/references/anthropic-best-practices.md.

VALUES, NOT SPELLING. Frontmatter is parsed with a real YAML parser and every rule is checked
on the parsed value, never on the source text: a block scalar, a ` #` comment or trailing
whitespace changes what the agent is shown, so a regex over the raw line can pass a value the
rule forbids. Frontmatter that does not parse is itself a failure.

REFERENCES, AS AGENTS FOLLOW THEM. Markdown is read with a CommonMark parser (markdown-it-py),
not regexes: every link node, every reference definition and every path written in inline
code (`references/x.md`) counts, resolved relative to the file and to the skill folder; code
blocks do not. Links back to SKILL.md and links into other skills are
not nesting.

SCOPE. Skills vendored from Pi-Dev-Ops (scripts/vendored-skills.txt) are fixed upstream and
re-vendored, so they are reported, not failed. Third-party skills (EXTERNAL) and vendored
corpora (library/, vendor/, assets/, templates/, harness/) are left as their upstream ships
them. Names in RESERVED_OK predate the rule and are referenced across the estate; the rule is
enforced by Anthropic only on upload, so they are recorded exceptions for that one rule only.

    python3 scripts/check-skill-best-practices.py
    python3 scripts/check-skill-best-practices.py --self-test   # prove each check can fail

Needs PyYAML and markdown-it-py (estate-checks.yml installs the pinned versions).
"""
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skill_scan

import yaml
from markdown_it import MarkdownIt
from urllib.parse import unquote

RESERVED_OK = {"claude", "claude-runtime", "claude-max-runtime", "sync-claude-sessions"}
EXTERNAL = {"swiftui-liquid-glass", "swiftui-iphone-duo", "impeccable", "playwright-cli", "archify",
            "agent-browser", "reticle-verify", "domain-modeling", "grill-with-docs", "grilling",
            "prototype", "setup-matt-pocock-skills", "_gstack-command", "deprecated",
            "react-best-practices", "skybridge", "gemini-api-dev", "gemini-live-api-dev"}
VENDORED_DIRS = {"library", "vendor", "vendored", "node_modules", "third_party", "assets",
                 "templates", "harness"}
WHEN = re.compile(r"\b(use when|use whenever|use for|use if|use before|use after|use this|use it|"
                  r"use the moment|use as soon|invoke|triggers?|triggered (?:when|by|after)|"
                  r"when the user|when asked|when you|before any|before |after any)\b", re.I)
# First or second person at the start of ANY sentence, not only the first one.
FIRST_PERSON = re.compile(r"(?:^|[.!?;]\s+)(?:I|I'm|I've|I'll|I'd|We|We're|We've|We'll|You|You're|"
                          r"You've|You'll|My|Our|Your)\b")
XML = re.compile(r"<[A-Za-z/][^>]*>")
# Inline-code paths (`references/x.md`) are references too: agents follow them.
# File names may contain spaces (including non-breaking ones), so the whole span is the path.
CODE_PATH = re.compile(r"^\s*(\S.*?\.md)(?:#\S*)?\s*$", re.I)
MD = MarkdownIt("commonmark")
FM = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)


def frontmatter(text):
    """-> (parsed dict | None, body, error)."""
    m = FM.match(text)
    if not m:
        return None, text, "no frontmatter block"
    try:
        data = yaml.safe_load(m.group(1).replace("\r", ""))
    except yaml.YAMLError as exc:
        return None, text[m.end():], f"invalid YAML: {str(exc).splitlines()[0]}"
    if not isinstance(data, dict):
        return None, text[m.end():], "frontmatter is not a mapping"
    return data, text[m.end():], None


# A spec.md is a design spec, not a reference file: the pr-release-gate refuses any branch that
# edits one without a Senior Engineer-signed engineering.md beside it (engineering-requirements).
# The contents-list rule is therefore not applied to it; add one when the spec is next reviewed.
SPEC_FILES = {"spec.md"}


def own_md(d):
    """Reference .md files the skill owns (vendored corpora are left as upstream ships them)."""
    return [p for p in d.rglob("*.md")
            if p.name != "SKILL.md" and p.name not in SPEC_FILES
            and not (set(p.relative_to(d).parts[:-1]) & VENDORED_DIRS)]


def _local_md(dest):
    """A link destination -> local .md path, or None (URLs, anchors, other file types)."""
    d = unquote(dest.split("#", 1)[0]).strip()
    if not d or re.match(r"[a-z][a-z0-9+.-]*:", d, re.I) or not d.lower().endswith(".md"):
        return None
    return d


def _targets(text):
    """Every destination an agent would follow, read with a CommonMark parser: link nodes
    (inline, reference-style, autolinks; escapes, entities, nested parentheses, container
    blocks all handled by the parser), every reference definition, and inline-code paths.
    Fenced and indented code blocks are code, not links, so they contribute nothing."""
    env = {}
    tokens = MD.parse(text, env)
    out = [ref.get("href", "") for ref in (env.get("references") or {}).values()]
    stack = list(tokens)
    while stack:
        tok = stack.pop()
        if tok.type == "link_open":
            out.append(tok.attrGet("href") or "")
        elif tok.type == "code_inline":
            m = CODE_PATH.match(tok.content)
            if m:
                out.append(m.group(1))
        stack.extend(tok.children or [])
    return [x for x in map(_local_md, out) if x]


def refs(text, src, skill):
    """In-skill .md files that `text` (the content of file `src`) points to."""
    root = skill.resolve(); out = set()
    for target in _targets(text):
        for base in (src.parent, skill):
            p = (base / target).resolve()
            if p.is_file() and root in p.parents and p != (skill / "SKILL.md").resolve():
                out.add(p); break
    return out


def vendored_names(root):
    f = Path(root).parent / "scripts" / "vendored-skills.txt"
    if not f.exists():
        return set()
    return {l.split()[1].split("/")[-1] for l in f.read_text().splitlines() if l.startswith("vendor ")}


def scan_root(root):
    manifest = Path(root).parent / "scripts" / "vendored-skills.txt"
    return skill_scan.scan_top(Path(root), skill_scan.declared_links(manifest))


def audit(root, scan=None):
    out = []; vend = vendored_names(root)
    scan = scan or scan_root(root)
    for d in scan.dirs:
        f = d / "SKILL.md"
        if not f.exists():
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        data, body, err = frontmatter(text)
        iss = []
        if err:
            iss.append(f"frontmatter-{err}")
            data = {}
        desc = data.get("description")
        name = str(data.get("name") or "")
        user_only = data.get("disable-model-invocation") is True
        if not isinstance(desc, str) or not desc.strip():
            if not err:
                iss.append("no-description")
            desc = ""
        if len(desc) > 1024: iss.append("description-too-long")
        if XML.search(desc): iss.append("xml-in-description")
        if FIRST_PERSON.search(desc.strip()): iss.append("not-third-person")
        if desc.strip() and not user_only and not WHEN.search(desc): iss.append("no-when-to-use")
        if re.search(r"anthropic|claude", name): iss.append("reserved-word-name")
        if len(name) > 64: iss.append("name-too-long")
        if body.count("\n") > 500: iss.append("body-over-500")
        direct = refs(body, f, d)
        for p in sorted(direct):
            if refs(p.read_text(encoding="utf-8", errors="replace"), p, d) - direct:
                iss.append("nested-reference"); break
        for p in own_md(d):
            t = p.read_text(encoding="utf-8", errors="replace")
            if t.count("\n") > 100 and not re.search(r"^#+\s*(contents|table of contents)", t, re.I | re.M):
                iss.append("long-ref-no-toc"); break
        ext = d.name in EXTERNAL or d.name.startswith(("gstack", "gs-"))
        out.append({"skill": d.name, "external": ext, "vendored": d.name in vend, "issues": iss})
    return out


def failures(root, scan=None):
    out = []
    scan = scan or scan_root(root)
    for x in audit(root, scan):
        iss = [i for i in x["issues"] if not (i == "reserved-word-name" and x["skill"] in RESERVED_OK)]
        if iss and not x["external"] and not x["vendored"]:
            out.append(f"{x['skill']}: {', '.join(iss)}")
    return out + scan.problems()


def self_test():
    ok_desc = "Formats tables. Use when asked."
    cases = {  # skill name -> (SKILL.md text, issue that must fire)
        "a": (f"---\nname: a\ndescription: Formats tables.\n---\n# a\n", "no-when-to-use"),
        "b": (f"---\nname: b\ndescription: Formats <b>tables</b>. Use when asked.\n---\n", "xml-in-description"),
        "c": (f"---\nname: c\ndescription: I format tables. Use when asked.\n---\n", "not-third-person"),
        "claude-x": (f"---\nname: claude-x\ndescription: {ok_desc}\n---\n", "reserved-word-name"),
        "d": (f"---\nname: d\ndescription: {ok_desc}\n---\n" + "line\n" * 501, "body-over-500"),
        # values, not spelling (reviewer P1 on 91d59c53)
        "blk": ("---\nname: blk\ndescription: >\n  I format tables. Use when asked.\n---\n", "not-third-person"),
        "cmt": ("---\nname: cmt\ndescription: Formats tables. # Use when asked.\n---\n", "no-when-to-use"),
        "long": ('---\nname: long\ndescription: "' + ok_desc + " " * 1030 + '"\n---\n', "description-too-long"),
        "mid": (f"---\nname: mid\ndescription: Formats tables. I can also format CSV. Use when asked.\n---\n",
                "not-third-person"),
        "midf": ("---\nname: midf\ndescription: >\n  Formats tables.\n  You can also format CSV. Use when asked.\n---\n",
                 "not-third-person"),
        "bad": ("---\nname: bad\ndescription: Plan: then build. Use when asked.\n---\n", "frontmatter-invalid YAML"),
    }
    nested = {  # reference syntaxes agents follow (reviewer P1 on 91d59c53)
        "e": ("See [a](references/a.md).\n", "See [b](b.md).\n"),
        "frag": ("See [a](references/a.md#intro).\n", "See [b](b.md#body).\n"),
        "code": ("Read `references/a.md`.\n", "Then read `references/b.md`.\n"),
        "title": ("See [a](references/a.md).\n", 'See [b](b.md "Details").\n'),
        "refnl": ("See [a](references/a.md).\n", "See [b][x].\n\n[x]:\n  b.md\n"),
        "angle": ("See [a](references/a.md).\n", "See [b](<b space.md>).\n"),
        "pct": ("See [a](references/a.md).\n", "See [b](b%20space.md).\n"),
        "paren": ("See [a](references/a.md).\n", "See [b](b(v2).md).\n"),
        "esc": ("See [a](references/a.md).\n", "See [b](b\\.md).\n"),
        "ent": ("See [a](references/a.md).\n", "See [b](b&#46;md).\n"),
        "codesp": ("See [a](references/a.md).\n", "Read `b space.md`.\n"),
        "codesp2": ("Read `references/a space.md`.\n", "See [b](b.md).\n"),
        "nbsp": ("See [a](references/a.md).\n", "Read `b\u00a0nb.md`.\n"),
        "defonly": ("See [a](references/a.md).\n", "Details live in b.\n\n[unused]: b.md\n"),
        "quote": ("See [a](references/a.md).\n", "> [b][q]\n>\n> [q]: b.md\n"),
        "fence": ("See [a](references/a.md).\n\n```\n[b](references/b.md)\n```\n", "See [b](b.md).\n"),
        "refdef": ("See [a][detail].\n\n[detail]: references/a.md\n", "See [b][x].\n\n[x]: b.md\n"),
    }
    with tempfile.TemporaryDirectory() as t:
        s = Path(t) / "skills"; s.mkdir()
        for n, (text, _) in cases.items():
            (s / n).mkdir(); (s / n / "SKILL.md").write_text(text, encoding="utf-8")
        for n, (top, inner) in nested.items():
            (s / n / "references").mkdir(parents=True)
            (s / n / "SKILL.md").write_text(f"---\nname: {n}\ndescription: {ok_desc}\n---\n{top}", encoding="utf-8")
            (s / n / "references" / "a.md").write_text(inner, encoding="utf-8")
            (s / n / "references" / "b.md").write_text("b\n")
            (s / n / "references" / "b space.md").write_text("b\n")
            (s / n / "references" / "b(v2).md").write_text("b\n")
            (s / n / "references" / "b\u00a0nb.md").write_text("b\n")
            (s / n / "references" / "a space.md").write_text(inner, encoding="utf-8")
        (s / "toc" / "references").mkdir(parents=True)
        (s / "toc" / "SKILL.md").write_text(f"---\nname: toc\ndescription: {ok_desc}\n---\n[a](references/a.md)\n")
        (s / "toc" / "references" / "a.md").write_text("line\n" * 101)
        (s / "clean" / "references").mkdir(parents=True)
        (s / "clean" / "SKILL.md").write_text(
            f"---\nname: clean\ndescription: Formats tables. Use when the user asks you to.\n---\n"
            f"[a](references/a.md \"A\") [b][bee]\n\n[bee]: references/b.md#x\n")
        (s / "clean" / "references" / "a.md").write_text("Back to [skill](../SKILL.md); see `references/b.md`.\n")
        (s / "clean" / "references" / "b.md").write_text("b\n")
        (s / "clean" / "references" / "c d.md").write_text("c\n")
        (s / "clean" / "spec.md").write_text("# spec\n" + "line\n" * 150)
        (s / "clean" / "references" / "e f.md").write_text("Back to `references/c d.md`.\n")
        (s / "clean" / "SKILL.md").write_text((s / "clean" / "SKILL.md").read_text() + "[c](<references/c d.md>) [web](https://x.test/a.md) `references/e f.md`\n")
        got = {line.split(":", 1)[0]: line.split(": ", 1)[1] for line in failures(s)}
        want = {n: issue for n, (_, issue) in cases.items()}
        want.update({n: "nested-reference" for n in nested}); want["toc"] = "long-ref-no-toc"
        missed = [f"{n} ({i})" for n, i in want.items() if i not in got.get(n, "")]
        if "clean" in got:
            missed.append(f"clean skill flagged: {got['clean']}")
        if missed:
            print("SELF-TEST FAILED:", "; ".join(missed)); return 1
        if skill_scan.self_test():
            return 1
        # The checker, not only the helper, must go on past a faulting entry (leg C).
        with tempfile.TemporaryDirectory() as t2:
            s2 = Path(t2) / "skills"; s2.mkdir()
            (s2 / "aaa-link").mkdir()
            (s2 / "zzz-bad").mkdir()
            (s2 / "zzz-bad" / "SKILL.md").write_text(
                "---\nname: zzz-bad\ndescription: Formats tables.\n---\n")
            denied = PermissionError(13, "Access is denied", None, 5)
            def isdir_fault(p):
                if Path(p).name == "aaa-link":
                    raise denied
                return skill_scan._is_dir(p)
            scan = skill_scan.scan_top(s2, {"aaa-link"}, islink=lambda p: Path(p).name == "aaa-link",
                                       isdir=isdir_fault)
            got2 = failures(s2, scan)
            if not any(line.startswith("zzz-bad: ") and "no-when-to-use" in line for line in got2):
                print("SELF-TEST FAILED: a fault on one entry stopped the scan; the violation after it was lost")
                return 1
            if len(scan.skipped) != 1 or scan.summary() != "checked=1 skipped=1 failed=0":
                print(f"SELF-TEST FAILED: skip accounting wrong: {scan.summary()}"); return 1
        print(f"self-test ok: all {len(want)} planted violations fire and the clean skill passes"); return 0


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(self_test())
    root = Path(__file__).resolve().parent.parent / "skills"
    scan = scan_root(root)
    f = failures(root, scan)
    for line in scan.skipped:
        print(line)
    print("\n".join(f) if f else "ok: every owned skill meets the authoring rules")
    print(scan.summary())
    sys.exit(1 if f else 0)
