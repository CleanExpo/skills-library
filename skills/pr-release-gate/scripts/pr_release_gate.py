#!/usr/bin/env python3
"""Exact-SHA pre-push/PR receipt and Claude PreToolUse interlock."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 1
REQUIRED_DIMENSIONS = {
    "architecture", "correctness", "security", "tests", "error-handling",
    "duplication", "conventions",
}
RELEASE_COMMAND = re.compile(r"\b(?:git\s+push|gh\s+pr\s+(?:create|ready|merge))\b")
BYPASS = re.compile(r"(?:git\s+push[^\n;&|]*--no-verify|git\s+push[^\n;&|]*(?:--force|-f\b))")
CD_COMMAND = re.compile(r"\bcd\s+(?:\"([^\"]+)\"|'([^']+)'|([^\s;&|]+))\s*(?:&&|;)")


def run_git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=False
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "git command failed")
    return result.stdout.strip()


def repo_state() -> tuple[Path, str, str]:
    root = Path(run_git("rev-parse", "--show-toplevel")).resolve()
    head = run_git("rev-parse", "HEAD", cwd=root)
    base = run_git("rev-parse", "origin/main", cwd=root)
    return root, head, base


def receipt_path(root: Path) -> Path:
    return Path(run_git("rev-parse", "--git-path", "pr-release-gate.json", cwd=root)).resolve()


def clean(root: Path) -> bool:
    return not run_git("status", "--porcelain", cwd=root)


def tree_entry(root: Path, ref: str, path: str) -> str:
    return run_git("ls-tree", ref, "--", path, cwd=root)


def has_content_delta(root: Path, base: str, head: str) -> bool:
    merge_base = run_git("merge-base", base, head, cwd=root)
    changed = run_git("diff", "--name-only", merge_base, head, cwd=root).splitlines()
    return any(tree_entry(root, base, path) != tree_entry(root, head, path) for path in changed)


def ensure_branch_not_reused(root: Path) -> None:
    branch = run_git("symbolic-ref", "--short", "HEAD", cwd=root)
    result = subprocess.run(
        ["gh", "pr", "list", "--head", branch, "--state", "all", "--json", "number,state,mergedAt"],
        cwd=root, text=True, capture_output=True, check=False,
    )
    if result.returncode:
        raise ValueError("could not verify prior PR history for candidate branch")
    prior = json.loads(result.stdout)
    if any(item.get("state") == "CLOSED" or item.get("mergedAt") for item in prior):
        raise ValueError("branch was used by a closed, merged or superseded PR")


def load_review(path: Path, primary: str, base: str, head: str) -> dict:
    review = json.loads(path.read_text())
    if review.get("schema") != SCHEMA:
        raise ValueError("review schema must be 1")
    if review.get("implementation_agent", "").lower() != primary.lower():
        raise ValueError("review implementation_agent does not match primary")
    reviewer = str(review.get("reviewer_agent", "")).strip().lower()
    if not reviewer or reviewer == primary.lower():
        raise ValueError("reviewer must be a different independent agent")
    if not str(review.get("reviewer_session_id", "")).strip():
        raise ValueError("reviewer_session_id is required")
    if review.get("base_sha") != base or review.get("head_sha") != head:
        raise ValueError("review is stale: base/head SHA mismatch")
    if review.get("verdict") != "PASS" or review.get("blocking_findings") != []:
        raise ValueError("independent review did not PASS cleanly")
    dimensions = set(review.get("reviewed_dimensions", []))
    if not REQUIRED_DIMENSIONS.issubset(dimensions):
        raise ValueError("independent review omitted required dimensions")
    if not review.get("reviewed_at"):
        raise ValueError("reviewed_at is required")
    return review


def issue(args: argparse.Namespace) -> int:
    root, head, base = repo_state()
    if not clean(root):
        raise ValueError("worktree is not clean")
    if not has_content_delta(root, base, head):
        raise ValueError("no effective candidate content differs from origin/main")
    ensure_branch_not_reused(root)
    review_path = Path(args.review_report).expanduser().resolve()
    review = load_review(review_path, args.primary_agent, base, head)
    if not args.test:
        raise ValueError("at least one repository verification command is required")

    tests = []
    for command in args.test:
        print(f"PR release gate: running {command}", flush=True)
        result = subprocess.run(command, cwd=root, shell=True)
        tests.append({"command": command, "exit_code": result.returncode})
        if result.returncode:
            raise ValueError(f"verification failed ({result.returncode}): {command}")

    current_root, current_head, current_base = repo_state()
    if current_root != root or current_head != head or current_base != base or not clean(root):
        raise ValueError("repo changed while verification was running; review is stale")

    receipt = {
        "schema": SCHEMA,
        "root": str(root),
        "head_sha": head,
        "base_sha": base,
        "primary_agent": args.primary_agent.lower(),
        "reviewer_agent": review["reviewer_agent"].lower(),
        "reviewer_session_id": review["reviewer_session_id"],
        "review_report_sha256": hashlib.sha256(review_path.read_bytes()).hexdigest(),
        "tests": tests,
        "issued_at": datetime.now(timezone.utc).isoformat(),
    }
    target = receipt_path(root)
    target.write_text(json.dumps(receipt, indent=2) + "\n")
    target.chmod(0o600)
    return verify_receipt(root)


def verify_receipt(root: Path | None = None) -> int:
    root, head, base = repo_state() if root is None else (root, run_git("rev-parse", "HEAD", cwd=root), run_git("rev-parse", "origin/main", cwd=root))
    target = receipt_path(root)
    if not target.exists():
        raise ValueError("missing exact-SHA PR release receipt")
    receipt = json.loads(target.read_text())
    if receipt.get("schema") != SCHEMA or receipt.get("root") != str(root):
        raise ValueError("invalid receipt schema or repository")
    if receipt.get("head_sha") != head or receipt.get("base_sha") != base:
        raise ValueError("receipt is stale for current HEAD or origin/main")
    if receipt.get("primary_agent") == receipt.get("reviewer_agent"):
        raise ValueError("receipt is not independently reviewed")
    if not receipt.get("tests") or any(t.get("exit_code") != 0 for t in receipt["tests"]):
        raise ValueError("receipt contains missing or failed tests")
    if not clean(root) or not has_content_delta(root, base, head):
        raise ValueError("dirty worktree or empty content delta")
    print(f"PR_RELEASE_GATE_PASS head={head} reviewer={receipt['reviewer_agent']}")
    return 0


def log_human_override(command: str) -> None:
    path = Path.home() / ".local" / "state" / "pr-release-gate" / "overrides.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        handle.write(json.dumps({
            "at": datetime.now(timezone.utc).isoformat(),
            "cwd": os.getcwd(),
            "command_sha256": hashlib.sha256(command.encode()).hexdigest(),
        }) + "\n")


def hook() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    tool_input = payload.get("tool_input", {}) or {}
    command = str(tool_input.get("command") or tool_input.get("cmd") or "")
    if not RELEASE_COMMAND.search(command) and not BYPASS.search(command):
        return 0
    if os.environ.get("PR_RELEASE_GATE_HUMAN_OVERRIDE") == "1":
        log_human_override(command)
        return 0
    try:
        requested_cwd = tool_input.get("cwd") or tool_input.get("workdir") or payload.get("cwd")
        command_cwds = list(CD_COMMAND.finditer(command))
        if command_cwds:
            groups = command_cwds[-1].groups()
            requested_cwd = next(value for value in groups if value is not None)
        if requested_cwd:
            os.chdir(Path(str(requested_cwd)).expanduser())
        verify_receipt()
        return 0
    except Exception as exc:
        sys.stderr.write(f"PR release gate BLOCKED: {exc}\n")
        return 2


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    issue_parser = sub.add_parser("issue")
    issue_parser.add_argument("--primary-agent", required=True, choices=("claude", "codex"))
    issue_parser.add_argument("--review-report", required=True)
    issue_parser.add_argument("--test", action="append", default=[])
    sub.add_parser("verify")
    sub.add_parser("hook")
    args = parser.parse_args()
    if args.action == "issue":
        return issue(args)
    if args.action == "verify":
        return verify_receipt()
    return hook()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        sys.stderr.write(f"PR release gate BLOCKED: {exc}\n")
        raise SystemExit(2)
