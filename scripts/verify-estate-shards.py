#!/usr/bin/env python3
"""Wait for every estate-checks suite shard of THIS run, then prove together they ran the plan.

The required `checks` job cannot `needs:` the shard jobs: skills/pr-release-gate/tests/
test_fork_runner_guard.py allows it only name, runs-on, timeout-minutes and steps, because a
`needs` whose job failed would SKIP `checks`, and GitHub reads a skipped required check as a
pass. So `checks` stays a plain job that runs its own guards and then waits here. It goes red
unless, for the same run:

  1. exactly SHARDS ubuntu jobs named `suites (shard i/SHARDS)`, i = 1..SHARDS, and the one
     macOS job `suites (macos)` exist, and every one ended `success` (a failed, cancelled or
     skipped shard fails this at once);
  2. each shard uploaded its report (artifact `estate-shard-i` / `estate-shard-macos`), and every report names the
     same plan (sha256 and count) as the plan this job computes itself from the same commit;
  3. the reports' suites, put together, are that plan exactly: none missing, none twice,
     none extra, every one PASS.

So a shard that ran a smaller list, a shard that was dropped from the matrix, or a matrix that
was cut from 8 to 7 all go red here rather than reading green.

    python3 scripts/verify-estate-shards.py              # in CI (GITHUB_* and SHARDS env)
    python3 scripts/verify-estate-shards.py --self-test  # prove the report check can fail

Stdlib only. Reads the Actions API with the job's own GITHUB_TOKEN (actions: read).
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / "scripts" / "run-estate-checks.py"
JOB_NAME = re.compile(r"^suites \((?:shard (\d+)/(\d+)|macos)\)$")
MACOS = "macos"
POLL_S = 20


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def api(path: str, raw: bool = False):
    """GitHub API call with the job token. An artifact download answers 302 to a signed
    storage URL; that URL is fetched WITHOUT the token (storage refuses a foreign bearer
    token with 401, and the token must not leave api.github.com anyway)."""
    url = path if path.startswith("https://") else f"https://api.github.com/{path.lstrip('/')}"
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
        "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=60) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307, 308) or not e.headers.get("Location"):
            raise
        with urllib.request.urlopen(e.headers["Location"], timeout=120) as resp:
            body = resp.read()
    return body if raw else json.loads(body)


def local_plan(shards: int) -> tuple[str, int]:
    """The plan sha256 and size, from the runner itself (one owner of the plan)."""
    out = subprocess.run([sys.executable, str(RUNNER), "--partition", str(shards)],
                         cwd=ROOT, capture_output=True, text=True)
    print(out.stdout, end="")
    if out.returncode != 0:
        raise SystemExit("the plan itself does not partition:\n" + out.stdout + out.stderr)
    m = re.search(r"total (\d+) of (\d+) planned suites; plan sha256 ([0-9a-f]{64})", out.stdout)
    if not m or m.group(1) != m.group(2):
        raise SystemExit("could not read the plan from run-estate-checks.py --partition")
    return m.group(3), int(m.group(2))


def check_reports(reports: dict[int, dict], shards: int, digest: str, total: int) -> list[str]:
    """Empty when the reports, together, are exactly the plan and all passed."""
    problems = []
    want = [str(i) for i in range(1, shards + 1)] + [MACOS]
    if sorted(map(str, reports)) != sorted(want):
        problems.append(f"reports for shards {sorted(map(str, reports))}, expected 1..{shards} and macos")
    seen: dict[str, int] = {}
    for i, rep in sorted(reports.items(), key=lambda kv: str(kv[0])):
        if rep.get("shard") != i or rep.get("of") != (0 if i == MACOS else shards):
            problems.append(f"shard {i}: report says {rep.get('shard')}/{rep.get('of')}")
        if rep.get("plan_sha256") != digest or rep.get("plan_total") != total:
            problems.append(f"shard {i}: split a different plan ({rep.get('plan_total')} suites, "
                            f"sha256 {str(rep.get('plan_sha256'))[:12]}) from this commit's "
                            f"({total}, {digest[:12]})")
        for rel, res in (rep.get("suites") or {}).items():
            if rel in seen:
                problems.append(f"{rel}: ran in shard {seen[rel]} and shard {i}")
            seen[rel] = i
            if (res or {}).get("status") != "PASS":
                problems.append(f"{rel}: {(res or {}).get('status')} in shard {i}")
    if len(seen) != total:
        problems.append(f"the shards ran {len(seen)} suites; the plan has {total}")
    return problems


def wait_for_jobs(repo: str, run: str, shards: int, deadline: float) -> None:
    while True:
        jobs, page = [], 1
        while True:
            got = api(f"repos/{repo}/actions/runs/{run}/jobs?filter=latest&per_page=100&page={page}")
            jobs += got.get("jobs") or []
            if len(got.get("jobs") or []) < 100:
                break
            page += 1
        found = {}
        for job in jobs:
            m = JOB_NAME.match(job.get("name") or "")
            if m and m.group(1) is None:
                found[MACOS] = job
            elif m:
                if int(m.group(2)) != shards:
                    raise SystemExit(f"job {job['name']!r} is out of {m.group(2)} shards; SHARDS is {shards}")
                found[int(m.group(1))] = job
        bad = {i: j for i, j in found.items()
               if j.get("status") == "completed" and j.get("conclusion") != "success"}
        if bad:
            raise SystemExit("shard job(s) did not pass: " + ", ".join(
                f"{j['name']} = {j.get('conclusion')} ({j.get('html_url')})" for _, j in sorted(bad.items())))
        done = sorted(str(i) for i, j in found.items() if j.get("status") == "completed")
        want = sorted([str(i) for i in range(1, shards + 1)] + [MACOS])
        if sorted(map(str, found)) == want and len(done) == len(want):
            print(f"all {len(want)} shard jobs ended success")
            return
        if time.time() > deadline:
            raise SystemExit(f"timed out: shards found {sorted(map(str, found))}, finished {done}, of {want}")
        print(f"waiting: {len(done)}/{len(want)} shard jobs finished", flush=True)
        time.sleep(POLL_S)


def fetch_reports(repo: str, run: str, shards: int) -> dict[int, dict]:
    arts = api(f"repos/{repo}/actions/runs/{run}/artifacts?per_page=100").get("artifacts") or []
    reports = {}
    for i in [*range(1, shards + 1), MACOS]:
        named = [a for a in arts if a.get("name") == f"estate-shard-{i}" and not a.get("expired")]
        if not named:
            continue
        newest = max(named, key=lambda a: a.get("created_at") or "")
        data = api(newest["archive_download_url"], raw=True)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            reports[i] = json.loads(z.read(f"shard-{i}.json"))
    return reports


def self_test() -> int:
    digest, total = "a" * 64, 4
    def rep(i, suites, **kw):
        return {"shard": i, "of": 0 if i == MACOS else 2, "plan_total": total, "plan_sha256": digest,
                "suites": {s: {"status": "PASS"} for s in suites}, **kw}
    mac = {MACOS: rep(MACOS, [])}
    good = {1: rep(1, ["a", "b"]), 2: rep(2, ["c"]), MACOS: rep(MACOS, ["d"])}
    cases = [
        ("a whole, passing split reports nothing", good, None),
        ("a dropped suite is caught", {1: rep(1, ["a", "b"]), 2: rep(2, ["c"]), **mac}, "plan has 4"),
        ("a suite in two shards is caught", {1: rep(1, ["a", "b", "c"]), 2: rep(2, ["c", "d"]), **mac}, "and shard"),
        ("a missing Linux shard report is caught", {1: rep(1, ["a", "b", "c", "d"]), **mac}, "expected 1..2"),
        ("a missing macOS shard report is caught", {1: rep(1, ["a", "b"]), 2: rep(2, ["c", "d"])}, "and macos"),
        ("a failed suite is caught",
         {1: rep(1, ["a", "b"]), 2: dict(rep(2, ["c", "d"]), suites={"c": {"status": "PASS"}, "d": {"status": "FAIL"}}), **mac},
         "FAIL in shard 2"),
        ("a shard that split another commit's plan is caught",
         {1: rep(1, ["a", "b"]), 2: rep(2, ["c", "d"], plan_sha256="b" * 64), **mac}, "different plan"),
    ]
    failed = 0
    for name, reports, expect in cases:
        problems = check_reports(reports, 2, digest, total)
        ok = (not problems) if expect is None else any(expect in p for p in problems)
        print(f"{'ok  ' if ok else 'FAIL'}  {name}")
        failed += 0 if ok else 1
    names_ok = (JOB_NAME.match("suites (shard 3/8)") is not None
                and JOB_NAME.match("suites (macos)").group(1) is None
                and JOB_NAME.match("suites (shard 3/8) extra") is None)
    print(f"{'ok  ' if names_ok else 'FAIL'}  the shard job name is matched exactly")
    failed += 0 if names_ok else 1
    print("\nself-test: " + ("all controls held" if not failed else f"{failed} BROKEN"))
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    shards = int(os.environ["SHARDS"])
    repo, run = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"]
    digest, total = local_plan(shards)
    deadline = time.time() + float(os.environ.get("SHARD_WAIT_S", "3000"))
    try:
        wait_for_jobs(repo, run, shards, deadline)
        reports = fetch_reports(repo, run, shards)
    except urllib.error.HTTPError as e:
        print(f"Actions API refused: {e.code} {e.reason}")
        return 1
    problems = check_reports(reports, shards, digest, total)
    for i, rep in sorted(reports.items(), key=lambda kv: str(kv[0])):
        print(f"shard {i}/{shards}: {len(rep.get('suites') or {})} suites, all reported")
    if problems:
        print("\nSHARDS DO NOT ADD UP TO THE PLAN:")
        for p in problems:
            print("  " + p)
        return 1
    print(f"\n{total}/{total} planned suites ran across {shards} shards, each exactly once, all PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
