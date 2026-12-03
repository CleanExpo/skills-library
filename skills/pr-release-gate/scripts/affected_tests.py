#!/usr/bin/env python3
"""The tests a change can affect, decided once, by the gate, from the diff (R1).

WHY THIS EXISTS. Founder ruling R1, 24/11/2026 ("Yes, move to CI";
ops/pr-throughput-design-20261124.md). Every agent re-ran about 21,000 RestoreAssist tests on
one Mac behind one lock before each receipt and again at pre-push, and CI then ran them a
third time. The stall ledger (ops/pr-stall-ledger.tsv) shows the cost: one to two hour lock
waits, and suites that timed out on files the change never touched. R1 moves the full-suite
proof to GitHub's required checks on the exact pushed head (`publish` enforces that). The
local step becomes type-check, lint, and only the tests this change can affect.

THE ONE OWNER. `plan()` is the only place that decides affected-or-full. `issue` records the
command `python3 affected_tests.py run --base B --head H ...` as an ordinary --test command,
so the receipt binds it, and a `verify` that does re-run it (UNI-3566: a push that is not a
work branch, a carried receipt) makes exactly the same decision on the same two commits.
Nobody passes a list of test files by hand.

WHO PROVES WHAT CANNOT BE TRACED (UNI-3681). Some changes cannot be traced to their tests: a
root config file changed, a file was deleted, a file outside the module graph changed (JSON,
SQL, a schema, docs), the repo has no runner this file understands, or the affected run found
zero tests. Zero tests found is never a pass: `vitest related` exits 0 with "No test files
found" (measured 24/11/2026, vitest in RestoreAssist's node_modules, including for a deleted
path).
  - When GitHub proves the full suite (`github_proof`: the head declares its full-suite check
    and the main commit it started from declares the same), those paths add NO local run. The
    traceable files still run here; the rest is left to the declared check, which `publish`,
    `attest` and the PR-create check require to have succeeded on the exact pushed head. A
    plan with nothing traceable is mode "github": nothing runs here. Before this, a two-file
    workflow change ran 21,690 RestoreAssist tests twice on the Mac (RA-8736, 30/11/2026).
  - Otherwise (no declaration, or a branch declaring its own proof) the answer is the FULL
    suite, under the per-repo heavy lock named by --heavy-lock (UNI-3541; required, because a
    path derived from TMPDIR differs between lanes and would exclude nobody).
Named limit: a branch that edits the workflow behind the declared check is proven only by that
workflow on GitHub and by the reviewer.

VITEST: `vitest related --run [--config C] <files>`, not `--changed <base>`, with the same
--config the repository's `test:unit` (or `test`) script passes. The full suite is that npm
script. Measured on a fixture
(24/11/2026): both select a changed test file itself and the tests importing a changed source
file. `related` takes the exact file list this plan computed from `base..head`, so the
receipt names what was selected and the re-run cannot drift. `--changed` re-derives the set
from git at run time and also counts uncommitted working-tree edits.

PYTHON (skills-library and repos with scripts/test-manifest.txt): the touched test files that
the manifest runs, plus every manifest `run` suite under the same `skills/<name>/` directory as
a touched file. They are run by the runner CI uses, `scripts/run-estate-checks.py --only <suites>`,
the one owner of how a manifest suite is run (UNI-3667: this file used to run pytest, which CI does
not, so a suite whose tests take an argument pytest has no fixture for could never pass here). A
touched file outside any `skills/<name>/` directory (scripts/, hooks/, the root) selects nothing,
and neither does anything on a branch whose runner has no `--only`: see WHO PROVES above.

    python3 affected_tests.py plan --base B --head H            # JSON plan, runs nothing
    python3 affected_tests.py run  --base B --head H [--heavy-lock L] [--lock-timeout S]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

# Any change here can change which tests exist, how they run or what they resolve, so no
# import graph can say what it affects. Matched on the path's final name, anywhere in the
# tree (a nested package.json is still a package manifest), plus CI and tool directories.
ROOT_CONFIG_NAMES = {
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml",
    "pnpm-workspace.yaml", "yarn.lock", "bun.lockb", ".npmrc", ".nvmrc", ".node-version",
    "tsconfig.json", "jsconfig.json", "babel.config.js", ".babelrc",
    "pyproject.toml", "setup.cfg", "setup.py", "pytest.ini", "tox.ini", "conftest.py",
    "requirements.txt", "requirements-dev.txt", "test-manifest.txt", "run-estate-checks.py",
}
ROOT_CONFIG_PATTERNS = (
    re.compile(r"^(vitest|vite|jest)\.(config|workspace|setup)[^/]*$"),
    re.compile(r"^vitest\.[^/]*$"),
    re.compile(r"^tsconfig\.[^/]*\.json$"),
)
ROOT_CONFIG_DIRS = (".github/", ".husky/", ".circleci/")
JS_SOURCE = re.compile(r"\.(?:[cm]?[jt]sx?)$")
NO_TESTS_TEXT = "No test files found"
ESTATE_RUNNER = "scripts/run-estate-checks.py"
NO_TESTS_EXIT = 5  # the runner's exit status when a selected suite shows no sign of a test

DEFAULT_LOCK_TIMEOUT = 14400.0
# Set, to the lock path, in the environment of a command that already runs holding that lock
# (`issue` under --heavy-lock, the pre-push re-run of such a receipt). The system lock tools
# are not re-entrant: taking the same lock again from a child waits on the parent forever.
HELD_ENV = "PR_RELEASE_GATE_HEAVY_LOCK_HELD"
VITEST_SCRIPTS = ("test:unit", "test")

# Which GitHub check proves the full suite on the pushed head is DECLARED by the repository,
# one check name per line, committed (read from the commit, never the working tree). R1 only
# moves the full suite off the Mac when GitHub will prove it: a repo that declares no such
# check gets the full suite locally, because GitHub's required checks may not include its
# tests at all (RestoreAssist's main required only nexus/release-receipt on 24/11/2026).
# Name the required check itself (an aggregate job), never shard names (RA-8625).
FULL_SUITE_DECLARATION = ".github/pr-release-gate-full-suite"


def declared_full_suite_checks(root: Path, rev: str) -> list[str]:
    """The check names `rev` declares in FULL_SUITE_DECLARATION; [] when it declares none."""
    done = subprocess.run(["git", "show", f"{rev}:{FULL_SUITE_DECLARATION}"], cwd=root,
                          text=True, capture_output=True)
    if done.returncode:
        return []
    names = []
    for line in done.stdout.splitlines():
        name = line.split("#", 1)[0].strip()
        if name and name not in names:
            names.append(name)
    return names


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, text=True, capture_output=True)
    if done.returncode:
        raise ValueError(f"git {' '.join(args)} failed: {done.stderr.strip()[:300]}")
    return done.stdout


def changes(root: Path, base: str, head: str) -> list[tuple[str, str]]:
    """`[(status letter, path)]` from base to head, renames split into delete plus add so a
    renamed-away path is seen as deleted (its dependants cannot be traced any more)."""
    out = git(root, "diff", "--name-status", "--no-renames", "-z", base, head)
    parts = [p for p in out.split("\0") if p]
    return [(parts[i][:1], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]


def is_root_config(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (name in ROOT_CONFIG_NAMES or any(p.match(name) for p in ROOT_CONFIG_PATTERNS)
            or any(path.startswith(d) for d in ROOT_CONFIG_DIRS))


def read_package(root: Path) -> dict:
    path = root / "package.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {path}: {exc}")
    return data if isinstance(data, dict) else {}


def runner_of(root: Path) -> str | None:
    package = read_package(root)
    for field in ("dependencies", "devDependencies"):
        if isinstance(package.get(field), dict) and "vitest" in package[field]:
            return "vitest"
    if (root / "scripts" / "test-manifest.txt").is_file():
        return "python-manifest"
    return None


def manifest_runs(root: Path) -> list[str]:
    runs = []
    for raw in (root / "scripts" / "test-manifest.txt").read_text().splitlines():
        parts = raw.split("#", 1)[0].split()
        if len(parts) == 2 and parts[0] == "run":
            runs.append(parts[1])
    return runs


def runner_selects(root: Path) -> bool:
    """Whether this checkout's runner knows `--only`. One that does not would ignore it and run
    every suite, outside the heavy lock."""
    path = root / ESTATE_RUNNER
    return path.is_file() and '"--only" in argv' in path.read_text(encoding="utf-8")


def vitest_script(root: Path) -> tuple[str | None, list[str]]:
    """`(npm script name, its vitest --config words)` for the repo's unit-test script.

    RestoreAssist keeps its config at config/vitest.config.js and names it in `test:unit`
    (`vitest run --config config/vitest.config.js`). A bare `vitest related` would not load
    it, would resolve no tests and would fall back to the full suite every time, so the
    affected run uses the same --config the repository's own script uses."""
    scripts = read_package(root).get("scripts")
    scripts = scripts if isinstance(scripts, dict) else {}
    for name in VITEST_SCRIPTS:
        text = str(scripts.get(name, ""))
        if re.search(r"\bvitest\b", text):
            words = shlex.split(text.split("&&", 1)[0])
            config = []
            for i, word in enumerate(words):
                if word == "--config" and i + 1 < len(words):
                    config = ["--config", words[i + 1]]
                elif word.startswith("--config="):
                    config = ["--config", word.split("=", 1)[1]]
            return name, config
    return None, []


def full_command(root: Path, runner: str | None, override: str | None) -> str:
    if override:
        return override
    if runner == "vitest":
        script, config = vitest_script(root)
        if script:
            return f"npm run {script}"
        return "npx vitest run"
    if runner == "python-manifest":
        return f"python3 {ESTATE_RUNNER}"
    raise ValueError("no full-suite command is known for this repository (no vitest dependency "
                     "and no scripts/test-manifest.txt); pass --full-command")


def github_proof(root: Path, base: str, head: str) -> list[str]:
    """The declared GitHub full-suite checks that prove `head`, or [] when GitHub is not the
    proof. The head must declare checks, and the main commit the branch started from (`base`)
    must declare the same ones: a branch cannot declare its own proof. The same rule as
    `rerun_needed` in pr_release_gate.py (UNI-3566)."""
    declared = declared_full_suite_checks(root, head)
    return declared if declared and declared == declared_full_suite_checks(root, base) else []


def plan(root: Path, base: str, head: str, full_override: str | None = None) -> dict:
    """{"mode": "affected"|"full"|"github", "reason", "command", "files", "github_checks"}.
    Pure apart from git reads.

    UNI-3681 (R1): when GitHub proves the full suite (`github_proof`), a change whose affected
    set cannot be computed, or can be computed only in part, never runs the full suite here.
    The traceable files run; the rest is left to the declared check, which `publish`, `attest`
    and the PR-create check require to have succeeded on the exact pushed head. Mode "github"
    means nothing runs here at all. Without that proof every such case is "full", as before."""
    runner = runner_of(root)
    proof = github_proof(root, base, head)

    def full(reason: str) -> dict:
        return {"mode": "full", "reason": reason, "runner": runner, "files": [],
                "command": full_command(root, runner, full_override), "github_checks": []}

    def untraceable(reason: str) -> dict:
        """The one decision for a change this planner cannot trace (UNI-3681)."""
        if not proof:
            return full(reason)
        return {"mode": "github", "runner": runner, "files": [], "command": None,
                "github_checks": proof,
                "reason": f"{reason}; nothing runs here: the declared GitHub check(s) "
                          f"{', '.join(proof)} prove the full suite on the pushed head"}

    def affected(files: list[str], command: str, what: str, skipped: list[str]) -> dict:
        reason = what
        if skipped:
            reason += (f"; left to the declared GitHub check(s) {', '.join(proof)}: "
                       f"{', '.join(skipped[:5])}")
        return {"mode": "affected", "reason": reason, "runner": runner, "files": files,
                "command": command, "github_checks": proof}

    changed = changes(root, base, head)
    if not changed:
        return untraceable("no changed files between base and head, so nothing can be selected")
    if runner is None:
        return untraceable("this repository has no runner the affected-test planner understands")
    if not declared_full_suite_checks(root, head):
        return full(f"the repository declares no GitHub full-suite check in "
                    f"{FULL_SUITE_DECLARATION}, so GitHub would not prove the full suite")
    if not proof:
        return full(f"this branch's full-suite declaration ({FULL_SUITE_DECLARATION}) differs "
                    "from the one on the main commit it started from, and a branch cannot "
                    "declare its own proof")
    # From here GitHub is the proof. A path no import graph or manifest can trace (a root
    # config file, a deleted or renamed-away file, a file outside the module graph or outside
    # any skills/<name>/ directory) selects nothing here; the declared check covers it.
    skipped = sorted({p for s, p in changed if s == "D" or is_root_config(p)})
    paths = sorted({p for _, p in changed} - set(skipped))
    if runner == "vitest":
        skipped = sorted(set(skipped) | {p for p in paths if not JS_SOURCE.search(p)})
        paths = [p for p in paths if JS_SOURCE.search(p)]
        if not paths:
            return untraceable(f"no changed file is in the module graph "
                               f"({', '.join(skipped[:5])})")
        _, config = vitest_script(root)
        words = ["npx", "vitest", "related", "--run", *config, *paths]
        return affected(paths, " ".join(shlex.quote(w) for w in words),
                        f"{len(paths)} changed source/test file(s)", skipped)
    runs = manifest_runs(root)
    selected: set[str] = set()
    for path in paths:
        parts = path.split("/")
        if path in runs:
            selected.add(path)
        if len(parts) >= 3 and parts[0] == "skills":
            selected.update(r for r in runs if r.startswith(f"skills/{parts[1]}/"))
        elif path not in runs:
            skipped.append(path)
    if not selected:
        return untraceable("no touched skill directory holds a manifest suite "
                           f"({', '.join(sorted(set(skipped))[:5])})")
    if not runner_selects(root):
        return untraceable(f"this checkout's {ESTATE_RUNNER} cannot run a selection "
                           "(--only)")
    files = sorted(selected)
    command = f"python3 {ESTATE_RUNNER} --only " + " ".join(shlex.quote(f) for f in files)
    return affected(files, command,
                    f"{len(files)} manifest suite(s) beside the change", sorted(set(skipped)))


def _gate():
    path = Path(__file__).resolve().parent / "pr_release_gate.py"
    spec = importlib.util.spec_from_file_location("pr_release_gate_for_affected", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def bash(command: str) -> list[str]:
    return ["bash", "-o", "pipefail", "-c", command]


def run_full(root: Path, command: str, lock: str, timeout: float) -> int:
    """The whole suite, holding the per-repo heavy lock for the whole run (UNI-3541)."""
    gate = _gate()
    lock = str(Path(lock).expanduser())
    if os.environ.get(HELD_ENV) == lock:
        print(f"affected-tests: FULL suite; this process already holds {lock}: {command}",
              flush=True)
        return subprocess.run(bash(command), cwd=root).returncode
    print(f"affected-tests: FULL suite under the heavy lock {lock} (up to {timeout:g}s to win "
          f"it): {command}", flush=True)
    status = subprocess.run([*gate.heavy_lock_prefix(lock, timeout), *bash(command)],
                            cwd=root).returncode
    if status == gate.HEAVY_LOCK_BUSY_EXIT:
        print(f"affected-tests: timed out after {timeout:g}s waiting for {lock}; no test ran",
              file=sys.stderr, flush=True)
        return 1
    return status


def run(root: Path, base: str, head: str, lock: str, timeout: float,
        full_override: str | None) -> int:
    # The recorded head must be HEAD or an ancestor of it: a receipt carried across GitHub's
    # update-branch merge (resign-after-update) re-runs here on the merge commit, while the
    # selection stays the reviewed base..head diff.
    if subprocess.run(["git", "merge-base", "--is-ancestor", head, "HEAD"], cwd=root,
                      capture_output=True).returncode:
        raise ValueError(f"the planned head {head[:12]} is not HEAD or an ancestor of it; the "
                         "affected set was computed for another line of history")
    decided = plan(root, base, head, full_override)
    print(f"affected-tests: {decided['mode']} ({decided['reason']})", flush=True)
    if decided["mode"] == "full":
        return run_full(root, decided["command"], lock, timeout)
    if decided["mode"] == "github":
        return 0
    print(f"affected-tests: {decided['command']}", flush=True)
    proc = subprocess.Popen(bash(decided["command"]), cwd=root, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    seen_no_tests = False
    for line in proc.stdout:
        sys.stdout.write(line)
        seen_no_tests = seen_no_tests or NO_TESTS_TEXT in line
    status = proc.wait()
    no_tests = (seen_no_tests if decided["runner"] == "vitest" else status == NO_TESTS_EXIT)
    if no_tests and decided.get("github_checks"):
        # UNI-3681: not a pass here either. It adds no local full run: the declared check
        # proves the full suite, and no receipt status or PR goes out until it has succeeded.
        print("affected-tests: the affected run found zero tests, which is not a pass; the "
              f"declared GitHub check(s) {', '.join(decided['github_checks'])} prove the full "
              "suite on the pushed head", flush=True)
        return 0
    if no_tests:
        print("affected-tests: the affected run found zero tests, which is not a pass; "
              "running the full suite instead", flush=True)
        return run_full(root, full_command(root, decided["runner"], full_override), lock,
                        timeout)
    return status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("plan", "run"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    # Required, and never derived from the environment: two lanes with different TMPDIRs would
    # lock two different files and exclude nobody. An affected run can fall back to the full
    # suite (zero tests found), so every run must know the lock.
    parser.add_argument("--heavy-lock", required=True)
    parser.add_argument("--lock-timeout", type=float, default=DEFAULT_LOCK_TIMEOUT)
    parser.add_argument("--full-command", default=None)
    args = parser.parse_args()
    root = Path(git(Path(args.root), "rev-parse", "--show-toplevel").strip()).resolve()
    if args.action == "plan":
        print(json.dumps(plan(root, args.base, args.head, args.full_command), indent=2))
        return 0
    return run(root, args.base, args.head, args.heavy_lock, args.lock_timeout,
               args.full_command)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        sys.stderr.write(f"affected-tests BLOCKED: {exc}\n")
        raise SystemExit(2)
