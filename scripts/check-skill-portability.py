#!/usr/bin/env python3
"""A skill that exists on one machine is not a skill.

THE FAULT. 145 of 360 entries in skills/ were tracked symlinks pointing outside this
repository. On the MacBook, where the sibling checkouts exist, they resolved. On the
Windows node, in a cloud container, and in any fresh clone, they did not — and on
Windows a symlink is checked out as a plain TEXT FILE containing the target path unless
core.symlinks is enabled, so the skill directory appeared to exist and contained one
line of nonsense. The router pointed at it and the Skill tool failed.

Nothing measured this. bootstrap.sh:108 prints "unavailable on this machine (dangling
symlink)" and continues. test_symlinks.py checks only that targets are RELATIVE, and its
docstring is explicit that it cannot check resolution because CI has no sibling repos.
Between them: a log line and a check that was never aimed at the problem.

So this checks the property that IS decidable anywhere — does a tracked symlink escape
the repository — and requires every escape to be declared, with a reason, in
scripts/vendored-skills.txt. An undeclared escape fails the build. That is the same
shape as the deny-all + allowlist in .gitignore, which that file's own comments record
getting wrong eleven times without ever producing a check.

Drift is the price of vendoring, so it is checked too — but only where the upstream
checkout is actually present. In CI it is not, and this says so rather than passing.

    python3 scripts/check-skill-portability.py
    python3 scripts/check-skill-portability.py --self-test   # prove each check can fail

Stdlib only.
"""
from __future__ import annotations

import filecmp
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "scripts" / "vendored-skills.txt"


def tracked_symlinks(root: Path) -> dict[str, str]:
    """path -> target, for every mode-120000 entry git tracks."""
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-s"],
                         capture_output=True, text=True, timeout=120).stdout
    links = {}
    for line in out.splitlines():
        if not line.startswith("120000"):
            continue
        path = line.split("\t", 1)[1]
        target = subprocess.run(["git", "-C", str(root), "cat-file", "-p", f":{path}"],
                                capture_output=True, text=True, timeout=60).stdout.strip()
        links[path] = target
    return links


def escapes_repo(link_path: str, target: str) -> bool:
    """Does following `target` from the link's own directory leave the repository?

    Decided by path arithmetic, never by touching the filesystem — the whole point is
    that this must give the same answer on a runner with no sibling repos as on the
    machine where the target happens to exist.
    """
    if target.startswith("/"):
        return True
    resolved = os.path.normpath(os.path.join(os.path.dirname(link_path), target))
    return resolved.startswith("..") or os.path.isabs(resolved)


def parse_manifest(path: Path) -> tuple[dict, list[str], list[str]]:
    """-> ({upstream}, vendored[], declared_unportable[]) plus format errors."""
    upstream, vendored, unportable, errors = {}, [], {}, []
    if not path.exists():
        return {}, [], {}, [f"{path} is missing — nothing declares what may escape the repo"]
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        verb, rest = parts[0], (parts[1] if len(parts) > 1 else "")
        if verb == "upstream":
            f = rest.split()
            if len(f) != 3:
                errors.append(f"{path.name}:{n}: expected `upstream <name> <url> <sha>`")
            else:
                upstream[f[0]] = {"url": f[1], "sha": f[2]}
        elif verb == "vendor":
            f = rest.split()
            if len(f) != 2:
                errors.append(f"{path.name}:{n}: expected `vendor <repo-path> <upstream-path>`")
            else:
                vendored.append((f[0], f[1]))
        elif verb == "unportable":
            target, _, comment = rest.partition("#")
            f = target.split()
            if len(f) < 1:
                errors.append(f"{path.name}:{n}: expected `unportable <path> <target>  # why`")
                continue
            if not comment.strip():
                errors.append(
                    f"{path.name}:{n}: `unportable {f[0]}` has no reason. A skill is only "
                    f"allowed to be machine-local if somebody said why.")
            unportable[f[0]] = comment.strip()
        else:
            errors.append(f"{path.name}:{n}: unknown directive {verb!r}")
    return upstream, vendored, unportable, errors


def check_escapes(links: dict[str, str], declared: dict[str, str]) -> list[str]:
    """THE GATE. Every symlink leaving the repo must be a declared, explained exception."""
    problems = []
    for path, target in sorted(links.items()):
        if not escapes_repo(path, target):
            continue
        if path not in declared:
            problems.append(
                f"UNDECLARED ESCAPE: {path} -> {target}\n"
                f"    This skill does not exist on any machine without that sibling "
                f"directory, and on Windows it checks out as a text file that LOOKS like "
                f"the skill. Vendor it, or add `unportable {path} {target}  # <why>` to "
                f"scripts/vendored-skills.txt.")
    for path in sorted(declared):
        if path not in links:
            problems.append(
                f"DECLARED BUT NO LONGER A SYMLINK: {path}\n"
                f"    It was vendored or removed; drop the `unportable` line so the count "
                f"of machine-local skills stays true.")
    return problems


def check_vendored(root: Path, vendored: list[tuple[str, str]]) -> list[str]:
    """A vendor entry must be real content. A symlink there would be the old bug renamed."""
    problems = []
    for repo_path, _ in vendored:
        p = root / repo_path
        if p.is_symlink():
            problems.append(f"STILL A SYMLINK: {repo_path} is declared vendored but is a link")
        elif not p.is_dir():
            problems.append(f"MISSING: {repo_path} is declared vendored but is not a directory")
        elif not (p / "SKILL.md").exists():
            problems.append(f"NO SKILL.md: {repo_path} was vendored but carries no SKILL.md")
    return problems


def check_drift(root: Path, upstream: dict, vendored: list[tuple[str, str]]) -> tuple[list[str], str]:
    """Compare against the upstream checkout — only where one is actually present.

    Returns (drifted, status). A missing checkout is reported as NOT CHECKED, never as
    clean: "ran and found nothing" and "did not run" are different claims and this is
    exactly the distinction vendoring makes it tempting to blur.
    """
    src = os.environ.get("PI_DEV_OPS")
    if not src:
        for guess in (Path.home() / "Pi-Dev-Ops", Path("/home/user/cleanexpo/pi-dev-ops")):
            if guess.is_dir():
                src = str(guess)
                break
    if not src or not Path(src).is_dir():
        return [], ("DRIFT NOT CHECKED: no upstream checkout found. Set PI_DEV_OPS to one "
                    "to compare. This is not a clean result — it is an unrun check.")

    drifted = []
    for repo_path, up_path in vendored:
        a, b = root / repo_path, Path(src) / up_path
        if not b.exists():
            drifted.append(f"{repo_path}: gone from upstream ({up_path})")
            continue
        cmp = filecmp.dircmp(str(a), str(b))
        diffs = []
        def walk(c, prefix=""):
            for f in c.diff_files:
                diffs.append(prefix + f + " (content differs)")
            for f in c.left_only:
                diffs.append(prefix + f + " (only here)")
            for f in c.right_only:
                diffs.append(prefix + f + " (only upstream)")
            for name, sub in c.subdirs.items():
                walk(sub, prefix + name + "/")
        walk(cmp)
        if diffs:
            drifted.append(f"{repo_path}: " + ", ".join(diffs[:6])
                           + (f" (+{len(diffs) - 6} more)" if len(diffs) > 6 else ""))
    sha = next(iter(upstream.values()), {}).get("sha", "?")
    return drifted, f"drift checked against {src} (manifest pins {sha[:12]})"


def self_test() -> int:
    """Every check below must be shown to return non-empty, and to return EMPTY on a
    clean input. A gate that always fires and a gate that never fires are both useless,
    and only the pair of controls tells them apart."""
    failed = 0

    def expect(name, got, want_hit, needle=""):
        nonlocal failed
        hit = any(needle in g for g in got) if want_hit else not got
        print(f"{'ok  ' if hit else 'FAIL'}  {name}")
        failed += 0 if hit else 1

    # escapes_repo: the arithmetic itself
    cases = [
        ("skills/a", "../../Pi-Dev-Ops/skills/a", True),
        ("skills/a", "/Users/somebody/x", True),
        ("skills/a", "../b", False),               # stays inside skills/
        ("skills/a", "../scripts/x", False),       # up to repo root, still inside
        ("skills/a", "../../scripts/x", True),     # TWO levels up from skills/ is OUTSIDE
                                                   # the repo, not the repo root. Getting
                                                   # this backwards in the test is what
                                                   # the negative cases are for.
        ("skills/a", "../../../outside", True),
    ]
    for path, target, want in cases:
        got = escapes_repo(path, target)
        ok = got == want
        print(f"{'ok  ' if ok else 'FAIL'}  escapes_repo({target!r}) == {want}")
        failed += 0 if ok else 1

    expect("an undeclared escape is caught",
           check_escapes({"skills/x": "../../Elsewhere/x"}, {}), True, "UNDECLARED ESCAPE")
    expect("a declared escape is allowed",
           check_escapes({"skills/x": "../../Elsewhere/x"}, {"skills/x": "why"}), False)
    expect("a stale declaration is caught",
           check_escapes({}, {"skills/gone": "why"}), True, "NO LONGER A SYMLINK")
    expect("an in-repo symlink needs no declaration",
           check_escapes({"skills/x": "../y"}, {}), False)

    import tempfile
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "skills" / "good").mkdir(parents=True)
        (root / "skills" / "good" / "SKILL.md").write_text("x")
        (root / "skills" / "nomd").mkdir(parents=True)
        os.symlink("../elsewhere", root / "skills" / "link")
        expect("a vendored entry that is still a link is caught",
               check_vendored(root, [("skills/link", "u")]), True, "STILL A SYMLINK")
        expect("a vendored entry with no SKILL.md is caught",
               check_vendored(root, [("skills/nomd", "u")]), True, "NO SKILL.md")
        expect("a real vendored skill passes",
               check_vendored(root, [("skills/good", "u")]), False)

    print("\nself-test: " + ("all controls held" if not failed else f"{failed} BROKEN"))
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()

    upstream, vendored, declared, errors = parse_manifest(MANIFEST)
    links = tracked_symlinks(ROOT)
    problems = errors + check_escapes(links, declared) + check_vendored(ROOT, vendored)

    print(f"{len(vendored)} skill(s) vendored, {len(declared)} declared machine-local, "
          f"{len(links)} tracked symlink(s) in the tree")

    drifted, drift_status = check_drift(ROOT, upstream, vendored)
    print(drift_status)
    for d in drifted:
        print("  DRIFT: " + d)

    if problems:
        print("\nPORTABILITY FAILED:\n")
        for p in problems:
            print("  " + p)
        return 1
    if drifted:
        print(f"\n{len(drifted)} vendored skill(s) have diverged from upstream. Reconcile "
              f"in Pi-Dev-Ops and re-vendor, or the two copies keep separating.")
        return 1
    print("\nEvery skill in this repo exists on every machine that clones it, except the "
          f"{len(declared)} declared above with reasons.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
