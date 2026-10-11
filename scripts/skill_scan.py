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
  c. An `OSError` on a real, non-link path is a named failure, exit 1. It is never a skip.
  d. checked + skipped + failed + ignored == total top-level entries, counted once.
  e. A run that checked nothing fails.

Stdlib only.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path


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
             islink=os.path.islink, isdir=_is_dir) -> Scan:
    """List `root`'s top-level entries and sort each into checked, skipped, failed or ignored.

    `islink` and `isdir` are injectable so a self-test can raise the Windows fault on any OS.
    """
    scan = Scan()
    try:
        names = sorted(os.listdir(root))
    except OSError as exc:
        scan.failed.append(f"UNREADABLE {root}: {exc}")
        return scan
    for name in names:
        scan.total += 1
        path = Path(root) / name
        if name in skip_names:
            scan.ignored += 1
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
        try:
            is_directory = isdir(path)
        except OSError as exc:
            scan.failed.append(f"UNREADABLE {name}: {exc}")
            continue
        if is_directory:
            scan.dirs.append(path)
        else:
            scan.ignored += 1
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

    # The manifest reader takes only `unportable` lines.
    with tempfile.TemporaryDirectory() as tmp:
        m = Path(tmp) / "m.txt"
        m.write_text("vendor skills/a skills/a\nunportable skills/b ../x  # why\n# unportable skills/c y\n")
        expect("manifest: only `unportable skills/<name>` lines count", declared_links(m) == {"b"})
    return 1 if failed else 0


if __name__ == "__main__":
    import sys
    sys.exit(self_test() if "--self-test" in sys.argv else 2)
