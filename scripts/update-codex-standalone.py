#!/usr/bin/env python3
"""Update the Codex CLI on a machine with the "standalone" install layout (UNI-3934).

`codex update` refuses on this layout ("Could not detect the Codex installation method"), so
new models stay hidden until someone repeats the steps by hand. This script does exactly the
steps that worked by hand on 13/12/2026, and refuses on anything it cannot prove:

    <root>/current -> <root>/releases/<version>-<target>   (the live release)
    <bin-link>     -> <root>/current/bin/codex             (normally ~/.local/bin/codex)

Modes
    --check      report the installed and latest stable version. No downloads, no writes.
    (default)    download, check the sha256, extract safely, check signatures, then switch
                 `current` atomically. The old release is kept.
    --rollback   switch `current` back to the release recorded by the last update. Offline.

Exit codes: 0 done or nothing to do, 1 refused (reason printed, `current` untouched), 3 --check
only: not applicable here (unsupported platform or layout, tools missing, GitHub unreachable).
bootstrap.sh reads exit 3 as "declined on purpose", so a skip never fails bootstrap.

All gh / codesign / binary calls go through a Runner object. Tests pass a fake one, so no test
touches the network, the real install or the real ~/.local/bin. Python standard library only.
"""
import argparse
import fcntl
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone

REPO = "openai/codex"
TAG_RE = re.compile(r"^rust-v(\d+\.\d+\.\d+)$")  # stable only: no -alpha / -rc suffix
VERSION_RE = re.compile(r"\b(\d+\.\d+\.\d+)\b")
DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
STATE_FILE = "update-state.json"
LOCK_FILE = ".update-codex.lock"
TARGETS = {("darwin", "arm64"): "aarch64-apple-darwin", ("darwin", "x86_64"): "x86_64-apple-darwin"}
EXIT_REFUSED, EXIT_SKIP = 1, 3


class Refusal(Exception):
    """A reason to stop with the install untouched."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Runner:
    """The only place that talks to gh, codesign or an installed binary."""

    def require_tools(self):
        for tool in ("gh", "codesign"):
            if shutil.which(tool) is None:
                raise Refusal("%s is not installed or not on PATH" % tool)

    def _run(self, argv, what, timeout=600):
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Refusal("%s failed: %s" % (what, exc))

    def latest_release(self):
        res = self._run(["gh", "api", "repos/%s/releases/latest" % REPO], "gh api", timeout=30)
        if res.returncode != 0:
            raise Refusal("could not read the latest release from GitHub: %s" % res.stderr.strip()[:200])
        try:
            return json.loads(res.stdout)
        except ValueError:
            raise Refusal("GitHub returned something that is not JSON")

    def download(self, tag, asset, dest_dir):
        res = self._run(["gh", "release", "download", tag, "-R", REPO, "-p", asset, "-D", dest_dir],
                        "gh release download")
        path = os.path.join(dest_dir, asset)
        if res.returncode != 0 or not os.path.isfile(path):
            raise Refusal("download of %s failed: %s" % (asset, res.stderr.strip()[:200]))
        return path

    def codesign_verify(self, path):
        res = self._run(["codesign", "--verify", "--strict", path], "codesign --verify")
        if res.returncode != 0:
            raise Refusal("signature check failed for %s: %s" % (path, res.stderr.strip()[:200]))

    def codesign_team(self, path):
        res = self._run(["codesign", "-dv", "--verbose=4", path], "codesign -dv")
        match = re.search(r"^TeamIdentifier=(\S+)", res.stderr + res.stdout, re.M)
        team = match.group(1) if match else ""
        return "" if team == "not" else team  # "TeamIdentifier=not set" on an ad-hoc signature

    def binary_version(self, path):
        res = self._run([path, "--version"], "codex --version")
        found = VERSION_RE.search(res.stdout + res.stderr)
        return found.group(1) if res.returncode == 0 and found else ""


# ---------------------------------------------------------------- layout


def parse_version(text):
    return tuple(int(p) for p in text.split("."))


def abs_link_target(link):
    target = os.readlink(link)
    if not os.path.isabs(target):
        target = os.path.join(os.path.dirname(link), target)
    return os.path.normpath(target)


def same_place(path_a, path_b):
    """Same parent folder (links resolved) and same final name."""
    return (os.path.realpath(os.path.dirname(path_a)) == os.path.realpath(os.path.dirname(path_b))
            and os.path.basename(path_a) == os.path.basename(path_b))


def target_triple(system, machine):
    triple = TARGETS.get((system, machine))
    if not triple:
        raise Refusal("unsupported platform %s/%s: only the macOS standalone layout is handled" % (system, machine))
    return triple


def resolve_root(root, bin_link):
    """The install root: given, or read from the bin link's target (<root>/current/bin/codex)."""
    if root:
        return os.path.realpath(root)
    if not os.path.islink(bin_link):
        raise Refusal("%s is not a symlink, so this is not the standalone layout" % bin_link)
    target = abs_link_target(bin_link)
    tail = os.sep + os.path.join("current", "bin", "codex")
    if not target.endswith(tail):
        raise Refusal("%s points to %s, not <root>/current/bin/codex: not the standalone layout (unexpected link)"
                      % (bin_link, target))
    return os.path.realpath(target[:-len(tail)])


def read_package(release_dir, triple, expect_version=None, check_name=True):
    """Validate one release folder (installed or staged) and return its package metadata."""
    if os.path.islink(release_dir) or not os.path.isdir(release_dir):
        raise Refusal("release folder %s is missing or is a link" % release_dir)
    meta_path = os.path.join(release_dir, "codex-package.json")
    try:
        with open(meta_path, encoding="utf-8") as fh:
            meta = json.load(fh)
    except (OSError, ValueError):
        raise Refusal("%s is missing or not valid JSON" % meta_path)
    if not isinstance(meta, dict) or meta.get("layoutVersion") != 1 or meta.get("variant") != "codex" \
            or meta.get("entrypoint") != "bin/codex" or meta.get("target") != triple:
        raise Refusal("%s does not describe a supported codex package for %s" % (meta_path, triple))
    version = str(meta.get("version", ""))
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or (expect_version and version != expect_version):
        raise Refusal("%s has version %r, expected %s" % (meta_path, version, expect_version or "a x.y.z version"))
    if check_name and os.path.basename(release_dir) != "%s-%s" % (version, triple):
        raise Refusal("release folder name %s does not match its package metadata" % os.path.basename(release_dir))
    binary = os.path.join(release_dir, "bin", "codex")
    if os.path.islink(binary) or not os.path.isfile(binary):
        raise Refusal("%s is not a regular file" % binary)
    return meta


def inspect_layout(root, bin_link, triple):
    """Validate the whole layout. Returns (current release folder, installed version)."""
    releases = os.path.join(root, "releases")
    current = os.path.join(root, "current")
    if not os.path.isdir(root) or os.path.islink(releases) or not os.path.isdir(releases):
        raise Refusal("%s has no releases folder: not the standalone layout" % root)
    if not os.path.islink(bin_link):
        raise Refusal("%s is not a symlink, so this is not the standalone layout" % bin_link)
    if not same_place(abs_link_target(bin_link), os.path.join(current, "bin", "codex")):
        raise Refusal("%s does not point at %s/bin/codex (unexpected link, e.g. a package manager)"
                      % (bin_link, current))
    if not os.path.islink(current):
        raise Refusal("%s is not a symlink" % current)
    target = abs_link_target(current)
    if not same_place(target, os.path.join(releases, os.path.basename(target))):
        raise Refusal("%s points outside %s (%s)" % (current, releases, target))
    if not os.path.isdir(target):
        raise Refusal("%s is a broken link" % current)
    release = os.path.join(releases, os.path.basename(target))
    meta = read_package(release, triple)
    link = os.path.join(release, "codex")
    if not os.path.islink(link) or os.readlink(link) != "bin/codex":
        raise Refusal("%s is not a link to bin/codex" % link)
    return release, meta["version"]


# ---------------------------------------------------------------- archive


def check_members(tar, dest):
    """Refuse an archive that could write outside `dest`. Returns the members to extract."""
    dest = os.path.realpath(dest)
    safe = []
    for member in tar.getmembers():
        name = member.name
        if os.path.isabs(name) or ".." in name.split("/") or "\\" in name:
            raise Refusal("unsafe archive member name %r" % name)
        if os.path.normpath(name) == ".":
            continue
        if not (member.isfile() or member.isdir() or member.issym()):
            raise Refusal("unsafe archive member %r: only files, folders and links are allowed" % name)
        if member.issym():
            resolved = os.path.normpath(os.path.join(dest, os.path.dirname(name), member.linkname))
            if os.path.isabs(member.linkname) or not (resolved == dest or resolved.startswith(dest + os.sep)):
                raise Refusal("unsafe archive link %r -> %r leaves the folder" % (name, member.linkname))
        safe.append(member)
    return safe


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------- switching and state


def switch_current(root, release_dir):
    """Atomically repoint `current`: build a new link beside it, then rename it over the old one."""
    tmp = os.path.join(root, ".current.new")
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(release_dir, tmp)
    os.replace(tmp, os.path.join(root, "current"))


def write_state(root, previous, new):
    tmp = os.path.join(root, STATE_FILE + ".tmp")
    record = {"previous": previous, "next": new, "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, os.path.join(root, STATE_FILE))


def read_state(root):
    path = os.path.join(root, STATE_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
        if not all(isinstance(state.get(k), str) and state[k] and os.path.basename(state[k]) == state[k]
                   and not state[k].startswith(".") for k in ("previous", "next")):
            raise ValueError
        return state
    except (OSError, ValueError, AttributeError):
        raise Refusal("no valid update record at %s: nothing to roll back to" % path)


class UpdateLock:
    """One update or rollback at a time. flock is dropped by the OS if the process dies."""

    def __init__(self, root):
        self.path = os.path.join(root, LOCK_FILE)
        self.fd = None

    def __enter__(self):
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.fd)
            self.fd = None
            raise Refusal("another update is running (lock held on %s)" % self.path)
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)
        return False


# ---------------------------------------------------------------- modes


def latest_stable(runner):
    rel = runner.latest_release()
    tag = str(rel.get("tag_name", ""))
    match = TAG_RE.match(tag)
    if not match or rel.get("draft") or rel.get("prerelease"):
        raise Refusal("latest release %r is not a stable rust-vX.Y.Z release" % tag)
    return tag, match.group(1), rel


def do_check(root, bin_link, triple, runner, out):
    _, installed = inspect_layout(root, bin_link, triple)
    runner.require_tools()
    _, latest, _ = latest_stable(runner)
    if parse_version(latest) > parse_version(installed):
        out("codex %s installed; %s is available. Run this script without --check to update." % (installed, latest))
    else:
        out("codex %s installed; up to date (latest stable is %s)." % (installed, latest))


def build_release(root, triple, runner, tag, latest, asset, want_sha, old_bin, final_dir):
    """Download, check, extract and verify into a staging folder, then move it to `final_dir`."""
    releases = os.path.join(root, "releases")
    with tempfile.TemporaryDirectory(prefix=".codex-download-", dir=root) as dl:
        archive = runner.download(tag, asset, dl)
        if sha256_of(archive) != want_sha:
            raise Refusal("sha256 of %s does not match the release digest; nothing was extracted" % asset)
        staging = tempfile.mkdtemp(prefix=".staging-", dir=releases)
        try:
            with tarfile.open(archive, "r:gz") as tar:
                members = check_members(tar, staging)
                tar.extractall(staging, members=members, filter="data") if hasattr(tarfile, "data_filter") \
                    else tar.extractall(staging, members=members)
            read_package(staging, triple, expect_version=latest, check_name=False)
            link = os.path.join(staging, "codex")
            if os.path.lexists(link):
                os.unlink(link)
            os.symlink("bin/codex", link)
            new_bin = os.path.join(staging, "bin", "codex")
            os.chmod(new_bin, os.stat(new_bin).st_mode | 0o111)
            runner.codesign_verify(old_bin)
            runner.codesign_verify(new_bin)
            old_team, new_team = runner.codesign_team(old_bin), runner.codesign_team(new_bin)
            if not old_team or not new_team or old_team != new_team:
                raise Refusal("signing team differs or is missing (installed %r, new %r)" % (old_team, new_team))
            got = runner.binary_version(new_bin)
            if got != latest:
                raise Refusal("new binary reports version %r, expected %s" % (got, latest))
            os.rename(staging, final_dir)
            staging = None
        finally:
            if staging is not None and os.path.isdir(staging) and not os.path.islink(staging):
                shutil.rmtree(staging, ignore_errors=True)


def do_update(root, bin_link, triple, runner, out):
    current_dir, installed = inspect_layout(root, bin_link, triple)
    runner.require_tools()
    tag, latest, rel = latest_stable(runner)
    if parse_version(latest) <= parse_version(installed):
        out("codex %s installed; nothing newer than %s. No change." % (installed, latest))
        return
    asset = "codex-package-%s.tar.gz" % triple
    found = [a for a in rel.get("assets", []) if isinstance(a, dict) and a.get("name") == asset]
    if len(found) != 1:
        raise Refusal("release %s has no single asset named %s" % (tag, asset))
    match = DIGEST_RE.match(str(found[0].get("digest") or ""))
    if not match:
        raise Refusal("release asset %s has no sha256 digest to check against" % asset)
    final_name = "%s-%s" % (latest, triple)
    final_dir = os.path.join(root, "releases", final_name)
    if os.path.lexists(final_dir):
        raise Refusal("%s already exists but is not the live release; inspect it by hand" % final_dir)
    with UpdateLock(root):
        build_release(root, triple, runner, tag, latest, asset, match.group(1),
                      os.path.join(current_dir, "bin", "codex"), final_dir)
        previous = os.path.basename(current_dir)
        write_state(root, previous, final_name)
        switch_current(root, final_dir)
        if runner.binary_version(os.path.join(root, "current", "bin", "codex")) != latest:
            switch_current(root, current_dir)
            raise Refusal("the new release did not run from `current`; reverted to %s" % previous)
    out("updated codex %s -> %s. Previous release kept: %s" % (installed, latest, previous))


def do_rollback(root, bin_link, triple, runner, out):
    current_dir, installed = inspect_layout(root, bin_link, triple)
    state = read_state(root)
    runner.require_tools()
    with UpdateLock(root):
        left = os.path.basename(current_dir)
        if left != state["next"]:
            raise Refusal("current is %s, not %s, the release the last update installed" % (left, state["next"]))
        target = os.path.join(root, "releases", state["previous"])
        meta = read_package(target, triple)
        if os.path.basename(target) != state["previous"]:
            raise Refusal("recorded previous release %s is not valid" % state["previous"])
        binary = os.path.join(target, "bin", "codex")
        runner.codesign_verify(binary)
        if runner.binary_version(binary) != meta["version"]:
            raise Refusal("recorded previous release does not run as version %s" % meta["version"])
        write_state(root, left, state["previous"])
        switch_current(root, target)
    out("rolled back codex %s -> %s. The release you left is kept: %s" % (installed, meta["version"], left))


def main(argv=None, runner=None, system=None, machine=None, out=print, err=None):
    err = err or (lambda msg: print(msg, file=sys.stderr))
    parser = argparse.ArgumentParser(description="Update the standalone Codex CLI install safely.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="report only; no downloads, no writes")
    mode.add_argument("--rollback", action="store_true", help="restore the release recorded by the last update")
    parser.add_argument("--root", help="standalone install folder (default: read from the bin link)")
    parser.add_argument("--bin-link", default=os.path.expanduser("~/.local/bin/codex"))
    args = parser.parse_args(argv)
    runner = runner or Runner()
    try:
        triple = target_triple(system or sys.platform, machine or platform.machine())
        root = resolve_root(args.root, args.bin_link)
        action = do_check if args.check else do_rollback if args.rollback else do_update
        action(root, args.bin_link, triple, runner, out)
        return 0
    except Refusal as refusal:
        if args.check:
            out("codex update check skipped: %s" % refusal.reason)
            return EXIT_SKIP
        err("REFUSED: %s. `current` was not switched." % refusal.reason)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
