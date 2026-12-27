#!/usr/bin/env python3
"""Read-only pre-flight for a release step (UNI-3868, 11/12/2026).

The release gate refuses a mistake only when an agent hits it, sometimes after a 20-40 minute
run. This checks the five mistakes that cost the most time on 10-11/12/2026, in seconds, before
the step, and changes nothing. It imports pr_release_gate.py and CALLS its functions; no rule is
copied here, so when the gate changes this follows.

    release_precheck.py --repo-path <worktree> --action push|issue|pr-create|publish
        [--command "<planned push or gh command>"] [--issue-args "<planned issue flags>"]
        [--ticket UNI-1234]

Prints RELEASE_PRECHECK_READY (exit 0), or one `RELEASE_PRECHECK_PROBLEM <id>: <what> FIX: <how>`
line per problem (exit 1). A check that cannot tell prints RELEASE_PRECHECK_UNKNOWN and exits 2:
never READY when unsure. Each check runs only when its input is given or its action needs it.
A `RELEASE_PRECHECK_NOTE` line is information only (a retired branch, UNI-3946) and never
changes the exit code.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TICKET = re.compile(r"[A-Za-z][A-Za-z0-9]*-(\d+)")
Result = tuple[list[str], list[str]]  # (problems, unknowns), each "id: text FIX: how" / "id: text"


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip()[:200]}")
    return done.stdout.strip()


# 1. command-shape: the hook's own decision, with the receipt, network and ssh stubbed out.
def check_command(gate, repo: Path, command: str) -> Result:
    """Run the real PreToolUse decision (_hook_command) on `command` with everything that touches
    a receipt, GitHub or a remote machine replaced by 'fine'. What is left is the SHAPE decision:
    ssh, chaining, pipes, expansion, --repo, force, merge, non-draft create. The receipt is
    checked by check_receipt."""
    ids: list[str] = []
    saved = {n: getattr(gate, n) for n in ("record_block", "ssh_delegated_hook", "verify_receipt",
             "publish_if_required", "head_github_problems", "remote_checks_problems")}
    gate.record_block = ids.append
    gate.ssh_delegated_hook = lambda *a, **k: 0
    gate.verify_receipt = lambda *a, **k: 0
    gate.publish_if_required = lambda *a, **k: 0
    gate.head_github_problems = lambda *a, **k: []
    gate.remote_checks_problems = lambda *a, **k: []
    override = os.environ.pop("PR_RELEASE_GATE_HUMAN_OVERRIDE", None)  # an override decides nothing
    cwd, err = os.getcwd(), io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = gate._hook_command(command, "Bash", str(repo))
    except Exception as exc:  # noqa: BLE001 - the decision did not complete: unknown, not ready
        return [], [f"command-shape: the gate could not read this command ({exc})"]
    finally:
        os.chdir(cwd)
        for name, value in saved.items():
            setattr(gate, name, value)
        if override is not None:
            os.environ["PR_RELEASE_GATE_HUMAN_OVERRIDE"] = override
    if code == 0:
        return [], []
    why = re.sub(r"^PR release gate BLOCKED: ", "", err.getvalue().strip().splitlines()[-1]
                 if err.getvalue().strip() else "refused")
    if "ssh-pr-create" in ids:
        fix = (f"python3 {HERE / 'pr_release_gate.py'} pr-create --repo-path {repo} --title <title> "
               "--body-file <file>  (run on the machine that holds the receipt, not over ssh)")
    elif any(i.startswith("ssh-") for i in ids):
        fix = ("send exactly `ssh <host> 'git -C <worktree> push origin <branch>'`: no pipes, "
               "redirects or chaining inside or after it; filter the output on this machine instead")
    else:
        fix = "run it as one plain unchained command from the worktree: `git -C <worktree> push origin <branch>`"
    return [f"command-shape ({', '.join(ids) or 'refused'}): the release hook would refuse this "
            f"command: {why} FIX: {fix}"], []


# 2. heavy-lock: the gate's own refusal, asked with no lock.
def check_heavy_lock(gate, repo: Path, issue_args: str) -> Result:
    # L27: `issue` derives the lock from origin (gate.heavy_lock_for), so a missing --heavy-lock
    # is fine; a typed one that is a different file is the mistake, because runs on the two
    # files are not serialised with each other.
    words = shlex.split(issue_args)
    if "--affected-tests" not in words:
        return [], []
    typed = None
    for i, word in enumerate(words):
        if word == "--heavy-lock" and i + 1 < len(words):
            typed = words[i + 1]
        elif word.startswith("--heavy-lock="):
            typed = word.split("=", 1)[1]
    try:
        owner = gate.heavy_lock_for(repo)
    except ValueError as exc:
        if typed:
            return [], []
        return [f"heavy-lock: {exc} FIX: add an origin remote, or pass --heavy-lock"], []
    if typed is None or Path(os.path.abspath(Path(typed).expanduser())) == owner:
        return [], []
    return [f"heavy-lock: --heavy-lock {typed} is not this repository's heavy lock {owner}, so "
            "this run would not be serialised with the others FIX: drop --heavy-lock; `issue` "
            "derives the path from origin"], []


# 3. manifest: a test file this branch added must have a run or skip line.
def check_manifest(repo: Path) -> Result:
    manifest, runner = repo / "scripts" / "test-manifest.txt", repo / "scripts" / "run-estate-checks.py"
    if not manifest.exists():
        return [], []
    if not runner.exists():
        return [], ["manifest: scripts/test-manifest.txt exists but scripts/run-estate-checks.py does not"]
    try:
        estate = load(runner, "run_estate_checks_precheck")
        base = git(repo, "merge-base", "origin/main", "HEAD")
        added = set(git(repo, "diff", "--diff-filter=A", "--name-only", base).splitlines())
        added |= set(git(repo, "ls-files", "--others", "--exclude-standard").splitlines())
        decisions, errors = estate.parse_manifest(manifest)
        suites = set(estate.discover(repo))
    except Exception as exc:  # noqa: BLE001
        return [], [f"manifest: could not read the manifest or the branch ({exc})"]
    return [f"manifest: {path} is a new test suite and scripts/test-manifest.txt has no line for it, "
            f"so CI fails FIX: add the line `run  {path}` (or `skip  {path}  # <why>`) to "
            "scripts/test-manifest.txt" for path in sorted(added & suites) if path not in decisions
            ] + [f"manifest: {e}" for e in errors], []


# 4. receipt-machine: this machine must hold a valid receipt for this worktree's HEAD.
def check_receipt(gate, repo: Path, action: str) -> Result:
    if not repo.is_dir():
        return [f"receipt-machine: {repo} does not exist on this machine, so its receipt is not "
                f"here either FIX: run {action} on the machine that has the worktree"], []
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            gate.verify_receipt(repo, rerun_tests=False)  # reads only; no test re-run
        return [], []
    except ValueError as exc:
        return [f"receipt-machine: this machine holds no valid receipt for this HEAD ({exc}) FIX: "
                "run pr-create on the machine that ran `issue` for this head, or run `issue` "
                f"here: python3 {HERE / 'pr_release_gate.py'} issue --primary-agent <claude|codex> "
                "--review-report <file> --test '<cmd>'"], []
    except Exception as exc:  # noqa: BLE001
        return [], [f"receipt-machine: the receipt check did not finish ({exc})"]


# 5. duplicate-work: another worktree or remote branch already carries this ticket.
def check_duplicates(gate, repo: Path, ticket: str) -> tuple[list[str], list[str], list[str]]:
    """(problems, unknowns, notes). An origin branch is retired, a note and not duplicate-work,
    only when every PR GitHub lists for it retired it by the gate's own rule (UNI-3946): the
    gate refuses every push to such a branch, so telling the agent to take it over sent it
    into that refusal. Retirement is read through gate.branch_pr_history and
    gate.retiring_prs, never restated here. A branch with an open PR, with no PR, or whose
    PR history cannot be read stays duplicate-work."""
    match = TICKET.fullmatch(ticket)
    if not match:
        return [], [f"duplicate-work: {ticket!r} is not a ticket like UNI-1234"], []
    key = re.compile(rf"(?<!\d){re.escape(ticket)}(?!\d)", re.I)
    fix = (f"FIX: message the session working there or take over its branch; never start a "
           f"second branch for {ticket}")
    problems: list[str] = []
    notes: list[str] = []
    try:
        here, branch = Path(git(repo, "rev-parse", "--show-toplevel")).resolve(), git(repo, "branch", "--show-current")
        current = None
        for line in git(repo, "worktree", "list", "--porcelain").splitlines() + [""]:
            if line.startswith("worktree "):
                current = Path(line[9:])
            elif line.startswith("branch refs/heads/") and current and key.search(line[18:]) \
                    and current.resolve() != here:
                problems.append(f"duplicate-work: {ticket} is already being worked at worktree "
                                f"{current} (branch {line[18:]}) {fix}")
        remote = [line.split("\trefs/heads/", 1)[-1]
                  for line in git(repo, "ls-remote", "--heads", "origin").splitlines()]
    except RuntimeError as exc:
        return [], [f"duplicate-work: could not list worktrees or origin branches ({exc})"], []
    for name in remote:
        if not key.search(name) or name == branch:
            continue
        try:
            prior = gate.branch_pr_history(repo, name)
        except (ValueError, OSError) as exc:  # unread history is never "retired"
            problems.append(f"duplicate-work: {ticket} may already be worked at origin branch {name}; "
                            f"its PR history could not be read ({exc}), so it counts as live work {fix}")
            continue
        used = gate.retiring_prs(prior)
        if used and len(used) == len(prior):
            found = ", ".join(f"#{item.get('number')} {item.get('state')}" for item in used[:5])
            notes.append(f"retired-branch: origin branch {name} was used by {found}; the release gate "
                         f"refuses every push to it, so it is not live work. Keep {ticket} on a new "
                         "branch; do not reuse that one")
        else:
            problems.append(f"duplicate-work: {ticket} is already being worked at origin branch {name} {fix}")
    return problems, [], notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only release pre-flight (UNI-3868)")
    parser.add_argument("--repo-path", required=True)
    parser.add_argument("--action", required=True, choices=["push", "issue", "pr-create", "publish"])
    parser.add_argument("--command")
    parser.add_argument("--issue-args")
    parser.add_argument("--ticket")
    argv = list(sys.argv[1:] if argv is None else argv)
    for i, word in enumerate(argv[:-1]):  # a value like "--affected-tests" is not a flag here
        if word in ("--issue-args", "--command") and not argv[i + 1].startswith(f"{word}="):
            argv[i:i + 2] = [f"{word}={argv[i + 1]}", ""]
    args = parser.parse_args([a for a in argv if a != ""])
    repo = Path(args.repo_path).expanduser()
    gate = load(HERE / "pr_release_gate.py", "pr_release_gate_precheck")
    runs: list[Result] = []
    notes: list[str] = []
    if not repo.is_dir() and args.action not in ("pr-create", "publish"):
        runs.append(([], [f"repo-path: {repo} does not exist on this machine, so nothing about it was checked"]))
    if args.command:
        runs.append(check_command(gate, repo, args.command))
    if args.issue_args and repo.is_dir():
        runs.append(check_heavy_lock(gate, repo, args.issue_args))
    if repo.is_dir():
        runs.append(check_manifest(repo))
    if args.action in ("pr-create", "publish"):
        runs.append(check_receipt(gate, repo, args.action))
    if args.ticket and repo.is_dir():
        found, unsure, notes = check_duplicates(gate, repo, args.ticket)
        runs.append((found, unsure))
    problems = [p for r in runs for p in r[0]]
    unknown = [u for r in runs for u in r[1]]
    for line in notes:  # information only: a note never changes the exit code
        print(f"RELEASE_PRECHECK_NOTE {line}")
    for line in problems:
        print(f"RELEASE_PRECHECK_PROBLEM {line}")
    for line in unknown:
        print(f"RELEASE_PRECHECK_UNKNOWN {line}")
    if problems:
        return 1
    if unknown:
        return 2
    print("RELEASE_PRECHECK_READY")
    return 0


if __name__ == "__main__":
    sys.exit(main())
