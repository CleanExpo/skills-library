"""One reading of skills/ for every check-skill-* script, so they cannot disagree on a skip.

WHY. On the live checkout, `skills/supabase` is a tracked link whose target exists but cannot
be read. `Path.is_dir()` on it raises `PermissionError [WinError 5]`, and three checkers called
it before testing for a link, so they died with a traceback and nobody saw their findings. The
fourth, freshness, walked with `rglob`, which swallows an unreadable directory, so a whole
folder could vanish from the scan with the exit code still 0.

THE POLICY (spec rev 3, section 9):
  a. A link is tested first, with `islink`, before any `stat`. A link named in
     scripts/vendored-skills.txt (`unportable skills/<name> ...`) is skipped, printed with its
     target, and does not change the exit code.
  b. A link that is NOT declared there is a named failure, exit 1.
  c. An `OSError` on a real, non-link path, or on its SKILL.md, is a named failure, exit 1. It
     is never a skip, and a denied SKILL.md is never read as an absent one. Only a missing
     SKILL.md (FileNotFoundError) leaves a directory in the scan for the caller to pass over.
  d. checked + skipped + failed + ignored == total top-level entries, counted once.
  e. A run that checked nothing fails.
  f. (28/11/2026, UNI-3609) A top-level entry that git ignores in this checkout, by the one rule
     in scripts/repo_ignored.py, ships in no clone: it is skipped and named, before the link
     policy, so a machine-local link or file cannot fail a check that every clone passes. This
     was the third estate check to go red that way (a gitignored symlink skills/senior-harness).
     Outside a git checkout nothing is ignored, so the self-tests' plain temp roots are unchanged.

Stdlib only.
"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from repo_ignored import ignored_under  # noqa: E402  (one rule for "git ignores it here")


def ignored_top_entries(root: Path) -> frozenset[str]:
    """Top-level names under `root` that git ignores as a whole: the entry itself (a link or a
    file, `<root.name>/<name>`) or the skill's own SKILL.md (`<root.name>/<name>/SKILL.md`, a
    third-party pack such as skills/arkcli-*). An ignored backup or cache INSIDE a tracked skill
    does not make that skill ignored. One rule, shared by every check-skill-* script."""
    out = set()
    for line in ignored_under(root.parent, root.name):
        parts = line.split("/")
        if parts[0] == root.name and len(parts) >= 2 and parts[1] and (
                len(parts) == 2 or (len(parts) == 3 and parts[2] == "SKILL.md")):
            out.add(parts[1])
    return frozenset(out)


def declared_links(manifest: Path) -> set[str]:
    """Names declared as links that cannot travel: `unportable skills/<name> <target>  # why`."""
    out: set[str] = set()
    if manifest.exists():
        for line in manifest.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "unportable" and parts[1].startswith("skills/"):
                out.add(parts[1].split("/", 1)[1])
    return out


def _is_dir(path: Path) -> bool:
    # os.stat raises on a denied entry; os.path.isdir and Path.is_dir hide or mis-handle it.
    return stat.S_ISDIR(os.stat(path).st_mode)


class Scan:
    def __init__(self) -> None:
        self.dirs: list[Path] = []      # real directories: the ones a checker examines
        self.skipped: list[str] = []    # declared links, one printable line each
        self.failed: list[str] = []     # named failures, one printable line each
        self.ignored = 0                # plain files and names a checker excludes on purpose
        self.total = 0                  # every top-level entry, counted before any filter

    @property
    def checked(self) -> int:
        return len(self.dirs)

    def identity_holds(self) -> bool:
        return self.checked + len(self.skipped) + len(self.failed) + self.ignored == self.total

    def summary(self) -> str:
        return f"checked={self.checked} skipped={len(self.skipped)} failed={len(self.failed)}"

    def problems(self) -> list[str]:
        """Everything that must turn a run red, in print order."""
        out = list(self.failed)
        if not self.identity_holds():
            out.append(f"COUNT-MISMATCH checked+skipped+failed+ignored != {self.total} entries")
        if self.checked == 0:
            out.append("NOTHING-CHECKED the scan examined no skill directory")
        return out


def scan_top(root: Path, declared: set[str], *, skip_names: frozenset[str] = frozenset(),
             git_ignored: frozenset[str] | None = None,
             islink=os.path.islink, isdir=_is_dir, skillstat=os.stat) -> Scan:
    """List `root`'s top-level entries and sort each into checked, skipped, failed or ignored.

    `islink`, `isdir` and `skillstat` are injectable so a self-test can raise the Windows fault
    on any OS. `skip_names` excludes a REAL directory from content checks; it never excludes a
    link, so the link policy is applied to every entry first. `git_ignored` is the set of names
    git ignores here (policy f); None asks scripts/repo_ignored.py, the one rule.
    """
    scan = Scan()
    try:
        names = sorted(os.listdir(root))
    except OSError as exc:
        scan.failed.append(f"UNREADABLE {root}: {exc}")
        return scan
    if git_ignored is None:
        git_ignored = ignored_top_entries(Path(root))
    for name in names:
        scan.total += 1
        path = Path(root) / name
        if name in git_ignored:
            scan.skipped.append(f"SKIPPED {name}: git ignores it in this checkout (ships in no clone)")
            continue
        try:
            link = islink(path)
        except OSError as exc:
            scan.failed.append(f"UNREADABLE {name}: {exc}")
            continue
        if link:
            try:
                target = os.readlink(path)
            except OSError:
                target = "?"
            if name in declared:
                scan.skipped.append(f"SKIPPED {name} -> {target} (declared in vendored-skills.txt)")
            else:
                scan.failed.append(f"UNDECLARED-LINK {name} -> {target}: a link that "
                                   "vendored-skills.txt does not declare is never checked")
            continue
        if name in skip_names:
            scan.ignored += 1
            continue
        try:
            is_directory = isdir(path)
        except OSError as exc:
            scan.failed.append(f"UNREADABLE {name}: {exc}")
            continue
        if not is_directory:
            scan.ignored += 1
            continue
        try:
            skillstat(path / "SKILL.md")
        except FileNotFoundError:
            pass  # a directory with no SKILL.md is not a skill; the caller skips it by name
        except OSError as exc:  # denied is not absent: Path.exists() would report False here
            scan.failed.append(f"UNREADABLE {name}/SKILL.md: {exc}")
            continue
        scan.dirs.append(path)
    return scan


def walk_files(root: Path) -> tuple[list[Path], list[str]]:
    """Every file under `root`, and a named failure for each directory that could not be listed.

    `Path.rglob` drops an unreadable directory without a word; `os.walk(onerror=...)` reports it.
    """
    failed: list[str] = []

    def on_error(exc: OSError) -> None:
        failed.append(f"UNREADABLE {exc.filename}: {exc.strerror or exc}")

    found = [Path(dirpath) / name
             for dirpath, _dirs, files in os.walk(root, onerror=on_error) for name in files]
    return sorted(found), failed


def self_test() -> int:
    import tempfile
    failed: list[str] = []

    def expect(name: str, ok: bool) -> None:
        print(("ok   " if ok else "FAIL ") + name)
        if not ok:
            failed.append(name)

    denied = PermissionError(13, "Access is denied", None, 5)

    def mkroot(tmp: str, names: list[str]) -> Path:
        root = Path(tmp)
        for n in names:
            (root / n).mkdir()
        return root

    # Leg A: a declared link whose stat raises is skipped, named, and does not fail the run.
    with tempfile.TemporaryDirectory() as tmp:
        root = mkroot(tmp, ["aaa-link", "zzz-clean"])
        def isdir_a(p):
            if Path(p).name == "aaa-link":
                raise denied
            return _is_dir(p)
        scan = scan_top(root, {"aaa-link"}, islink=lambda p: Path(p).name == "aaa-link", isdir=isdir_a)
        expect("A: declared link skipped, named, exit-neutral",
               scan.summary() == "checked=1 skipped=1 failed=0" and "aaa-link" in scan.skipped[0]
               and not scan.problems())
        # Mutant check: isdir before islink would have raised on aaa-link instead of skipping it.
        expect("A: the stat on the link is never reached",
               scan_top(root, {"aaa-link"}, islink=lambda p: Path(p).name == "aaa-link",
                        isdir=lambda p: (_ for _ in ()).throw(denied) if Path(p).name == "aaa-link"
                        else _is_dir(p)).checked == 1)

    # Leg A2: an undeclared link is a named failure.
    with tempfile.TemporaryDirectory() as tmp:
        root = mkroot(tmp, ["aaa-link", "zzz-clean"])
        scan = scan_top(root, set(), islink=lambda p: Path(p).name == "aaa-link")
        expect("A2: undeclared link fails and is named",
               scan.summary() == "checked=1 skipped=0 failed=1" and "UNDECLARED-LINK aaa-link" in scan.failed[0]
               and scan.problems())

    # Leg A3 (policy f): a link git ignores here is skipped and named, not an undeclared-link
    # failure; the same link with nothing ignored still fails, so the skip is the ignore rule's.
    with tempfile.TemporaryDirectory() as tmp:
        root = mkroot(tmp, ["aaa-link", "zzz-clean"])
        is_link = lambda p: Path(p).name == "aaa-link"
        scan = scan_top(root, set(), git_ignored=frozenset({"aaa-link"}), islink=is_link)
        expect("A3: a git-ignored link is skipped, named, exit-neutral",
               scan.summary() == "checked=1 skipped=1 failed=0" and "git ignores" in scan.skipped[0]
               and not scan.problems())
        expect("A3: with nothing ignored the same link still fails",
               scan_top(root, set(), git_ignored=frozenset(), islink=is_link).failed)

    # Leg B: a real path that cannot be read is a failure, never a skip.
    with tempfile.TemporaryDirectory() as tmp:
        root = mkroot(tmp, ["aaa-real", "zzz-clean"])
        def isdir_b(p):
            if Path(p).name == "aaa-real":
                raise denied
            return _is_dir(p)
        scan = scan_top(root, set(), islink=lambda p: False, isdir=isdir_b)
        expect("B: unreadable real path fails and is named",
               scan.summary() == "checked=1 skipped=0 failed=1" and "UNREADABLE aaa-real" in scan.failed[0])
        # Leg C: the scan goes on past the fault, so the entry after it is still examined.
        expect("C: the entry after the fault is still examined", [d.name for d in scan.dirs] == ["zzz-clean"])

    # Leg D: an unreadable subdirectory in a walk is a named failure, not a silent drop.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "ok").mkdir(); (root / "ok" / "a.md").write_text("x")
        (root / "bad").mkdir(); (root / "bad" / "b.md").write_text("y")
        real_scandir = os.scandir
        def faulty(path=None):
            if path is not None and Path(path).name == "bad":
                raise PermissionError(13, "Access is denied", str(path), 5)
            return real_scandir(path) if path is not None else real_scandir()
        os.scandir = faulty
        try:
            files, errs = walk_files(root)
        finally:
            os.scandir = real_scandir
        expect("D: a directory that cannot be listed is a named failure",
               [f.name for f in files] == ["a.md"] and len(errs) == 1 and "bad" in errs[0])

    # Leg E: the count identity, and a run that examined nothing.
    with tempfile.TemporaryDirectory() as tmp:
        root = mkroot(tmp, ["only-link"])
        (root / "README.md").write_text("x")
        scan = scan_top(root, {"only-link"}, islink=lambda p: Path(p).name == "only-link")
        expect("E: identity holds with a file, a link and nothing checked",
               scan.identity_holds() and scan.total == 2 and scan.ignored == 1)
        expect("E: a run that checked nothing fails", any(p.startswith("NOTHING-CHECKED") for p in scan.problems()))
        scan.total += 1
        expect("E: a miscounted entry is reported", any(p.startswith("COUNT-MISMATCH") for p in scan.problems()))

    # Leg F: a SKILL.md that cannot be read is a named failure; a missing one is not.
    with tempfile.TemporaryDirectory() as tmp:
        root = mkroot(tmp, ["aaa-denied", "bbb-empty", "zzz-clean"])
        def skillstat_f(p):
            if Path(p).parent.name == "aaa-denied":
                raise denied
            if Path(p).parent.name == "bbb-empty":
                raise FileNotFoundError(2, "no such file", str(p))
            return os.stat(p.parent)
        scan = scan_top(root, set(), islink=lambda p: False, skillstat=skillstat_f)
        expect("F: a denied SKILL.md fails and is named, the others are still examined",
               scan.summary() == "checked=2 skipped=0 failed=1" and "UNREADABLE aaa-denied/SKILL.md" in scan.failed[0]
               and [d.name for d in scan.dirs] == ["bbb-empty", "zzz-clean"] and scan.identity_holds())

    # Leg G: the skip list excludes a real directory from content checks, never a link.
    with tempfile.TemporaryDirectory() as tmp:
        root = mkroot(tmp, ["personal", "deprecated", "zzz-clean"])
        is_link_g = lambda p: Path(p).name == "personal"
        scan = scan_top(root, set(), skip_names=frozenset({"personal", "deprecated"}), islink=is_link_g)
        expect("G: an undeclared link is a failure even when its name is on the skip list",
               any(f.startswith("UNDECLARED-LINK personal") for f in scan.failed) and scan.ignored == 1
               and scan.identity_holds())
        scan = scan_top(root, {"personal"}, skip_names=frozenset({"personal", "deprecated"}), islink=is_link_g)
        expect("G: a declared link on the skip list is skipped and named, not ignored",
               scan.summary() == "checked=1 skipped=1 failed=0" and scan.ignored == 1)

    # Leg H: the real thing, where the OS can do it: a skill directory with mode 000.
    if hasattr(os, "geteuid") and os.geteuid() != 0 and os.name == "posix":
        with tempfile.TemporaryDirectory() as tmp:
            root = mkroot(tmp, ["aaa-locked", "zzz-clean"])
            (root / "aaa-locked" / "SKILL.md").write_text("x", encoding="utf-8")
            os.chmod(root / "aaa-locked", 0)
            try:
                scan = scan_top(root, set())
            finally:
                os.chmod(root / "aaa-locked", 0o755)
            expect("H: a skill directory with mode 000 fails and is named",
                   scan.summary() == "checked=1 skipped=0 failed=1" and "UNREADABLE aaa-locked" in scan.failed[0])
    else:
        print("skip H: needs a POSIX user that is not root; legs F and G inject the same fault")

    # The manifest reader takes only `unportable` lines.
    with tempfile.TemporaryDirectory() as tmp:
        m = Path(tmp) / "m.txt"
        m.write_text("vendor skills/a skills/a\nunportable skills/b ../x  # why\n# unportable skills/c y\n")
        expect("manifest: only `unportable skills/<name>` lines count", declared_links(m) == {"b"})
    return 1 if failed else 0


if __name__ == "__main__":
    import sys
    sys.exit(self_test() if "--self-test" in sys.argv else 2)
