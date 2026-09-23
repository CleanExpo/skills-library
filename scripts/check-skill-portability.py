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

import ntpath
import os
import posixpath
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

    Separators are normalised to `/` and the arithmetic is done with posixpath, never
    os.path. os.path IS ntpath on Windows and posixpath elsewhere, so a target written
    with backslashes gets opposite verdicts on the two platforms: ntpath collapses
    `..\\..\\x` to an escape, posixpath treats the backslashes as ordinary characters and
    calls it safe. Deciding by the host OS is the same fault as deciding by the directory.
    """
    t = target.replace("\\", "/")
    if t.startswith("/") or ntpath.isabs(target) or posixpath.isabs(t):
        return True
    resolved = posixpath.normpath(posixpath.join(
        posixpath.dirname(link_path.replace("\\", "/")), t))
    # `startswith("..")` alone also matches a repo-root file literally named `..foo`,
    # which does NOT escape. Only the path component `..` does.
    return resolved == ".." or resolved.startswith("../")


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


def find_upstream() -> str | None:
    """The upstream checkout to read the pinned commit OUT OF, or None."""
    src = os.environ.get("PI_DEV_OPS")
    if not src:
        for guess in (Path.home() / "Pi-Dev-Ops", Path("/home/user/cleanexpo/pi-dev-ops")):
            if guess.is_dir():
                src = str(guess)
                break
    return src if src and Path(src).is_dir() else None


def _git(src: str, *args: str) -> subprocess.CompletedProcess:
    # errors="surrogateescape": git emits a path's RAW BYTES, and a filename that is not
    # valid UTF-8 would otherwise raise UnicodeDecodeError and take the whole check down.
    # A check that crashes on a filename is a check that reports nothing at all.
    return subprocess.run(["git", "-C", src, *args], capture_output=True, text=True,
                          errors="surrogateescape", timeout=120)


def parse_tree(out: str) -> dict[str, tuple[str, str]]:
    """`git ls-tree -r -z` output -> {path: (mode, oid)}.

    The MODE is carried, not just the name, because 120000 (symlink) versus 100644 (file)
    is the distinction this whole script exists to police.

    REQUIRES -z. Without it git applies core.quotePath and wraps any path containing a
    non-ASCII or special byte in double quotes with octal escapes, so `"skills/caf\\303\\251"`
    would arrive with the quotes as part of the name. It would then match nothing on disk
    and be reported both as absent here AND, from the other direction, as present here and
    absent at the pin — one file, two false findings. -z turns quoting off entirely.
    """
    entries = {}
    for record in out.split("\0"):
        meta, _, path = record.partition("\t")
        f = meta.split()
        if path and len(f) >= 3:
            entries[path] = (f[0], f[2])
    return entries


def local_oid(root: Path, rel: str, path: Path) -> str | None:
    """The object id THIS repo would store for this file, or None.

    `git hash-object` rather than a raw byte comparison, because git's stored bytes are
    what "the same file" means across two repositories. `--path` makes it apply this
    repo's own .gitattributes and core.autocrlf for that path, so a working tree checked
    out with CRLF on Windows — where core.autocrlf defaults to TRUE, and which is the
    platform this whole script exists for — still hashes to the LF blob it came from
    rather than reading as drift.

    Assumes neither side declares conflicting eol attributes for the same path. Both are
    `text: unspecified` for SKILL.md today; if that changes, the two repos genuinely store
    different bytes and saying so is the honest answer.
    """
    r = _git(str(root), "hash-object", "--path", rel, "--", str(path))
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def _blob(src: str, spec: str) -> bytes | None:
    """The raw bytes of one blob, or None if it is not there.

    BYTES, never text. `subprocess(text=True)` applies universal-newline translation, so a
    CRLF file comes back with every \\r silently removed and then compares unequal to the
    identical file on disk. Writing this function in text mode first reported 7 skills as
    drifted here; all 7 were byte-identical and 145 carriage returns had been eaten by the
    comparison itself. A check whose own reader edits the evidence is the defect this file
    exists to stop, so it is pinned by a control below.
    """
    r = subprocess.run(["git", "-C", src, "show", spec], capture_output=True, timeout=120)
    return r.stdout if r.returncode == 0 else None


def pin_distance(src: str, sha: str) -> str:
    """How far the pin sits behind origin/main, as of the last fetch. Informational.

    Never affects the exit code. Without it the check silently blesses a pin of any age,
    which is the opposite failure to the one below and just as quiet.
    """
    r = _git(src, "rev-list", "--count", f"{sha}..origin/main")
    if r.returncode != 0 or not r.stdout.strip().isdigit():
        return ""
    n = int(r.stdout.strip())
    if n == 0:
        return "; pin is level with origin/main as of the last fetch"
    return (f"; pin is {n} commit(s) behind origin/main as of the last fetch — refreshing it "
            f"means re-vendoring, which is a decision, not a side effect")


def check_drift(root: Path, upstream: dict, vendored: list[tuple[str, str]]) -> tuple[list[str], str]:
    """Compare each vendored copy against THE COMMIT THE MANIFEST PINS.

    Returns (drifted, status). Three outcomes, never two: drifted, clean, or NOT CHECKED.
    "ran and found nothing" and "did not run" are different claims and this is exactly the
    distinction vendoring makes it tempting to blur.

    READ THE PIN OUT OF GIT, NEVER THE WORKING TREE. Until 2026-09-23 this compared the
    vendored copy against whatever files happened to be sitting in the upstream checkout,
    then printed the pinned SHA on the same line as though that were the basis. On this
    laptop ~/Pi-Dev-Ops was parked on an abandoned side branch — 54 unmerged commits, 633
    behind main — so the check reported 11 skills as drifted. All 132 were byte-identical
    to the pin and to origin/main. It measured a branch and named a commit.

    A verdict that changes when somebody runs `git checkout` in an unrelated directory is
    not a property of this repository. Same doctrine as escapes_repo() above: decide on
    the thing that travels, not on the state of one machine.
    """
    src = find_upstream()
    if not src:
        return [], ("DRIFT NOT CHECKED: no upstream checkout found. Set PI_DEV_OPS to one "
                    "to compare. This is not a clean result — it is an unrun check.")

    sha = next(iter(upstream.values()), {}).get("sha", "")
    if not sha:
        return [], ("DRIFT NOT CHECKED: the manifest pins no upstream SHA, so there is "
                    "nothing to compare against. This is not a clean result.")
    if _git(src, "cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
        return [], (f"DRIFT NOT CHECKED: {src} does not contain the pinned commit "
                    f"{sha[:12]}. Fetch it there, then re-run. This is not a clean result "
                    f"— it is an unrun check.")

    drifted = []
    for repo_path, up_path in vendored:
        at_pin = parse_tree(_git(src, "ls-tree", "-r", "-z", sha, "--", up_path).stdout)
        if not at_pin:
            drifted.append(f"{repo_path}: gone from upstream at the pin ({up_path})")
            continue

        diffs = []
        seen = set()
        for path_at_pin, (mode, oid) in sorted(at_pin.items()):
            # posixpath, not os.path: git always speaks `/`, and on Windows os.path.relpath
            # would hand back `\` — which `git hash-object --path` then fails to match
            # against .gitattributes, so a nested CRLF file would hash unconverted and read
            # as drift. That is the platform the CRLF handling exists for, so getting the
            # separator wrong would undo the fix exactly where it is needed.
            rel = posixpath.relpath(path_at_pin, up_path)
            seen.add(rel)
            here = root / repo_path / rel
            if not here.is_symlink() and not here.is_file():
                diffs.append(rel + " (at the pin, absent here)")
                continue
            # A regular file replaced by a SYMLINK is the defect this whole file exists to
            # catch, and comparing content would hide it: read_bytes() follows the link, so
            # a link to identical content reads as clean. Compare git's own view instead.
            if mode == "120000":
                if not here.is_symlink():
                    diffs.append(rel + " (a symlink at the pin, a real file here)")
                # os.fsencode so the link target is compared as BYTES. Decoding the blob
                # with errors="replace" would rewrite any non-UTF-8 byte to U+FFFD and
                # report a byte-identical symlink as changed — the reader editing the
                # evidence, which is the fault _blob() exists to avoid.
                elif os.readlink(os.fsencode(here)) != (_blob(src, oid) or b""):
                    diffs.append(rel + " (symlink points somewhere else)")
                continue
            if here.is_symlink():
                diffs.append(rel + " (a real file at the pin, a SYMLINK here — "
                                   "it will not survive a clone on Windows)")
                continue
            if local_oid(root, f"{repo_path}/{rel}", here) != oid:
                diffs.append(rel + " (content differs)")

        base = root / repo_path
        if base.is_dir():
            # followlinks=False so a symlinked subdirectory is NOT descended into; it is
            # reported as itself below. Empty directories are deliberately not reported:
            # git cannot track one, so it can never be "at the pin" and a fresh clone would
            # never produce it — flagging it would be noise no clone can reproduce.
            for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
                for name in list(dirnames) + filenames:
                    p = Path(dirpath) / name
                    # posixpath form, so these keys compare equal to the git-side `rel`
                    # above on Windows too. Two separator conventions in one `seen` set
                    # would make every nested file look like drift from both directions.
                    rel = p.relative_to(base).as_posix()
                    if p.is_symlink() and rel not in seen:
                        diffs.append(rel + " (a SYMLINK here, nothing at the pin)")
                    elif p.is_file() and rel not in seen:
                        diffs.append(rel + " (here, absent at the pin)")

        if diffs:
            diffs.sort()
            drifted.append(f"{repo_path}: " + ", ".join(diffs[:6])
                           + (f" (+{len(diffs) - 6} more)" if len(diffs) > 6 else ""))

    return drifted, (f"drift checked against commit {sha[:12]}, read out of {src}"
                     + pin_distance(src, sha))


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
        # Review round 1, P0: `startswith("..")` also matched a repo-root file literally
        # named `..foo`, which stays inside. Only the `..` path COMPONENT escapes.
        # `link_path` here is the LINK itself, so dirname is `skills/` — one level, not
        # two. Writing these with the refs script's arithmetic made the first draft of
        # this control fail against correct code, which is what the negative cases are for.
        ("skills/a", "../..hidden", False),       # -> `..hidden` at the repo root
        ("skills/a", "../../..hidden", True),     # -> `../..hidden`, genuinely outside
        # Review round 2 (r3), P0: with os.path this pair answered differently on Windows
        # and on POSIX, because os.path IS ntpath there and posixpath here. A verdict that
        # turns on the host OS is the same fault as one that turns on the directory.
        ("skills/a", "..\\..\\outside", True),
        ("skills/a", "..\\inside", False),
        ("skills/a", "C:\\Users\\somebody\\x", True),
        ("skills/a", "./../../outside", True),    # leading ./ must not disguise an escape
        ("skills/a", "./b", False),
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

    # ---- check_drift ---------------------------------------------------------------
    # This function had NO control until 2026-09-23, and it was the one that was wrong:
    # it compared against the upstream WORKING TREE while printing the pinned SHA, so a
    # checkout parked on an unrelated branch reported 11 skills as drifted when all 132
    # matched the pin exactly. Control 3 below is that bug in miniature. It is the only
    # one of these six that fails against the old implementation — the other five hold
    # either way, which is precisely how the defect survived.
    import tempfile

    def upstream_fixture(d: Path, body: bytes = b"pinned\n") -> tuple[Path, str]:
        """An upstream repo pinned at A, then moved on to B on a side branch.

        -> (checkout, pin_sha). SKILL.md holds `body` at A and 'side branch' at HEAD.
        `core.autocrlf=false` so a CRLF fixture stays CRLF in the object store; without it
        the control for \\r handling would be testing git's config, not this code.
        """
        up = d / "upstream"
        (up / "skills" / "demo").mkdir(parents=True)
        run = lambda *a: subprocess.run(["git", "-C", str(up), *a], check=True,
                                        capture_output=True, text=True)
        subprocess.run(["git", "init", "-q", str(up)], check=True, capture_output=True)
        run("config", "user.email", "selftest@example.invalid")
        run("config", "user.name", "selftest")
        run("config", "core.autocrlf", "false")
        (up / "skills" / "demo" / "SKILL.md").write_bytes(body)
        run("add", "-A")
        run("commit", "-q", "-m", "A")
        pin = run("rev-parse", "HEAD").stdout.strip()
        run("checkout", "-q", "-b", "side-branch")
        (up / "skills" / "demo" / "SKILL.md").write_text("side branch\n")
        run("add", "-A")
        run("commit", "-q", "-m", "B")
        return up, pin

    def drift_of(root: Path, up: Path, sha: str) -> list[str]:
        os.environ["PI_DEV_OPS"] = str(up)
        try:
            return check_drift(root, {"pi-dev-ops": {"sha": sha}},
                               [("skills/demo", "skills/demo")])[0]
        finally:
            os.environ.pop("PI_DEV_OPS", None)

    def vendored_copy(d: Path, body: bytes | None, extra: dict[str, str] | None = None) -> Path:
        root = d / "repo"
        (root / "skills" / "demo").mkdir(parents=True, exist_ok=True)
        if body is not None:
            (root / "skills" / "demo" / "SKILL.md").write_bytes(body)
        for name, text in (extra or {}).items():
            (root / "skills" / "demo" / name).write_text(text)
        return root

    with tempfile.TemporaryDirectory() as d:
        up, pin = upstream_fixture(Path(d))
        expect("drift 1: a vendored file differing from the pinned blob is caught",
               drift_of(vendored_copy(Path(d), b"edited locally\n"), up, pin),
               True, "content differs")

    with tempfile.TemporaryDirectory() as d:
        up, pin = upstream_fixture(Path(d))
        expect("drift 2: a vendored file matching the pinned blob is clean",
               drift_of(vendored_copy(Path(d), b"pinned\n"), up, pin), False)

    with tempfile.TemporaryDirectory() as d:
        # THE ONE THAT MATTERS. The upstream working tree says 'side branch'; the pin says
        # 'pinned'; the vendored copy says 'pinned' and is therefore CORRECT. A verdict
        # that changes when somebody runs `git checkout` in another directory is not a
        # property of this repository.
        up, pin = upstream_fixture(Path(d))
        expect("drift 3: the verdict follows the PIN, not the checked-out branch",
               drift_of(vendored_copy(Path(d), b"pinned\n"), up, pin), False)

    with tempfile.TemporaryDirectory() as d:
        up, pin = upstream_fixture(Path(d))
        expect("drift 4: a file here but absent at the pin is caught",
               drift_of(vendored_copy(Path(d), b"pinned\n", {"EXTRA.md": "x"}), up, pin),
               True, "absent at the pin")

    with tempfile.TemporaryDirectory() as d:
        up, pin = upstream_fixture(Path(d))
        expect("drift 5: a file at the pin but absent here is caught",
               drift_of(vendored_copy(Path(d), None), up, pin), True, "absent here")

    with tempfile.TemporaryDirectory() as d:
        # The comparison must not EDIT the evidence on its way in. A CRLF file that is
        # byte-identical either side is clean. Reading blobs in text mode strips every \r
        # and manufactures a difference — which is how the first draft of this fix reported
        # 7 skills as drifted when all 7 matched. 132 of the vendored SKILL.md files in
        # this repo are CRLF, so this is the live case, not a hypothetical one.
        crlf = b"pinned\r\nsecond line\r\n"
        up, pin = upstream_fixture(Path(d), crlf)
        expect("drift 6: a CRLF file identical either side is clean, not 'content differs'",
               drift_of(vendored_copy(Path(d), crlf), up, pin), False)

    with tempfile.TemporaryDirectory() as d:
        # Review round 1, P0: read_bytes() FOLLOWS a symlink, so a vendored file replaced
        # by a link to identical content read as clean. That is the exact defect this
        # script exists to catch, hidden by the comparison meant to catch it.
        up, pin = upstream_fixture(Path(d))
        root = vendored_copy(Path(d), None)
        (Path(d) / "elsewhere.md").write_bytes(b"pinned\n")
        os.symlink(Path(d) / "elsewhere.md", root / "skills" / "demo" / "SKILL.md")
        expect("drift 8: a file replaced by a SYMLINK to identical content is caught",
               drift_of(root, up, pin), True, "SYMLINK here")

    with tempfile.TemporaryDirectory() as d:
        # Review round 1, P0: os.walk puts a symlinked DIRECTORY in dirnames, never in
        # filenames, so iterating filenames alone stepped straight past it.
        up, pin = upstream_fixture(Path(d))
        root = vendored_copy(Path(d), b"pinned\n")
        (Path(d) / "outside-dir").mkdir()
        os.symlink(Path(d) / "outside-dir", root / "skills" / "demo" / "refs")
        expect("drift 9: a symlinked DIRECTORY here and not at the pin is caught",
               drift_of(root, up, pin), True, "SYMLINK here")

    with tempfile.TemporaryDirectory() as d:
        # Review round 1, P0: the mirror image of drift 6. When the LOCAL repo declares
        # eol=crlf (or Windows core.autocrlf, which defaults to TRUE), the working file is
        # CRLF while the stored blob is LF. Comparing working-tree bytes calls that drift.
        # Comparing what git would STORE calls it clean, which is the truth.
        up, pin = upstream_fixture(Path(d), b"pinned\nsecond line\n")        # LF at the pin
        root = vendored_copy(Path(d), b"pinned\r\nsecond line\r\n")          # CRLF on disk
        subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
        (root / ".gitattributes").write_text("* text eol=crlf\n")
        expect("drift 10: a CRLF working copy of an LF blob is clean under eol=crlf",
               drift_of(root, up, pin), False)

    with tempfile.TemporaryDirectory() as d:
        # Review round 2, P0: without -z, git wraps a non-ASCII path in quotes with octal
        # escapes (core.quotePath), so the name never matches anything on disk and one
        # identical file is reported twice — absent here, AND present here but not at the
        # pin. A named file, not a hypothetical: skills carry accented filenames.
        up, pin = upstream_fixture(Path(d))
        run = lambda *a: subprocess.run(["git", "-C", str(up), *a], check=True,
                                        capture_output=True, text=True)
        run("checkout", "-q", "-b", "with-accent", pin)
        (up / "skills" / "demo" / "café.md").write_bytes(b"accented\n")
        run("add", "-A")
        run("commit", "-q", "-m", "accented filename")
        pin2 = run("rev-parse", "HEAD").stdout.strip()
        run("checkout", "-q", "side-branch")
        root = vendored_copy(Path(d), b"pinned\n", {"café.md": "accented\n"})
        expect("drift 12: a non-ASCII filename identical either side is clean, not quoted",
               drift_of(root, up, pin2), False)

    with tempfile.TemporaryDirectory() as d:
        # Review round 2, P0: decoding the blob with errors="replace" rewrites any
        # non-UTF-8 byte to U+FFFD, so a byte-identical symlink reads as "points somewhere
        # else" — the reader editing the evidence, the fault _blob() exists to avoid.
        up, _ = upstream_fixture(Path(d))
        run = lambda *a: subprocess.run(["git", "-C", str(up), *a], check=True,
                                        capture_output=True, text=True)
        target = b"weird-\xff\xfe-target"
        os.symlink(os.fsdecode(target), up / "skills" / "demo" / "link")
        run("add", "-A")
        run("commit", "-q", "-m", "symlink with non-utf8 target")
        pin2 = run("rev-parse", "HEAD").stdout.strip()
        root = vendored_copy(Path(d), b"side branch\n")
        os.symlink(os.fsdecode(target), root / "skills" / "demo" / "link")
        got = drift_of(root, up, pin2)
        ok = not any("points somewhere else" in g for g in got)
        print(f"{'ok  ' if ok else 'FAIL'}  drift 13: a symlink with a non-UTF-8 target is "
              f"compared as bytes, not reported as moved")
        failed += 0 if ok else 1

    # Review round 2, P0: on Windows os.path.relpath returns backslashes, and
    # `git hash-object --path` then matches no .gitattributes rule, so a nested CRLF file
    # hashes unconverted and reads as drift — undoing the CRLF fix on the one platform it
    # exists for. Controlled by asserting the arithmetic directly, because this runner
    # cannot produce a backslash separator. Stated as a limit rather than left implied.
    # PINS THE SOURCE TEXT, deliberately. On macOS and Linux os.path IS posixpath, so a
    # behavioural control cannot tell the two apart — swapping posixpath.relpath back to
    # os.path.relpath survives every other control on this runner while breaking Windows,
    # the one platform the CRLF handling exists for. An untestable-here claim needs the
    # source pinned, not an assertion that passes either way.
    # The needles are ASSEMBLED, never written out whole. A literal needle appears in the
    # source as itself, so the control matches its own text and passes no matter what the
    # code above does — which is exactly what the first draft of this control did, and it
    # survived both separator mutants while looking green.
    _src = Path(__file__).read_text()
    _posix_ok = (("rel = " + "posixpath" + ".relpath(path_at_pin, up_path)") in _src
                 and ("rel = " + "p.relative_to(base)" + ".as_posix()") in _src)
    print(f"{'ok  ' if _posix_ok else 'FAIL'}  drift 14: both sides derive the relative "
          f"path in POSIX form (source-pinned; not reproducible on this OS)")
    failed += 0 if _posix_ok else 1

    with tempfile.TemporaryDirectory() as d:
        # Review round 3 (r4), P1: git emits RAW BYTES, and subprocess(text=True) decodes
        # them strictly, so output carrying a byte sequence that is not valid UTF-8 raised
        # UnicodeDecodeError and took the whole check down. A check that crashes on one
        # filename reports nothing about the other 131 skills either.
        #
        # THIS ONE CANNOT BE BEHAVIOURAL ON THIS MACHINE, and saying so is the point.
        # Two fixtures were tried and BOTH were controls that could not fail:
        #   - a non-UTF-8 FILENAME: APFS refuses to create one (OSError 92, "Illegal byte
        #     sequence"). The case is reachable only on the Linux runner, which is exactly
        #     where it would bite.
        #   - a non-UTF-8 COMMIT MESSAGE: git re-encodes it, emitting valid UTF-8. Proven
        #     by reading the bytes: 0xFF came back as 0xC3 0xBF.
        # So the source is pinned instead. A control that cannot go red is not a control,
        # and presenting one as coverage is the fault this file exists to stop.
        # The needle is assembled, never written whole, or it matches its own text.
        _src = Path(__file__).read_text()
        _dec_ok = ('errors=' + '"surrogateescape", ' + 'timeout=120') in _src
        print(f"{'ok  ' if _dec_ok else 'FAIL'}  drift 15: git output is decoded leniently, "
              f"so one odd filename cannot crash the whole check (source-pinned)")
        failed += 0 if _dec_ok else 1

    with tempfile.TemporaryDirectory() as d:
        # An unknown pin must be NOT CHECKED — never a pass, never a fail. A checkout that
        # cannot answer the question has not answered it.
        up, _ = upstream_fixture(Path(d))
        root = vendored_copy(Path(d), b"pinned\n")
        os.environ["PI_DEV_OPS"] = str(up)
        try:
            absent = "0" * 40
            got, status = check_drift(root, {"pi-dev-ops": {"sha": absent}},
                                      [("skills/demo", "skills/demo")])
        finally:
            os.environ.pop("PI_DEV_OPS", None)
        ok = not got and "DRIFT NOT CHECKED" in status
        print(f"{'ok  ' if ok else 'FAIL'}  drift 11: a pin the checkout does not have is "
              f"NOT CHECKED, not clean")
        failed += 0 if ok else 1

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
