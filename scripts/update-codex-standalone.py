#!/usr/bin/env python3
"""Update the Codex CLI on a machine with the "standalone" install layout (UNI-3934).

`codex update` refuses on this layout ("Could not detect the Codex installation method"), so new
models stay hidden until someone updates by hand. This script does not install anything itself.
Codex's own installer (scripts/install/install.sh in openai/codex) already verifies the archive,
holds the install lock and keeps `current`, auto-update-version and selection-history consistent.
Re-implementing that drifts from it, so this script only:

  1. validates the layout:
         <codex-home>/packages/standalone/current -> releases/<version>-<target>
         <bin-link> (normally ~/.local/bin/codex) -> <root>/current/bin/codex
  2. fetches install.sh from openai/codex at the exact release tag being installed,
  3. runs it with --release VERSION, pointed at that layout, and
  4. confirms `current` and `codex --version` now say VERSION.

Modes
    --check             report the installed and latest stable version. No downloads, no writes.
    (default)           install the latest stable release.
    --rollback VERSION  install an older VERSION that already has a folder in releases/.

Exit codes: 0 done or nothing to do, 1 refused or the installer failed (its message is printed),
3 --check only: not applicable here (unsupported platform or layout, gh missing, GitHub unreachable).
bootstrap.sh reads exit 3 as "declined on purpose", so a skip never fails bootstrap.

gh and the installer run through a Runner object. Tests pass a fake one, so no test touches the
network, the real install or the real ~/.local/bin. Nothing here is POSIX-only at import time
(native Windows must reach the platform check and exit 3). Python standard library only.
"""
import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile

REPO = "openai/codex"
INSTALLER_PATH = "scripts/install/install.sh"
# One bounded version pattern, used wherever a version is read (tag, argument, folder, manifest, --version).
VERSION = r"\d{1,6}\.\d{1,6}\.\d{1,6}"
VERSION_FULL_RE = re.compile(VERSION)
BINARY_VERSION_RE = re.compile(r"codex-cli (%s)" % VERSION)  # the whole of `codex --version`, stable only
TAG_RE = re.compile(r"rust-v(%s)" % VERSION)  # stable only: no -alpha / -rc suffix
TARGETS = {("darwin", "arm64"): "aarch64-apple-darwin", ("darwin", "x86_64"): "x86_64-apple-darwin"}
# The installer reads many CODEX_* switches (some make it exit 0 without installing). It gets none
# from the parent: every CODEX_* variable is dropped and only these four are set.
EXIT_REFUSED, EXIT_SKIP = 1, 3


class Refusal(Exception):
    """A reason to stop. The message is shown to the person as it is."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Runner:
    """The only place that talks to gh or runs a program."""

    def require_tools(self):
        if shutil.which("gh") is None:
            raise Refusal("gh is not installed or not on PATH")

    def _run(self, argv, what, timeout, env=None):
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Refusal("%s failed: %s" % (what, exc))

    def latest_release(self):
        res = self._run(["gh", "api", "repos/%s/releases/latest" % REPO], "gh api", 30)
        if res.returncode != 0:
            raise Refusal("could not read the latest release from GitHub: %s" % res.stderr.strip()[:200])
        try:
            return json.loads(res.stdout)
        except ValueError:
            raise Refusal("GitHub returned something that is not JSON")

    def fetch_installer(self, tag):
        res = self._run(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                         "repos/%s/contents/%s?ref=%s" % (REPO, INSTALLER_PATH, tag)], "gh api (install.sh)", 60)
        if res.returncode != 0 or not res.stdout.strip():
            raise Refusal("could not fetch %s at %s: %s" % (INSTALLER_PATH, tag, res.stderr.strip()[:200] or "empty reply"))
        return res.stdout

    def run_installer(self, script_path, version, env):
        res = self._run(["sh", str(script_path), "--release", version], "the Codex installer", 900, env=env)
        return res.returncode, (res.stdout + res.stderr).strip()

    def binary_version(self, path):
        res = self._run([path, "--version"], "codex --version", 60)
        found = BINARY_VERSION_RE.fullmatch(res.stdout.strip())
        return found.group(1) if res.returncode == 0 and found else ""


# ---------------------------------------------------------------- layout


def parse_version(text):
    if not isinstance(text, str) or not VERSION_FULL_RE.fullmatch(text):
        raise Refusal("%r is not a version like 0.177.0" % (text if isinstance(text, str) and len(text) < 40 else "that"))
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


def read_package(release_dir, triple):
    """Validate one installed release folder and return its package metadata."""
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
    if not VERSION_FULL_RE.fullmatch(version):
        raise Refusal("%s has no usable version" % meta_path)
    if os.path.basename(release_dir) != "%s-%s" % (version, triple):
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


def resolve_codex_home(root, override):
    """CODEX_HOME such that <home>/packages/standalone is this root (Codex's installer derives it that way)."""
    if os.path.basename(root) != "standalone" or os.path.basename(os.path.dirname(root)) != "packages":
        raise Refusal("%s is not <codex-home>/packages/standalone, so Codex's installer cannot be pointed at it" % root)

    def leads_to_root(home):
        return os.path.realpath(os.path.join(home, "packages", "standalone")) == root

    if override:
        if not leads_to_root(override):
            raise Refusal("--codex-home %s does not lead to %s" % (override, root))
        return override
    for home in (os.environ.get("CODEX_HOME"), os.path.expanduser("~/.codex")):
        if home and leads_to_root(home):
            return home
    return os.path.dirname(os.path.dirname(root))


# ---------------------------------------------------------------- modes


def latest_stable(runner):
    rel = runner.latest_release()
    tag = rel.get("tag_name") if isinstance(rel, dict) else None
    match = TAG_RE.fullmatch(tag) if isinstance(tag, str) else None
    if not match or rel.get("draft") or rel.get("prerelease"):
        raise Refusal("GitHub's latest release (%r) is missing or not a stable rust-vX.Y.Z release" % (tag,))
    return match.group(1)


def installed_state(ctx):
    """(manifest version, version the executable reports, note, comparable version).
    The executable is the truth. If it disagrees with codex-package.json the install is not trusted
    as up to date: the comparable version is 0.0.0 so an update always runs."""
    _, manifest = inspect_layout(ctx["root"], ctx["bin_link"], ctx["triple"])
    reported = ctx["runner"].binary_version(os.path.join(ctx["root"], "current", "bin", "codex"))
    if reported and reported == manifest:
        return manifest, reported, "", reported
    note = " (codex-package.json says %s but the executable reports %s: they disagree, so this is not treated as up to date)" \
        % (manifest, reported or "no version")
    return manifest, reported, note, "0.0.0"


def do_check(ctx, out):
    manifest, reported, note, comparable = installed_state(ctx)
    ctx["runner"].require_tools()
    latest = latest_stable(ctx["runner"])
    if parse_version(latest) > parse_version(comparable):
        out("codex %s installed%s; %s is available. Run this script without --check to update."
            % (reported or manifest, note, latest))
    else:
        out("codex %s installed; up to date (latest stable is %s)." % (reported, latest))


def run_codex_installer(ctx, version, installed):
    """Fetch install.sh at the tag, run it for `version`, and confirm the result. Codex's installer
    owns the lock and the transaction; this only reports what happened."""
    runner, root = ctx["runner"], ctx["root"]
    home = resolve_codex_home(root, ctx["codex_home"])
    tag = "rust-v%s" % version
    script = runner.fetch_installer(tag)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("CODEX_")}
    env.update({"CODEX_NON_INTERACTIVE": "1", "CODEX_INSTALLER_USE_RELEASES_OPENAI_COM": "0",
                "CODEX_HOME": home, "CODEX_INSTALL_DIR": os.path.dirname(ctx["bin_link"])})
    with tempfile.TemporaryDirectory(prefix="codex-installer-") as tmp:
        path = os.path.join(tmp, "install.sh")
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(script)
        rc, output = runner.run_installer(path, version, env)
    if rc != 0:
        raise Refusal("Codex's installer failed (exit %d): %s" % (rc, output[-800:] or "no output"))
    try:
        _, now = inspect_layout(root, ctx["bin_link"], ctx["triple"])
    except Refusal as refusal:
        raise Refusal("the installer finished but the layout is no longer valid: %s" % refusal.reason)
    if now == installed and now != version:
        raise Refusal("the installer finished but did not switch `current` (still %s, wanted %s)" % (now, version))
    got = runner.binary_version(os.path.join(root, "current", "bin", "codex"))
    if now != version or got != version:
        raise Refusal("after the installer, `current` is %s and codex reports version %r, expected %s"
                      % (now, got, version))


def do_update(ctx, out):
    installed, reported, note, comparable = installed_state(ctx)
    ctx["runner"].require_tools()
    latest = latest_stable(ctx["runner"])
    if parse_version(latest) <= parse_version(comparable):
        out("codex %s installed; nothing newer than %s. No change." % (reported, latest))
        return
    run_codex_installer(ctx, latest, installed)
    out("updated codex %s%s -> %s. Older releases stay in %s; roll back with --rollback VERSION."
        % (reported or installed, note, latest, os.path.join(ctx["root"], "releases")))


def do_rollback(ctx, out):
    version = ctx["rollback"]
    root = ctx["root"]
    manifest, reported, _, _ = installed_state(ctx)
    installed = reported or manifest
    if parse_version(version) >= parse_version(installed):
        raise Refusal("%s is not older than the installed %s" % (version, installed))
    meta = read_package(os.path.join(root, "releases", "%s-%s" % (version, ctx["triple"])), ctx["triple"])
    if meta["version"] != version:
        raise Refusal("the %s folder holds version %s" % (version, meta["version"]))
    ctx["runner"].require_tools()
    run_codex_installer(ctx, version, manifest)
    out("rolled back codex %s -> %s. The release you left stays in %s." % (installed, version, os.path.join(root, "releases")))


def main(argv=None, runner=None, system=None, machine=None, out=print, err=None):
    err = err or (lambda msg: print(msg, file=sys.stderr))
    parser = argparse.ArgumentParser(description="Update the standalone Codex CLI install safely.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="report only; no downloads, no writes")
    mode.add_argument("--rollback", metavar="VERSION", help="install this older, already present release")
    parser.add_argument("--root", help="standalone install folder (default: read from the bin link)")
    parser.add_argument("--bin-link", default=os.path.expanduser("~/.local/bin/codex"))
    parser.add_argument("--codex-home", help="CODEX_HOME for the installer (default: worked out from the layout)")
    args = parser.parse_args(argv)
    try:
        # Platform and layout first, so an unsupported machine exits before anything else is touched.
        triple = target_triple(system or sys.platform, machine or platform.machine())
        ctx = {"triple": triple, "root": resolve_root(args.root, args.bin_link), "bin_link": args.bin_link,
               "codex_home": args.codex_home, "runner": runner or Runner(), "rollback": args.rollback}
        (do_check if args.check else do_update if args.rollback is None else do_rollback)(ctx, out)
        return 0
    except Refusal as refusal:
        if args.check:
            out("codex update check skipped: %s" % refusal.reason)
            return EXIT_SKIP
        err("REFUSED: %s." % refusal.reason)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
