#!/usr/bin/env python3
"""Run the release gate from a verified, read-only copy of published code (UNI-3944).

WHY. Every gate caller ran the live ~/.claude working tree. When that tree was conflicted or
half-merged, the gate code that ran changed with it: a half-merged bot_receipt.py crashed the
MacBook PR shepherd for four days (UNI-3575), and conflict markers in pr_release_gate.py make
Python exit 1, which a Claude Code hook treats as "carry on". This tool cuts the gate from a
COMMIT (`git archive` reads the object database, so working-tree edits and conflict markers
cannot reach it), checks it, seals it read-only and runs callers from it.

Commands (root defaults to ~/.claude-release, repo to ~/.claude, ref to origin/main):
  cut     [--repo R] [--ref REF] [--root D]  copy REF's gate files to D/<sha>, check, promote
  install [--repo R] [--ref REF] [--root D]  cut, then put this tool, taken from the verified
                                             copy, at D/release_copy.py (the stable launcher)
  verify  [--root D] [--sha SHA]             exit 0 only when the copy matches its manifest
  status  [--repo R] [--ref REF] [--root D]  installed SHA, published SHA, how far behind
  run     [--root D] <path> [args...]        run <path> (a .py or .sh in the copy) from the
                                             current copy; if it no longer verifies, from the
                                             previous one; with neither, exit 3 and run nothing

A copy is promoted only after every .py compiles, every .json parses and no .sh holds a
conflict marker, so a broken commit never becomes current. Promotion replaces a one-line
`current` file atomically (a file, not a symlink: Windows symlinks need privileges) and keeps
the one before it in `previous`. Concurrent cuts stage in unique folders, and a rename that
loses a race keeps the winner, which must verify.

Agents testing an unmerged gate change still run that worktree's own scripts by hand; such
runs never move `current`. Repair when `run` exits 3, from any terminal:
  python3 ~/.claude/skills/pr-release-gate/scripts/release_copy.py install
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

PATHS = ("skills/pr-release-gate", "hooks/lib", "skills/engineering-requirements")
SELF = "skills/pr-release-gate/scripts/release_copy.py"
MANIFEST = "MANIFEST.json"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
CONFLICT_RE = re.compile(r"^(<{7}|>{7})( |$)", re.M)
NO_COPY = 3


class CopyError(Exception):
    pass


def git(repo: Path, *args: str, binary: bool = False):
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=not binary)
    if result.returncode != 0:
        err = result.stderr if not binary else result.stderr.decode("utf-8", "replace")
        raise CopyError(f"git {args[0]} failed: {err.strip()[:300]}")
    return result.stdout


def resolve(repo: Path, ref: str) -> str:
    sha = git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()
    if not SHA_RE.match(sha):
        raise CopyError(f"{ref} did not resolve to a commit SHA")
    return sha


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


def listing(base: Path) -> dict[str, str]:
    """Every entry under base except the manifest: file -> sha256, link -> its target."""
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(base):
        here = Path(dirpath)
        for name in list(dirnames):
            if (here / name).is_symlink():
                out[(here / name).relative_to(base).as_posix()] = "link:" + os.readlink(here / name)
                dirnames.remove(name)
        for name in filenames:
            path = here / name
            rel = path.relative_to(base).as_posix()
            if rel == MANIFEST:
                continue
            out[rel] = "link:" + os.readlink(path) if path.is_symlink() else digest(path)
    return out


def verify(root: Path, sha: str) -> tuple[bool, str]:
    if not SHA_RE.match(sha or ""):
        return False, "not a commit SHA"
    base = root / sha
    try:
        manifest = json.loads((base / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"manifest unreadable ({exc.__class__.__name__})"
    if manifest.get("sha") != sha:
        return False, "manifest names another commit"
    found = listing(base)
    if found != manifest.get("files"):
        changed = sorted(set(found) ^ set(manifest.get("files") or {})) or sorted(
            k for k in found if found[k] != manifest["files"].get(k))
        return False, f"does not match its manifest: {', '.join(changed[:3])}"
    return True, "verified"


def check_tree(base: Path) -> None:
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(base).as_posix()
        try:
            if path.suffix == ".py":
                compile(path.read_bytes(), rel, "exec", dont_inherit=True)
            elif path.suffix == ".json":
                json.loads(path.read_text(encoding="utf-8"))
            elif path.suffix == ".sh" and CONFLICT_RE.search(path.read_text(encoding="utf-8")):
                raise CopyError(f"{rel} holds a conflict marker")
        except (SyntaxError, ValueError) as exc:
            raise CopyError(f"{rel} does not compile or parse ({exc.__class__.__name__}); "
                            "this commit is not promoted") from None


def extract(data: bytes, stage: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar.getmembers():
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts:
                raise CopyError(f"archive entry outside the copy: {member.name}")
            if member.issym() or member.islnk():
                raise CopyError(f"archive holds a link, which a copy does not carry: {member.name}")
        try:
            tar.extractall(stage, filter="data")
        except TypeError:  # Python without extraction filters; names were checked above
            tar.extractall(stage)


def seal(base: Path) -> None:
    for dirpath, _dirs, filenames in os.walk(base, topdown=False):
        for name in filenames:
            os.chmod(Path(dirpath) / name, 0o444)
        os.chmod(dirpath, 0o555)


def remove_tree(path: Path) -> None:
    for dirpath, _dirs, _files in os.walk(path):
        os.chmod(dirpath, 0o700)
    for dirpath, dirnames, filenames in os.walk(path, topdown=False):
        for name in filenames:
            target = Path(dirpath) / name
            if not target.is_symlink():
                os.chmod(target, 0o600)
            target.unlink()
        for name in dirnames:
            target = Path(dirpath) / name
            target.unlink() if target.is_symlink() else target.rmdir()
    path.rmdir()


def atomic_write(path: Path, data: str | bytes, mode: int = 0o644) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data.encode("utf-8") if isinstance(data, str) else data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        if path.exists():
            os.chmod(path, 0o644)  # Windows refuses to replace a read-only file
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_pointer(root: Path, name: str) -> str:
    try:
        return (root / name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def cut(repo: Path, ref: str, root: Path) -> str:
    sha = resolve(repo, ref)
    root.mkdir(parents=True, exist_ok=True)
    dest = root / sha
    if not dest.exists():
        stage = Path(tempfile.mkdtemp(prefix=f".stage-{sha[:12]}-", dir=root))
        try:
            extract(git(repo, "archive", "--format=tar", sha, "--", *PATHS, binary=True), stage)
            check_tree(stage)
            files = listing(stage)
            (stage / MANIFEST).write_text(json.dumps({"sha": sha, "paths": list(PATHS), "files": files},
                                                     indent=1, sort_keys=True), encoding="utf-8")
            seal(stage)
            try:
                os.rename(stage, dest)
            except OSError:
                if not dest.exists():
                    raise
        finally:
            if stage.exists():
                remove_tree(stage)
    ok, why = verify(root, sha)
    if not ok:
        raise CopyError(f"{dest} exists but {why}; it was not used. Move it aside and cut again.")
    old = read_pointer(root, "current")
    if old != sha:
        if old:
            atomic_write(root / "previous", old + "\n")
        atomic_write(root / "current", sha + "\n")
    return sha


def install(repo: Path, ref: str, root: Path) -> str:
    sha = cut(repo, ref, root)
    launcher = (root / sha / SELF).read_bytes()
    atomic_write(root / "release_copy.py", launcher, mode=0o555)
    return sha


def usable_copy(root: Path) -> tuple[str, str]:
    """(sha, note) of the copy to run: current if it verifies, else previous, else ("", why)."""
    reasons = []
    for name in ("current", "previous"):
        sha = read_pointer(root, name)
        if not sha:
            reasons.append(f"{name}: none")
            continue
        ok, why = verify(root, sha)
        if ok:
            note = "" if name == "current" else (
                f"release_copy: current copy refused ({reasons[-1]}); running previous {sha[:12]}")
            return sha, note
        reasons.append(f"{name} {sha[:12]}: {why}")
    return "", "; ".join(reasons)


def run(root: Path, rel: str, args: list[str]) -> int:
    parts = PurePosixPath(rel).parts
    if (not rel or PurePosixPath(rel).is_absolute() or ".." in parts
            or not any(rel.startswith(p + "/") for p in PATHS) or not rel.endswith((".py", ".sh"))):
        print(f"release_copy: refused path {rel!r}: only a .py or .sh inside {', '.join(PATHS)}",
              file=sys.stderr)
        return NO_COPY
    sha, note = usable_copy(root)
    if not sha:
        print(f"release_copy: no verified release copy under {root} ({note}); nothing was run. "
              f"Repair: python3 ~/.claude/{SELF} install", file=sys.stderr)
        return NO_COPY
    if note:
        print(note, file=sys.stderr)
    manifest = json.loads((root / sha / MANIFEST).read_text(encoding="utf-8"))
    if rel not in manifest["files"]:
        print(f"release_copy: {rel} is not in copy {sha[:12]}; nothing was run", file=sys.stderr)
        return NO_COPY
    target = str(root / sha / rel)
    cmd = [sys.executable, target, *args] if rel.endswith(".py") else ["/bin/bash", target, *args]
    env = dict(os.environ, RELEASE_COPY_SHA=sha)
    env.setdefault("PYTHONPYCACHEPREFIX", str(root / ".pycache"))  # never write into the copy
    if os.name == "posix":
        os.execve(cmd[0], cmd, env)  # the job's signals and process group stay with the gate
    return subprocess.call(cmd, env=env)


def status(repo: Path, ref: str, root: Path) -> int:
    current = read_pointer(root, "current")
    ok, why = verify(root, current) if current else (False, "no copy")
    print(f"installed: {current or 'none'} ({why})")
    try:
        published = resolve(repo, ref)
        print(f"published {ref}: {published}")
        if current and current != published:
            behind = git(repo, "rev-list", "--count", f"{current}..{published}").strip()
            print(f"behind: {behind} commit(s); run `release_copy.py install` to advance")
    except CopyError as exc:
        print(f"published {ref}: unreadable ({exc})")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    home = Path.home()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("cut", "install", "status", "verify", "run"):
        p = sub.add_parser(name)
        p.add_argument("--root", type=Path, default=home / ".claude-release")
        if name in ("cut", "install", "status"):
            p.add_argument("--repo", type=Path, default=home / ".claude")
            p.add_argument("--ref", default="origin/main")
        if name == "verify":
            p.add_argument("--sha")
        if name == "run":
            p.add_argument("path")
            p.add_argument("args", nargs=argparse.REMAINDER)
    opts = parser.parse_args(argv)
    try:
        if opts.command == "run":
            return run(opts.root, opts.path, opts.args)
        if opts.command == "verify":
            sha = opts.sha or read_pointer(opts.root, "current")
            ok, why = verify(opts.root, sha)
            print(f"{sha or 'none'}: {why}")
            return 0 if ok else 1
        if opts.command == "status":
            return status(opts.repo, opts.ref, opts.root)
        sha = (install if opts.command == "install" else cut)(opts.repo, opts.ref, opts.root)
        print(f"release_copy: {opts.command} {sha} -> {opts.root / sha}")
        return 0
    except (CopyError, OSError) as exc:
        print(f"release_copy: {opts.command} refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
