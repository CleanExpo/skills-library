#!/usr/bin/env python3
"""A SKILL.md that names a file is making a promise. This checks the ones we can decide.

WHY, AND WHY THIS NAME. 132 skills were vendored in on 31/08/2026 from a sibling
checkout where they had only ever run on one machine. The obvious next question is "do
they run?" — and that question cannot be answered by reading markdown. This script is
deliberately NOT called check-skill-runnable: it never touches the machine a skill would
run on, so it must not claim a verdict about one.

What it can decide, and does:

  A. IN-TREE REFERENCES. A skill naming `scripts/foo.py` or `references/bar.md` is telling
     an agent to open that file. 20 such files do not exist. This is decidable with
     near-zero ambiguity because the prefix set is conventional skill layout.

  B. ESCAPING LINKS. A markdown link walking `../../` out of the skill directory to
     somewhere that does not exist. 16 of these, across 6 skills, and every one points at
     a Pi-Dev-Ops monorepo sibling — `remotion-studio/`, `app/server/`, `swarm/`, `seo/`.
     Symlinks were one way the monorepo assumption travelled into this repo; relative
     links were the other, and nothing measured them. This is `check-skill-portability`'s
     escapes_repo doctrine applied to a second surface.

  C. SUBSTRATE ROOTS. Every `~/`-rooted path, classified against scripts/skill-substrate.txt.
     An UNDECLARED root fails: that is a dependency nobody decided on.

What it deliberately does NOT decide, because it cannot:

  - "Does this skill need a path that is missing." There are ~1,700 path-shaped tokens in
    this corpus. `pi-seo-scanner` is 110 lines of pure doctrine with zero runtime
    dependencies and names nine filenames inside a FALSE-POSITIVE-PATTERNS TABLE. Telling
    a read from a write from an illustration requires reading the prose. A gate that fires
    on those is a gate someone mutes, and it takes the real findings with it.
  - "Does this skill need an API key." Extractable, but every skill that names one already
    documents graceful degradation. A missing key is a documented degradation, not a block.
  - Sibling-skill dispatch. 434 backtick tokens look like skill names and name no skill;
    the top of that list is `aria-label`, `prefers-reduced-motion` and `cta-primary`.
    Requiring a dispatch verb nearby cuts it to 19 at roughly 40% precision. Not gateable.
    It IS reported, because inside that noise `remotion-orchestrator` is named 18 times
    and was deleted in ccd5943.

    python3 scripts/check-skill-refs.py              # the gate
    python3 scripts/check-skill-refs.py --report     # the un-gateable signal, exit 0
    python3 scripts/check-skill-refs.py --self-test  # prove every check can fail

Stdlib only.
"""
from __future__ import annotations

import ntpath
import os
import posixpath
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skill_scan

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "scripts" / "skill-refs-manifest.txt"
SUBSTRATE = ROOT / "scripts" / "skill-substrate.txt"

# Conventional skill-layout directories. `lib/` is deliberately absent: two skills cite a
# `lib/...` path belonging to a DIFFERENT codebase in worked examples (adversarial-review
# quotes `lib/auth-secret.ts` from a review it performed elsewhere; ai-website-generate
# cites Synthex source under a Provenance heading). Adding `lib` costs two false positives
# and buys nothing.
CONV = ("scripts", "references", "assets", "install", "tests", "templates",
        "fixtures", "examples", "hooks", "schemas", "prompts")

REF_RX = re.compile(r"[`\"'(]((?:%s)/[A-Za-z0-9._/-]+\.[A-Za-z0-9]+)[`\"')]" % "|".join(CONV))
LINK_RX = re.compile(r"\]\(([^)\s]+)\)")
# Roots with spaces in them are real here — `~/2nd Brain` (the Obsidian vault) and
# `~/Fabel Prompt Engineer` — and they are written three ways: plain, `$HOME`-prefixed, and
# shell-escaped as `~/2nd\ Brain`. But a naive "<word> <word>" rule swallowed the next token
# of a shell command: `git -C ~/.claude log` produced a root called "~/.claude log", and
# `~/skills-library add` another.
#
# The rule that separates them: a space continues the root only when the following word is
# CAPITALISED. Directory names in this estate are capitalised; the shell verbs that follow a
# path — log, add, commit, status — are not. Controls for both directions are in self_test.
HOME_RX = re.compile(r"(?:~|\$HOME)/([A-Za-z0-9._-]+(?:(?:\\ | )[A-Z][A-Za-z0-9._-]*)*)")
# `~/...` appears in prose as an ellipsis, not a directory. A root that is only dots is
# never a real path.
DOTS_ONLY = re.compile(r"^\.+$")
DISPATCH_RX = re.compile(r"(dispatch|invoke|call|hands off to|delegate|route to|spawn)", re.I)
SKILLNAME_RX = re.compile(r"`([a-z][a-z0-9]*(?:-[a-z0-9]+){1,4})`")


class Finding:
    __slots__ = ("kind", "skill", "target", "note")

    def __init__(self, kind, skill, target, note=""):
        self.kind, self.skill, self.target, self.note = kind, skill, target, note

    def key(self):
        return f"{self.kind} {self.skill} {self.target}"

    def __repr__(self):
        return self.key() + (f"  ({self.note})" if self.note else "")


def scan_for(root: Path):
    """The one reading of skills/ every check-skill-* script shares (scripts/skill_scan.py)."""
    declared = skill_scan.declared_links(root / "scripts" / "vendored-skills.txt")
    return skill_scan.scan_top(root / "skills", declared)


def discover_skills(root: Path, scan=None) -> list[Path]:
    """Every directory under skills/ carrying a SKILL.md.

    Uses the filesystem rather than git so a skill added-but-not-committed is still seen —
    the moment a contributor is deciding, which is when the check is worth something.
    A link is never content-checked (declared ones are skipped by name, undeclared ones fail),
    which matches check-skill-best-practices and check-skill-fork.
    """
    scan = scan or scan_for(root)
    return sorted(p for p in scan.dirs if (p / "SKILL.md").exists())


def body_of(skill_dir: Path) -> str:
    return (skill_dir / "SKILL.md").read_text(encoding="utf-8", errors="replace")


def extract_refs(body: str) -> set[str]:
    return set(REF_RX.findall(body))


def resolve_ref(skill_dir: Path, root: Path, ref: str) -> bool:
    """Skill-relative first, then repo root.

    The dual root is real, not defensive: `session-handoff` and `resume-from-handoff` both
    name `scripts/handoff-loop.sh`, which lives at the repo root, not inside those skills.
    """
    return (skill_dir / ref).exists() or (root / ref).exists()


def escapes_repo(skill_rel: str, target: str) -> bool:
    """Does following `target` from this skill's directory leave the repository?

    Path arithmetic, never a stat — the same doctrine as
    check-skill-portability.escapes_repo, and for the same reason.

    Until 2026-09-23 the caller stat'd the resolved path with no bound at the repo root,
    so one link — `../../../../Synthex/...` in remotion-brand-codify — made the verdict a
    property of how deep the checkout sat on disk. From ~/ra-worktrees/<name> that
    arithmetic lands on $HOME, finds ~/Synthex, reports nothing, and the build then fails
    with FIXED BUT STILL DECLARED. From ~/.claude it lands on /Users, finds nothing, and
    the build passes. Same commit, same command, opposite verdicts.

    Whether a sibling repository happens to sit above THIS checkout is a fact about one
    laptop. It is not a fact about the commit, so it may not decide the verdict.

    Separators are normalised to `/` and the arithmetic uses posixpath, never os.path.
    os.path IS ntpath on Windows and posixpath elsewhere, so a target written with
    backslashes gets opposite verdicts on the two platforms. Deciding by the host OS is
    the same fault as deciding by the directory.
    """
    if target.startswith("~"):
        return True
    t = target.replace("\\", "/")
    if t.startswith("/") or ntpath.isabs(target) or posixpath.isabs(t):
        return True
    resolved = posixpath.normpath(posixpath.join(skill_rel, t))
    # `startswith("..")` alone also matches a repo-root file literally named `..foo`
    # (`skills/demo` + `../../..foo` normalises to `..foo`), which does NOT escape. Only
    # the path component `..` does.
    return resolved == ".." or resolved.startswith("../")


def extract_links(body: str) -> list[str]:
    out = []
    for tgt in LINK_RX.findall(body):
        if tgt.startswith(("http://", "https://", "#", "mailto:", "<")):
            continue
        out.append(tgt)
    return out


def check_refs(skills: list[Path], root: Path) -> list[Finding]:
    findings = []
    for sd in skills:
        body = body_of(sd)
        for ref in sorted(extract_refs(body)):
            if not resolve_ref(sd, root, ref):
                findings.append(Finding("missing", sd.name, ref))
        rel = sd.relative_to(root).as_posix()
        for tgt in sorted(set(extract_links(body))):
            # ASK escapes_repo FIRST. Never a prefix test upstream of it.
            #
            # Two prefix tests have been wrong here in a row. `tgt.startswith("../")` let
            # `./../../../Outside/x.ts` through, because a leading `./` is a complete
            # disguise and REF_RX matches no such link either — so it was checked by
            # nothing at all. Replacing it with a normalised `startswith("..")` then let
            # `/etc/passwd` and `C:\Windows` through, because an absolute path does not
            # begin with `..`. That second one also made the absolute-path branches INSIDE
            # escapes_repo unreachable from this caller: the guard looked present and was
            # dead code.
            #
            # The function that knows the answer decides. Nothing filters ahead of it.
            if escapes_repo(rel, tgt):
                # Outside the checkout. Reported unconditionally, because whether it
                # happens to resolve above THIS directory is not a property of the commit.
                findings.append(Finding("offsite", sd.name, tgt))
                continue
            resolved = posixpath.normpath(posixpath.join(rel, tgt.replace("\\", "/")))
            if resolved == rel or resolved.startswith(rel + "/"):
                continue  # stays inside this skill; `missing` above covers it
            if (root / resolved).exists():
                continue  # a legal cross-skill or repo-root link
            findings.append(Finding("offsite", sd.name, tgt))
    return findings


def parse_substrate(path: Path) -> tuple[dict[str, str], list[str]]:
    """-> ({root: kind}, errors). Mirrors parse_manifest in the sibling checkers."""
    roots, errors = {}, []
    if not path.exists():
        return {}, [f"{path.name} is missing — nothing declares which roots are expected"]
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        decl, _, comment = line.partition("#")
        parts = decl.split(None, 1)
        if len(parts) != 2 or parts[0] not in ("self", "external", "runtime"):
            errors.append(f"{path.name}:{n}: expected `self|external|runtime <root>  # why`")
            continue
        kind, root = parts[0], parts[1].strip()
        if not comment.strip():
            errors.append(f"{path.name}:{n}: `{root}` has no reason.")
        # Strip the prefix, not the characters. `"~/Home".lstrip("$HOME/")` removes the
        # leading H, o, m and e and yields "ome" — lstrip takes a character SET.
        for prefix in ("~/", "$HOME/"):
            if root.startswith(prefix):
                root = root[len(prefix):]
                break
        roots[root] = kind
    return roots, errors


def check_substrate(skills: list[Path], roots: dict[str, str]) -> tuple[list[Finding], dict]:
    """Classify every ~/-rooted reference. Undeclared is the failure; declared is data."""
    findings, tally = [], {"self": set(), "external": {}, "runtime": set()}
    for sd in skills:
        body = body_of(sd)
        for root in sorted({r.replace("\\ ", " ") for r in HOME_RX.findall(body)}):
            if DOTS_ONLY.match(root):
                continue
            kind = roots.get(root)
            if kind is None:
                findings.append(Finding("undeclared-root", sd.name, "~/" + root))
            elif kind == "self":
                tally["self"].add(sd.name)
            elif kind == "external":
                tally["external"].setdefault(root, set()).add(sd.name)
            else:
                tally["runtime"].add(sd.name)
        if ".harness/" in body:
            tally["runtime"].add(sd.name)
    return findings, tally


def parse_manifest(path: Path) -> tuple[dict[str, str], list[str]]:
    declared, errors = {}, []
    if not path.exists():
        return {}, [f"{path.name} is missing — nothing records which promises are broken"]
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        decl, _, comment = line.partition("#")
        parts = decl.split()
        if len(parts) != 3 or parts[0] not in ("missing", "offsite"):
            errors.append(f"{path.name}:{n}: expected `missing|offsite <skill> <target>  # why`")
            continue
        if not comment.strip():
            errors.append(f"{path.name}:{n}: `{parts[1]} {parts[2]}` has no reason. "
                          f"A broken promise is only allowed to stand if somebody said why.")
        key = " ".join(parts)
        if key in declared:
            errors.append(f"{path.name}:{n}: declared twice")
        declared[key] = comment.strip()
    return declared, errors


def check_declarations(findings: list[Finding], declared: dict[str, str]) -> list[str]:
    """Undeclared findings fail. So do declarations that no longer apply.

    The second half is the one that gets skipped, and it is what stops an exception list
    rotting into a list of everything anyone found inconvenient.
    """
    problems = []
    live = {f.key() for f in findings}
    for f in findings:
        if f.key() not in declared:
            if f.kind == "undeclared-root":
                problems.append(
                    f"UNDECLARED: {f.kind} {f.skill} -> {f.target}\n"
                    f"    The SKILL.md names a home folder no line classifies. Add "
                    f"`external|runtime {f.target}  # <why>` to {SUBSTRATE.name} "
                    f"(not {MANIFEST.name}, whose parser rejects it).")
                continue
            problems.append(
                f"UNDECLARED: {f.kind} {f.skill} -> {f.target}\n"
                f"    The SKILL.md tells an agent to open this and it is not there. Fix it, "
                f"or add `{f.key()}  # <why>` to {MANIFEST.name}.")
    for key in sorted(declared):
        if key not in live:
            problems.append(
                f"FIXED BUT STILL DECLARED: {key}\n"
                f"    This resolves now. Drop the line so the count of broken skills stays true.")
    return problems


def report(skills: list[Path], root: Path) -> None:
    """The un-gateable signal. Printed for a human; never fails a build."""
    # Names, not stat results: a link whose target cannot be read is still a skill that exists.
    known = {p.name for p in skills} | set(os.listdir(root / "skills"))
    absent: dict[str, set[str]] = {}
    for sd in skills:
        body = body_of(sd)
        for line in body.splitlines():
            if not DISPATCH_RX.search(line):
                continue
            for tok in SKILLNAME_RX.findall(line):
                if tok not in known:
                    absent.setdefault(tok, set()).add(sd.name)
    print("\n--- REPORT (not a gate; precision is roughly 40%, read it with that in mind) ---")
    print("Names that look like a skill, appear beside a dispatch verb, and match no skill:")
    for tok, users in sorted(absent.items(), key=lambda kv: -len(kv[1])):
        print(f"  {tok:34} named by {len(users)}: {', '.join(sorted(users)[:4])}"
              + (" …" if len(users) > 4 else ""))
    if not absent:
        print("  (none)")


def self_test() -> int:
    """Every check must fire on a bad input AND stay silent on a good one.

    Without the second half a checker that returned a finding for every input would
    satisfy each positive control and fail every real build.
    """
    import shutil
    import tempfile
    failed = 0

    def expect(name, ok):
        nonlocal failed
        print(f"{'ok  ' if ok else 'FAIL'}  {name}")
        failed += 0 if ok else 1

    d = Path(tempfile.mkdtemp(prefix="skill-refs-"))
    try:
        (d / "skills" / "good").mkdir(parents=True)
        (d / "skills" / "good" / "scripts").mkdir()
        (d / "skills" / "good" / "scripts" / "run.py").write_text("x")
        (d / "skills" / "good" / "SKILL.md").write_text(
            "---\nname: good\ndescription: d\n---\nRun `scripts/run.py`.\n")
        (d / "skills" / "bad").mkdir(parents=True)
        (d / "skills" / "bad" / "SKILL.md").write_text(
            "---\nname: bad\ndescription: d\n---\nRun `scripts/gone.py`.\n"
            "See [it](../../elsewhere/thing.ts).\nReads `~/Undeclared/x`.\n")

        skills = discover_skills(d)
        expect("both fixtures are discovered", len(skills) == 2)

        found = check_refs(skills, d)
        expect("a broken in-tree reference is caught",
               any(f.kind == "missing" and f.target == "scripts/gone.py" for f in found))
        # This control was named "an unresolved ESCAPING link is caught" until 2026-09-23,
        # but `../../elsewhere/x` from skills/bad normalises to `elsewhere/x` INSIDE the
        # fixture root. It never escaped, so the name claimed coverage the fixture did not
        # provide. Renamed to what it tests; the escaping case is controls A and B below.
        expect("an in-root link to a missing file is caught",
               any(f.kind == "offsite" and "elsewhere" in f.target for f in found))
        expect("a reference that RESOLVES produces nothing",
               not any(f.skill == "good" for f in found))

        # escapes_repo is pure arithmetic, so it is controlled directly. The `..hidden`
        # rows are review round 1, P0: `startswith("..")` also matched a repo-root file
        # literally named `..foo`, which stays inside. `skill_rel` here is a DIRECTORY,
        # so it is one level deeper than the portability script's link path.
        for rel, tgt, want in [
            ("skills/demo", "../../../../Outside/x.ts", True),
            ("skills/demo", "/etc/passwd", True),
            ("skills/demo", "~/elsewhere/x", True),
            ("skills/demo", "../other-skill/SKILL.md", False),   # sibling skill
            ("skills/demo", "../../scripts/run.py", False),      # repo root
            ("skills/demo", "../../..hidden", False),            # a root file named ..hidden
            ("skills/demo", "../../../..hidden", True),          # genuinely outside
            # Review round 3, P0: os.path IS ntpath on Windows and posixpath here, so
            # these answered differently per platform. A verdict decided by the host OS
            # is the same fault as one decided by the directory.
            ("skills/demo", "..\\..\\..\\Outside\\x.ts", True),
            ("skills/demo", "..\\other-skill\\SKILL.md", False),
            ("skills/demo", "C:\\Users\\somebody\\x.ts", True),
            # Review round 3, P0: a leading ./ made an escaping link match neither loop.
            ("skills/demo", "./../../../../Outside/x.ts", True),
            ("skills/demo", "./../other-skill/SKILL.md", False),
        ]:
            expect(f"escapes_repo({tgt!r}) == {want}", escapes_repo(rel, tgt) == want)

        # ---- the verdict must be a property of the COMMIT, not of this directory ------
        # No control proved this before 2026-09-23, and it is the property that failed:
        # check-skill-refs.py passed from ~/.claude and failed from ~/ra-worktrees/<name>
        # on the same commit, because ~/Synthex sits above one and not the other.
        def escaping_fixture(depth: int, make_target: bool) -> Path:
            """A repo `depth` levels down, with a link that leaves the repository."""
            base = Path(tempfile.mkdtemp(prefix="skill-refs-depth-"))
            r = base.joinpath(*[f"d{i}" for i in range(depth)], "repo")
            (r / "skills" / "demo").mkdir(parents=True)
            (r / "skills" / "demo" / "SKILL.md").write_text(
                "---\nname: demo\ndescription: d\n---\n"
                "See [brand](../../../../Outside/brand.ts).\n")
            if make_target:
                # skills/demo + ../../../../ lands two levels ABOVE the repo root
                (r.parent.parent / "Outside").mkdir(parents=True, exist_ok=True)
                (r.parent.parent / "Outside" / "brand.ts").write_text("//\n")
            return r

        # Review round 3, P0: a link written `./../../../../x` does not start with `../`,
        # so the offsite loop skipped it — and REF_RX never matches it either, because
        # that only fires on a path beginning with a conventional directory. It was
        # checked by NOTHING. An end-to-end control, not just the arithmetic above.
        # Each of these is a link shape that a prefix test upstream of escapes_repo has
        # silently dropped at some point. They are checked END TO END through check_refs,
        # not just against the arithmetic, because every one of those bugs lived in the
        # caller while escapes_repo itself was correct.
        for label, link, needle in [
            ("disguised by a leading ./", "./../../../../Outside/brand.ts", "Outside/brand.ts"),
            ("an absolute POSIX path", "/etc/passwd", "/etc/passwd"),
            ("an absolute Windows path", "C:\\Windows\\system32\\x.dll", "system32"),
            ("a home-relative path", "~/Outside/brand.ts", "Outside/brand.ts"),
        ]:
            fx = Path(tempfile.mkdtemp(prefix="skill-refs-shape-"))
            (fx / "skills" / "demo").mkdir(parents=True)
            (fx / "skills" / "demo" / "SKILL.md").write_text(
                f"---\nname: demo\ndescription: d\n---\nSee [brand]({link}).\n")
            try:
                expect(f"an escaping link is reported: {label}",
                       any(needle in f.key() for f in check_refs(discover_skills(fx), fx)))
            finally:
                shutil.rmtree(fx, ignore_errors=True)

        deep_hit = escaping_fixture(4, make_target=True)
        try:
            expect("an escaping link that HAPPENS to resolve is still reported",
                   any("Outside/brand.ts" in f.key()
                       for f in check_refs(discover_skills(deep_hit), deep_hit)))
        finally:
            shutil.rmtree(deep_hit.parents[4], ignore_errors=True)

        # The target is created for ONE depth and not the other on purpose. Creating it
        # for both makes this agree on "no findings" and prove nothing — which is what the
        # first draft of this control did.
        shallow = escaping_fixture(1, make_target=True)
        deeper = escaping_fixture(5, make_target=False)
        try:
            expect("the same commit at two checkout depths yields the same findings",
                   sorted(f.key() for f in check_refs(discover_skills(shallow), shallow))
                   == sorted(f.key() for f in check_refs(discover_skills(deeper), deeper)))
        finally:
            shutil.rmtree(shallow.parents[1], ignore_errors=True)
            shutil.rmtree(deeper.parents[5], ignore_errors=True)

        # The negative control that separates "fires correctly" from "fires always".
        clean = check_refs([p for p in skills if p.name == "good"], d)
        expect("a clean skill produces no findings at all", clean == [])

        roots = {"Undeclared2": "external", ".claude": "self"}
        sub_found, _ = check_substrate(skills, roots)
        expect("an undeclared ~/ root is caught",
               any(f.kind == "undeclared-root" and f.target == "~/Undeclared" for f in sub_found))
        sub_ok, _ = check_substrate(skills, {"Undeclared": "external", ".claude": "self"})
        expect("a declared ~/ root is not reported",
               not any(f.kind == "undeclared-root" for f in sub_ok))

        # ~/.claude is this repo. Reporting it missing would flag 203 fine references.
        (d / "skills" / "selfref").mkdir(parents=True)
        (d / "skills" / "selfref" / "SKILL.md").write_text(
            "---\nname: selfref\ndescription: d\n---\nAt `~/.claude/skills/x`.\n")
        sr, _ = check_substrate(discover_skills(d), {".claude": "self"})
        expect("a ~/.claude reference is NOT reported as a missing dependency",
               not any(f.skill == "selfref" for f in sr))

        # The root extractor, both directions. These are the subtleties that silently
        # break: a shell verb after a path looks exactly like a second path segment.
        def root_of(text):
            return {r.replace("\\ ", " ") for r in HOME_RX.findall(text)}
        for text, want in [
            ("git -C ~/.claude log --oneline", {".claude"}),
            ("~/skills-library add -A", {"skills-library"}),
            ("read ~/2nd Brain/Wiki/index.md", {"2nd Brain"}),
            ("read ~/2nd\\ Brain/Wiki/index.md", {"2nd Brain"}),
            ("$HOME/2nd Brain/x", {"2nd Brain"}),
            ("~/Fabel Prompt Engineer/scripts/x.py", {"Fabel Prompt Engineer"}),
            ("~/Pi-Dev-Ops/marketing-studio/templates", {"Pi-Dev-Ops"}),
        ]:
            expect(f"root extraction: {text!r} -> {sorted(want)}", root_of(text) == want)

        f = Finding("missing", "bad", "scripts/gone.py")
        expect("an undeclared finding fails", check_declarations([f], {}) != [])
        expect("a declared finding passes",
               check_declarations([f], {f.key(): "why"}) == [])
        expect("a stale declaration fails",
               any("FIXED BUT STILL DECLARED" in p
                   for p in check_declarations([], {"missing x y": "why"})))

        m = d / "m.txt"
        m.write_text("missing a b\n")
        _, errs = parse_manifest(m)
        expect("a declaration with no reason is rejected",
               any("no reason" in e for e in errs))
        m.write_text("missing a b  # why\nmissing a b  # again\n")
        _, errs = parse_manifest(m)
        expect("a duplicate declaration is rejected", any("twice" in e for e in errs))
    finally:
        shutil.rmtree(d, ignore_errors=True)

    # The discovery step goes on past a faulting entry and names the skip (leg C, in this checker).
    fx = Path(tempfile.mkdtemp(prefix="skill-refs-fault-"))
    try:
        for n in ("aaa-link", "zzz-ok"):
            (fx / "skills" / n).mkdir(parents=True)
        (fx / "skills" / "zzz-ok" / "SKILL.md").write_text("---\nname: zzz-ok\ndescription: d\n---\nbody\n")

        def isdir_fault(p):
            if Path(p).name == "aaa-link":
                raise PermissionError(13, "Access is denied", None, 5)
            return skill_scan._is_dir(p)

        sc = skill_scan.scan_top(fx / "skills", {"aaa-link"}, islink=lambda p: Path(p).name == "aaa-link",
                                 isdir=isdir_fault)
        expect("a fault on one entry does not hide the skill after it",
               [p.name for p in discover_skills(fx, sc)] == ["zzz-ok"]
               and sc.summary() == "checked=1 skipped=1 failed=0" and not sc.problems())
    finally:
        shutil.rmtree(fx, ignore_errors=True)
    if skill_scan.self_test():
        failed += 1

    print("\nself-test: " + ("all controls held" if not failed else f"{failed} BROKEN"))
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()

    scan = scan_for(ROOT)
    skills = discover_skills(ROOT, scan)
    roots, sub_errors = parse_substrate(SUBSTRATE)
    declared, man_errors = parse_manifest(MANIFEST)

    findings = check_refs(skills, ROOT)
    sub_findings, tally = check_substrate(skills, roots)
    findings += sub_findings

    # State the denominator. A clean verdict with no count is worthless — the estate's own
    # dead-checks doctrine, and the reason check-skill-portability prints DRIFT NOT CHECKED.
    print(f"scanned {len(skills)} skills carrying a SKILL.md")
    for line in scan.skipped:
        print("  " + line)
    print("  " + scan.summary())
    ext = tally["external"]
    print(f"  substrate: {len(tally['self'])} reference this repo's own checkout path; "
          f"{sum(len(v) for v in ext.values())} references reach {len(ext)} external root(s); "
          f"{len(tally['runtime'])} touch .harness/ runtime state")
    for root in sorted(ext, key=lambda r: -len(ext[r])):
        print(f"    ~/{root:22} needed by {len(ext[root])} skill(s)")

    if "--report" in argv:
        report(skills, ROOT)
        return 0

    problems = scan.problems() + sub_errors + man_errors + check_declarations(findings, declared)
    kinds = {}
    for f in findings:
        kinds[f.kind] = kinds.get(f.kind, 0) + 1
    print(f"  references: {kinds.get('missing', 0)} named-but-absent, "
          f"{kinds.get('offsite', 0)} unresolved escaping link(s), "
          f"{kinds.get('undeclared-root', 0)} undeclared root(s)")

    if problems:
        print("\nREFERENCE INTEGRITY FAILED:\n")
        for p in problems:
            print("  " + p)
        return 1
    print(f"\nEvery file these {len(skills)} skills name either exists, or is declared in "
          f"{MANIFEST.name} with a reason.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
