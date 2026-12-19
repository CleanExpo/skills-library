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
    python3 scripts/verify-estate-shards.py --self-test  # prove each of the three can fail

Stdlib only. Reads the Actions API with the job's own GITHUB_TOKEN (actions: read).
"""
from __future__ import annotations

import hashlib
import http.client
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
MAX_SHARDS = 64  # as run-estate-checks.py, which refuses a larger split itself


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


def api_list(path: str, key: str) -> list[dict]:
    """Every item of a paged API list, not only the first page."""
    items, page = [], 1
    while True:
        got = api(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}").get(key) or []
        items += got
        if len(got) < 100:
            return items
        page += 1


def plan_digest(plan: list[str]) -> str:
    """As run-estate-checks.py plan_digest(); local_plan() refuses if the two ever disagree."""
    return hashlib.sha256("\n".join(sorted(plan)).encode()).hexdigest()


def local_plan(shards: int) -> list[str]:
    """The planned suites by name, from the runner itself (one owner of the plan)."""
    out = subprocess.run([sys.executable, str(RUNNER), "--partition", str(shards)],
                         cwd=ROOT, capture_output=True, text=True)
    print(out.stdout, end="")
    if out.returncode != 0:
        raise SystemExit("the plan itself does not partition:\n" + out.stdout + out.stderr)
    m = re.search(r"total (\d+) of (\d+) planned suites; plan sha256 ([0-9a-f]{64})", out.stdout)
    plan = re.findall(r"^  plan  (\S+)$", out.stdout, re.M)
    if not m or not m.group(1) == m.group(2) == str(len(plan)) or m.group(3) != plan_digest(plan):
        raise SystemExit("could not read the plan from run-estate-checks.py --partition")
    return plan


def check_reports(reports: dict[int, dict], shards: int, plan: list[str]) -> list[str]:
    """Empty when the reports, together, are exactly the plan and all passed."""
    problems = []
    digest, total = plan_digest(plan), len(plan)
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
    # By name, never by count: one unplanned suite must not stand in for one that never ran.
    if missing := sorted(set(plan) - set(seen)):
        problems.append(f"planned but in no shard's report: {missing}")
    if extra := sorted(set(seen) - set(plan)):
        problems.append(f"reported but not in the plan: {extra}")
    return problems


def wait_for_jobs(repo: str, run: str, shards: int, deadline: float) -> None:
    while True:
        jobs = api_list(f"repos/{repo}/actions/runs/{run}/jobs?filter=latest", "jobs")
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
    arts = api_list(f"repos/{repo}/actions/runs/{run}/artifacts", "artifacts")
    reports = {}
    for i in [*range(1, shards + 1), MACOS]:
        named = [a for a in arts if a.get("name") == f"estate-shard-{i}" and not a.get("expired")]
        if not named:
            continue
        newest = max(named, key=lambda a: a.get("created_at") or "")
        data = api(newest["archive_download_url"], raw=True)
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                report = json.loads(z.read(f"shard-{i}.json"))
            if not all(isinstance(result, dict) for result in report["suites"].values()):
                raise TypeError("a suite has no result")
        except (zipfile.BadZipFile, KeyError, ValueError, TypeError, AttributeError) as e:
            # Left out, so check_reports() refuses it as missing and names its suites.
            print(f"shard {i}: its report cannot be read ({type(e).__name__}: {e})")
            continue
        reports[i] = report
    return reports


def settings(environ) -> tuple[int, str, str, float]:
    """-> (shards, repository, run id, seconds to wait). Anything missing or malformed is refused
    by name before the first API call."""
    missing = [k for k in ("SHARDS", "GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_TOKEN")
               if not environ.get(k, "").strip()]
    if missing:
        raise SystemExit(f"not set: {', '.join(missing)}")
    if not re.fullmatch(r"[1-9][0-9]?", environ["SHARDS"]) or int(environ["SHARDS"]) > MAX_SHARDS:
        raise SystemExit(f"SHARDS must be a whole number from 1 to {MAX_SHARDS}, not {environ['SHARDS']!r}")
    wait = environ.get("SHARD_WAIT_S", "3000")
    if not re.fullmatch(r"[0-9]{1,6}", wait):
        raise SystemExit(f"SHARD_WAIT_S must be a whole number of seconds, not {wait!r}")
    return int(environ["SHARDS"]), environ["GITHUB_REPOSITORY"], environ["GITHUB_RUN_ID"], float(wait)


def _with_api(fake, call):
    """call() with the Actions API replaced and no real sleeping: -> (result, SystemExit text)."""
    global api, POLL_S
    real, api, POLL_S = (api, POLL_S), fake, 0
    try:
        return call(), None
    except SystemExit as e:
        return None, str(e)
    finally:
        api, POLL_S = real


def _self_test_waiting() -> list[tuple[str, bool]]:
    def job(name, status="completed", conclusion="success"):
        return {"name": f"suites ({name})", "status": status, "conclusion": conclusion}
    two, mac = job("shard 2/2"), job("macos")
    running = job("shard 1/2", "in_progress", None)

    def wait(*polls, left=60.0):
        # One list of jobs per poll. A poll past the last one is a wait that should have ended.
        queue = list(polls)
        def fake(path, raw=False):
            if not queue:
                raise SystemExit("polled again")
            return {"jobs": queue.pop(0)}
        return _with_api(fake, lambda: wait_for_jobs("o/r", "1", 2, time.time() + left))[1]

    bad = [wait([job("shard 1/2", conclusion=c), two, mac]) for c in ("failure", "cancelled", "skipped")]
    return [
        ("shards that all pass end the wait, after polling while one runs",
         wait([running, two, mac], [job("shard 1/2"), two, mac]) is None),
        ("a failed, cancelled or skipped shard job is refused", all("did not pass" in str(b) for b in bad)),
        ("a shard still running at the deadline is refused", "timed out" in str(wait([running, two, mac], left=-1))),
        ("a shard job that never appears is refused", "timed out" in str(wait([two, mac], left=-1))),
        ("a job from a split of another size is refused", "SHARDS is 2" in str(wait([job("shard 1/3"), two, mac]))),
    ]


def _self_test_fetching() -> list[tuple[str, bool]]:
    def art(name, day, key, expired=False):
        return {"name": name, "created_at": f"2026-01-0{day}T00:00:00Z", "expired": expired,
                "archive_download_url": key}

    def fetch(arts):
        def fake(path, raw=False):
            if not raw:
                page = int(re.search(r"[?&]page=(\d+)", path).group(1))
                return {"artifacts": arts[(page - 1) * 100:page * 100]}
            blob, (shard, mark) = io.BytesIO(), path.split(":")
            with zipfile.ZipFile(blob, "w") as z:
                z.writestr(f"shard-{shard}.json", json.dumps({"mark": mark, "suites": {}}))
            return blob.getvalue()
        got, _ = _with_api(fake, lambda: fetch_reports("o/r", "1", 2))
        return {k: r["mark"] for k, r in (got or {}).items()}

    many = [art(f"other-{n}", 1, "1:other") for n in range(150)]
    return [
        ("the newest attempt's report is the one read",
         fetch([art("estate-shard-1", 1, "1:old"), art("estate-shard-1", 3, "1:new"),
                art("estate-shard-1", 2, "1:mid")]) == {1: "new"}),
        ("an expired report counts as missing",
         fetch([art("estate-shard-1", 1, "1:gone", expired=True), art("estate-shard-macos", 1, "macos:m")])
         == {MACOS: "m"}),
        ("a report past the first page of artefacts is found",
         fetch([*many, art("estate-shard-2", 1, "2:late")]) == {2: "late"}),
    ]


def self_test() -> int:
    plan = ["a", "b", "c", "d"]
    def rep(i, suites, **kw):
        return {"shard": i, "of": 0 if i == MACOS else 2, "plan_total": 4, "plan_sha256": plan_digest(plan),
                "suites": {s: {"status": "PASS"} for s in suites}, **kw}
    mac = {MACOS: rep(MACOS, [])}
    good = {1: rep(1, ["a", "b"]), 2: rep(2, ["c"]), MACOS: rep(MACOS, ["d"])}
    cases = [
        ("a whole, passing split reports nothing", good, None),
        ("a dropped suite is caught", {1: rep(1, ["a", "b"]), 2: rep(2, ["c"]), **mac}, "no shard's report: ['d']"),
        ("an unplanned suite in place of a planned one is caught",
         {1: rep(1, ["a", "b"]), 2: rep(2, ["c", "e"]), **mac}, "not in the plan: ['e']"),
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
        problems = check_reports(reports, 2, plan)
        ok = (not problems) if expect is None else any(expect in p for p in problems)
        print(f"{'ok  ' if ok else 'FAIL'}  {name}")
        failed += 0 if ok else 1
    names_ok = (JOB_NAME.match("suites (shard 3/8)") is not None
                and JOB_NAME.match("suites (macos)").group(1) is None
                and JOB_NAME.match("suites (shard 3/8) extra") is None)
    print(f"{'ok  ' if names_ok else 'FAIL'}  the shard job name is matched exactly")
    failed += 0 if names_ok else 1
    for name, ok in _self_test_waiting() + _self_test_fetching():
        print(f"{'ok  ' if ok else 'FAIL'}  {name}")
        failed += 0 if ok else 1
    print("\nself-test: " + ("all controls held" if not failed else f"{failed} BROKEN"))
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    shards, repo, run, wait = settings(os.environ)
    plan = local_plan(shards)
    deadline = time.time() + wait
    try:
        wait_for_jobs(repo, run, shards, deadline)
        reports = fetch_reports(repo, run, shards)
    except (OSError, ValueError, http.client.HTTPException) as e:  # URLError and HTTPError are OSError
        print(f"the Actions API could not be read: {type(e).__name__}: {e}")
        return 1
    problems = check_reports(reports, shards, plan)
    for i, rep in sorted(reports.items(), key=lambda kv: str(kv[0])):
        print(f"shard {i}/{shards}: {len(rep.get('suites') or {})} suites, all reported")
    if problems:
        print("\nSHARDS DO NOT ADD UP TO THE PLAN:")
        for p in problems:
            print("  " + p)
        return 1
    print(f"\n{len(plan)}/{len(plan)} planned suites ran across {shards} shards, each exactly once, all PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
