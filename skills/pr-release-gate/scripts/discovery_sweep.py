#!/usr/bin/env python3
"""Run every routed review lane IN PARALLEL in discover mode and merge what they find.

WHY (founder, 20/11/2026). Reviews ran as a serial loop: build, a reviewer finds one to
three defects, fix, re-review. On RA-8468 that took 8+ rounds because each round surfaced
the next instance of the same defect class. The default is now discovery first: every lane
sweeps at once and lists EVERY defect, the builder fixes the whole list in one pass with a
failing test per class, and ONE verdict round confirms. independent_review.py refuses a
verdict round until this script has recorded a sweep for the repository's merge-base.

    usage: discovery_sweep.py --brief <path> --base <sha> --head <sha> --out-dir <dir>
                              [--repo <dir>] [--timeout <seconds>] [--lane <id>]...

Each lane runs `independent_review.py --mode discover --lane <id>` in its own detached
worktree (shell lanes write ./reviewer-report.json and move HEAD, so two of them in one
worktree would collide), with a hard time limit, writing <out-dir>/<job>.json. OpenRouter
runs once per model in lane_registry usage_policy.allowed_models. Then:

  <out-dir>/discovery-findings.json   every finding, tagged with its lane, grouped
  ~/.local/state/pr-release-gate/discovery/<merge-base>__<branch>__<sweep-id>.json
                                      the record: a new file per sweep, never rewritten
                                      (PR_GATE_DISCOVERY_DIR overrides the folder)

An unavailable lane is reported, not fatal. Exit 0 when at least one lane produced a
report; exit 2 when none did (no record is written); exit 3 on a refused start,
including a brief independent_review would refuse (checked once, before any lane).
A discover report is never release evidence: pr_release_gate.py refuses mode=discover.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import independent_review as ir  # noqa: E402 - path must be set before this import
import lane_registry  # noqa: E402

REVIEW = HERE / "independent_review.py"
FINDINGS_NAME = "discovery-findings.json"
# Twice the slowest lane's own limit is too long to wait on; this is the codex lane's
# 3600 s plus its 300 s preflight. A run that hits it is a failure to diagnose.
DEFAULT_TIMEOUT_S = 3900


def plan_jobs(lanes: list[str] | None = None) -> list[dict]:
    """One job per routed lane; OpenRouter once per allowed model. Order follows routing."""
    jobs = []
    for name, _fn in ir.LANES:
        if lanes and name not in lanes:
            continue
        if name == "openrouter":
            policy = (lane_registry.lane("openrouter") or {}).get("usage_policy", {})
            for model in policy.get("allowed_models") or []:
                jobs.append({"id": f"openrouter/{model}", "lane": "openrouter",
                             "env": {"PR_GATE_OPENROUTER_MODEL": model}})
        else:
            jobs.append({"id": name, "lane": name, "env": {}})
    return jobs


def _slug(job_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", job_id)


def _launch(cmd: list[str], env: dict, cwd: Path, timeout: float, log: Path) -> tuple[int | None, str]:
    """Run one lane with a hard time limit. Returns (exit code or None on timeout, tail).
    The child gets its own process group so a timeout kills the codex/cursor grandchild too."""
    with open(log, "w", encoding="utf-8") as fh:
        proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, text=True, start_new_session=True)
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            proc.wait()
            return None, f"timed out after {timeout:.0f}s"
    tail = ir._read_tail(log, 300)
    return proc.returncode, tail


# UNI-3539: git reads every sibling's .git/worktrees/<name>/ folder during worktree add and
# worktree remove, so two lane threads running them on the one repository at the same time fail
# with "failed to read .git/worktrees/<name>/commondir" (seen on the runner 23/11/2026 as a
# leaked worktree, and as a lane wrongly reported unavailable). One lock owns the rule: every
# worktree add or remove of this sweep goes through it. It covers this process's lanes only; a
# second sweep process on the same repository is a named limit, not covered here.
_WORKTREE_LOCK = threading.Lock()


def _job_worktree(repo: Path, head: str, scratch: Path, job_id: str) -> Path:
    wt = scratch / _slug(job_id)
    with _WORKTREE_LOCK:
        p = subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", "-q", str(wt), head],
                           capture_output=True, text=True)
        if p.returncode != 0:
            # git can create the admin folder before it fails: take the half-made one away
            shutil.rmtree(wt, ignore_errors=True)
            subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True)
            raise RuntimeError(f"git worktree add failed: {p.stderr.strip()[-200:]}")
    return wt


def _remove_worktree(repo: Path, wt: Path) -> None:
    with _WORKTREE_LOCK:
        p = subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)],
                           capture_output=True, text=True)
        if p.returncode != 0:
            # a refused remove must not leave the folder and its admin entry behind: delete the
            # folder, then prune, so the entry has nothing left to point at
            shutil.rmtree(wt, ignore_errors=True)
            subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True)


def run_job(job: dict, args, repo: Path, out_dir: Path, scratch: Path) -> dict:
    out = out_dir / f"{_slug(job['id'])}.json"
    log = out_dir / f"{_slug(job['id'])}.log"
    try:
        wt = _job_worktree(repo, args.head, scratch, job["id"])
    except RuntimeError as exc:
        return {"job": job["id"], "lane": job["lane"], "status": "unavailable", "reason": str(exc)}
    try:
        cmd = [sys.executable, str(REVIEW), "--mode", "discover", "--lane", job["lane"],
               "--brief", str(Path(args.brief).resolve()), "--base", args.base,
               "--head", args.head, "--repo", str(wt), "--out", str(out),
               # main() ran the precheck once on the candidate; each detached lane worktree
               # has no node_modules, and re-provisioning it per lane would cost minutes each.
               "--skip-static-check", args.lane_static_skip,
               "--skip-tests", args.lane_test_skip]
        env = {**os.environ, **job["env"]}
        code, tail = _launch(cmd, env, wt, args.timeout, log)
    finally:
        _remove_worktree(repo, wt)
    if code == 0 and out.is_file():
        return {"job": job["id"], "lane": job["lane"], "status": "report", "report": str(out)}
    text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    said = re.findall(r"^\[lane\] \S+ unavailable: (.+)$", text, flags=re.MULTILINE)
    reason = said[-1] if said else tail.strip().splitlines()[-1] if tail.strip() else "no output"
    return {"job": job["id"], "lane": job["lane"], "status": "unavailable",
            "reason": f"exit {code}: {reason}" if code is not None else tail}


# ── merge ───────────────────────────────────────────────────────────────────
_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "an", "of", "in", "on", "to", "is", "not", "no", "and", "or", "for", "when"}


def _title_words(title: str) -> set[str]:
    return {w for w in _WORD.findall(str(title).lower()) if w not in _STOP}


def titles_overlap(a: str, b: str) -> bool:
    """Same defect named two ways: half or more of the shorter title's words are shared. The
    ALREADY ON MAIN label is not part of the name, or any two such faults would look like one."""
    import pr_release_gate as gate
    wa, wb = (_title_words(gate.without_main_label(t)) for t in (a, b))
    if not wa or not wb:
        return False
    return len(wa & wb) / min(len(wa), len(wb)) >= 0.5


def _norm_class(value) -> str:
    return "-".join(_WORD.findall(str(value or "").lower()))


def collect_findings(results: list[dict], base: str, head: str) -> tuple[list[dict], list[dict]]:
    """Every finding from every report, tagged with the job that found it. A report that is
    not a discover report bound to this diff is listed as a problem, never merged."""
    findings, problems = [], []
    for res in results:
        if res.get("status") != "report":
            continue
        try:
            d = json.loads(Path(res["report"]).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            problems.append({"job": res["job"], "problem": f"unreadable report: {exc}"})
            continue
        if d.get("mode") != "discover" or d.get("base_sha") != base or d.get("head_sha") != head:
            problems.append({"job": res["job"], "problem": "report is not a discover report "
                             f"bound to {base[:12]}..{head[:12]}"})
            continue
        # "warnings" is the verdict report's name for a P2: a lane that used it is still heard
        for bucket in ("blocking_findings", "other_findings", "warnings"):
            for f in d.get(bucket) or []:
                if not isinstance(f, dict):
                    continue
                findings.append({**f, "lane": res["job"], "bucket": bucket,
                                 "class": _norm_class(f.get("class")) or "unclassified"})
    return findings, problems


def group_findings(findings: list[dict]) -> list[dict]:
    """Union of: same non-empty class, or same file with overlapping titles."""
    parent = list(range(len(findings)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(findings)):
        for j in range(i + 1, len(findings)):
            a, b = findings[i], findings[j]
            same_class = a["class"] != "unclassified" and a["class"] == b["class"]
            same_spot = (str(a.get("file") or "") and a.get("file") == b.get("file")
                         and titles_overlap(a.get("title", ""), b.get("title", "")))
            if same_class or same_spot:
                parent[find(i)] = find(j)
    buckets: dict[int, list[dict]] = {}
    for i, f in enumerate(findings):
        buckets.setdefault(find(i), []).append(f)
    groups = []
    for n, members in enumerate(buckets.values(), 1):
        classes = sorted({m["class"] for m in members})
        named = [c for c in classes if c != "unclassified"]
        groups.append({
            "group": n,
            "class": named[0] if len(named) == 1 else (" + ".join(named) or "unclassified"),
            "files": sorted({str(m.get("file")) for m in members if m.get("file")}),
            "lanes": sorted({m["lane"] for m in members}),
            "count": len(members),
            "findings": members,
        })
    return sorted(groups, key=lambda g: (-g["count"], g["class"]))


def merge(results: list[dict], base: str, head: str) -> dict:
    findings, problems = collect_findings(results, base, head)
    groups = group_findings(findings)
    by_class: dict[str, int] = {}
    for f in findings:
        by_class[f["class"]] = by_class.get(f["class"], 0) + 1
    return {
        "schema": 1, "mode": "discover", "base_sha": base, "head_sha": head,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "lanes": results, "report_problems": problems,
        "findings_total": len(findings), "by_class": dict(sorted(by_class.items())),
        "groups": groups,
    }


def summary(merged: dict) -> str:
    lines = ["DISCOVERY SWEEP"]
    for r in merged["lanes"]:
        if r["status"] == "report":
            lines.append(f"  report       {r['job']}")
        else:
            lines.append(f"  unavailable  {r['job']}: {r.get('reason', '')}")
    for p in merged["report_problems"]:
        lines.append(f"  not merged   {p['job']}: {p['problem']}")
    lines.append(f"findings: {merged['findings_total']} in {len(merged['groups'])} group(s)")
    for cls, n in merged["by_class"].items():
        lines.append(f"  {n:>4}  {cls}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--brief", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--head", required=True)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--out-dir", required=True, help="one report per lane plus the merge")
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S,
                    help=f"hard time limit per lane, seconds (default {DEFAULT_TIMEOUT_S})")
    ap.add_argument("--lane", action="append", help="restrict to these lanes (repeatable)")
    ap.add_argument("--static-check", action="append", default=[], metavar="CMD",
                    help="lint/type-check command run once before any lane (repeatable); "
                         "see independent_review.py --static-check")
    ap.add_argument("--skip-static-check", metavar="REASON",
                    help="run no lint/type-check first; the reason goes into every report")
    ir.add_test_precheck_args(ap)
    args = ap.parse_args(argv)
    if args.skip_static_check is not None and (not args.skip_static_check.strip()
                                               or args.static_check):
        ap.error("--skip-static-check needs a non-empty reason and no --static-check")
    tests = ir.tests_spec(ap, args)

    # The brief check runs ONCE, here, through independent_review's own function, before
    # any lane starts. 20/11/2026: a brief every lane refused launched four lanes, each
    # refused at start, and the round produced zero reviews.
    problem = ir.brief_problem(args.brief)
    if not problem:
        try:
            ir.what_blocks_rule()
        except ValueError as exc:
            problem = str(exc)
    if problem:
        print(f"REFUSING TO START: no lane was launched.\n{problem}")
        return 3

    repo = Path(args.repo).resolve()
    for flag in ("base", "head"):
        p = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet",
                            f"{getattr(args, flag)}^{{commit}}"], capture_output=True, text=True)
        sha = p.stdout.strip()
        if p.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", sha):
            print(f"--{flag} {getattr(args, flag)} does not name exactly one commit in {repo}")
            return 3
        setattr(args, flag, sha)

    # UNI-3540 / UNI-4023: lint, type-check and the affected tests, once, on the candidate,
    # before any worktree or lane exists.
    precheck, test_precheck, refusal = ir.run_review_prechecks(
        repo, args.base, args.head, args.static_check, args.skip_static_check, tests)
    if refusal:
        print("REFUSING TO START: the receipt's own lint, type-check or tests do not pass on "
              f"this head, so no lane was launched.\n  {refusal}")
        return 3
    args.lane_static_skip = f"discovery_sweep checked once at {args.head}: " + (
        ", ".join(precheck["commands"]) if "commands" in precheck
        else precheck.get("skipped") or precheck.get("not_applicable", ""))
    args.lane_test_skip = (
        f"discovery_sweep tested once at {args.head}: {test_precheck['command']}"
        if "command" in test_precheck
        else f"discovery_sweep skipped tests at {args.head}: {test_precheck.get('skipped', '')}")

    jobs = plan_jobs(args.lane)
    if not jobs:
        print(f"no routed lane matches {args.lane}; routed: {[n for n, _ in ir.LANES]}")
        return 3
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    # Lessons K-E: a file already at a report path would be read as this run's report.
    leftovers = [out_dir / FINDINGS_NAME] + [out_dir / f"{_slug(j['id'])}.json" for j in jobs]
    leftovers = [p for p in leftovers if p.exists()]
    if leftovers:
        print("REFUSING TO START: reports from an earlier sweep are already in --out-dir:")
        for p in leftovers:
            print(f"  {p}")
        return 3

    scratch = Path(tempfile.mkdtemp(prefix="discovery-sweep-"))
    try:
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            results = list(pool.map(lambda j: run_job(j, args, repo, out_dir, scratch), jobs))
    finally:
        # delete the folder first: prune only drops entries whose folder is already gone
        shutil.rmtree(scratch, ignore_errors=True)
        subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True)

    merged = merge(results, args.base, args.head)
    findings_path = out_dir / FINDINGS_NAME
    findings_path.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    print(summary(merged))
    print(f"[findings] {findings_path}")

    produced = [r["job"] for r in results if r["status"] == "report"]
    merged_jobs = sorted(set(produced) - {p["job"] for p in merged["report_problems"]})
    if not merged_jobs:
        print("\nNO LANE PRODUCED A DISCOVER REPORT. No discovery record was written, so a "
              "verdict round stays refused.")
        return 2
    record = ir.write_discovery_record(repo, args.base, args.head, {
        "lanes_with_report": merged_jobs,
        "lanes_unavailable": [{"job": r["job"], "reason": r.get("reason", "")}
                              for r in results if r["status"] != "report"],
        "findings_total": merged["findings_total"],
        "findings_path": str(findings_path),
    })
    print(f"[record] {record}")
    print("\nNext: fix the WHOLE list in one pass, one failing test per class, then run ONE "
          "verdict round: independent_review.py --mode verdict ...")
    return 0


if __name__ == "__main__":
    sys.exit(main())
