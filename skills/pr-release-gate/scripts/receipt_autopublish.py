#!/usr/bin/env python3
"""Post earned release receipts the moment a PR's other required checks go green.

WHY (founder, 25/10/2026: "find and fix permanently"): `publish` can only post the
`nexus/release-receipt` status once every other required check on the head is green, so
it has to be re-run minutes after the push. When the agent that earned the receipt had
already moved on, or the PR was opened by an automation instead of `pr-create`, nobody
re-ran it and the PR sat BLOCKED with everything green (#1247: 9 min, #1251).

This closes that hand-off gap and nothing else. It never issues a receipt, reviews,
pushes, readies or merges. For each open PR it finds a worktree on THIS machine whose
HEAD is the PR head and that holds a receipt, then calls `pr_release_gate.py publish`,
which re-runs the full verification itself and refuses anything not earned. PRs that
are green but have no receipt on this machine are listed in the stall file so an owner
is named instead of the PR waiting silently.

Which repos: Unite-Group and skills-library are listed below. Every other repo is DISCOVERED
from the checkouts on this machine (DISCOVERY_ROOTS plus RECEIPT_AUTOPUBLISH_ROOTS), and is
only asked about on GitHub while one of its worktrees here holds a receipt file. Repos in
EXCLUDED_REPOS (CCW-CRM) are dropped before any GitHub call. WHY: the same stall kept recurring
on a repo nobody had listed (Unite-Group, then skills-library #131 on 26/10/2026, then
RestoreAssist #2543 on 13/11/2026); a hand-kept list cannot cover a repo nobody has added yet.

Run by launchd every 2 minutes (install/install-receipt-autopublish.py).
"""
from __future__ import annotations

import glob
import json
import os
import re
import signal
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = os.environ.get("RECEIPT_AUTOPUBLISH_REPO", "CleanExpo/Unite-Group")
CONTEXT = "nexus/release-receipt"
GATE = Path(__file__).with_name("pr_release_gate.py")
HOME = Path.home()
# Every place a Unite-Group checkout or worktree lives on the fleet machines.
ROOT_GLOBS = [
    str(HOME / "Unite-Group"),
    str(HOME / "wt-*"),
    str(HOME / "Unite-Group/.worktrees/*"),
    "/Volumes/Mini Mini 2T Storage/worktrees/Unite-Group/*",
    "/Volumes/Storage Unit/worktrees/Unite-Group/*",
]
# Repos listed by hand: they always get a GitHub look (stall reporting needs it even with no
# local receipt). skills-library (#131 sat green with no receipt on 26/10/2026) lives at
# ~/.claude; `git worktree list` there names every worktree of it on this machine.
EXTRA_REPOS = {"CleanExpo/skills-library": [str(HOME / ".claude")]}
# Where checkouts of any other repo live. Each is a glob; a match that is a git checkout is a
# root, and `git worktree list` from it finds its linked worktrees.
DISCOVERY_ROOTS = [
    *ROOT_GLOBS,
    str(HOME / ".claude"),
    "/Volumes/Mini Mini 2T Storage/code/*",
    str(HOME / "*"),
    "/Volumes/MacBook SSD EXT/agent-work/*",
    "/Volumes/MacBook SSD EXT/claude-worktrees/*",
]
# Hands-off repos, lower case owner/repo. FLOOR: this constant is never overridden, only added to
# (RECEIPT_AUTOPUBLISH_EXCLUDE, comma separated). CCW-CRM: founder lock 13/11/2026, "We are currently
# not touching CCW-CRM. That is between Toby and Rana now." Estate manifest:
# /Volumes/Mini Mini 2T Storage/.migration/estate/manifests/CCW-CRM.tsv (prose header only, no
# machine-readable list, so it is not parsed). An excluded repo gets no gh call and no publish.
EXCLUDED_REPOS = frozenset({"cleanexpo/ccw-crm"})
# Repository names refused under any owner (UNI-3748): a moved or forked copy is as hands-off.
EXCLUDED_NAMES = frozenset({"ccw-crm", "ccw-warehouse"})
STATE_DIR = HOME / ".claude/state/receipt-autopublish"
STALL_FILE = Path(os.environ.get(
    "RECEIPT_AUTOPUBLISH_STALL_FILE",
    "/Volumes/Mini Mini 2T Storage/session-handoffs/RECEIPT-STALLS.md"))
STALL_MINUTES = 5
# The pull-request owner's watcher (UNI-3748) rides on this 2-minute job.
WATCHER = Path(__file__).with_name("shepherd_watch.py")
WATCHER_LIMIT = 60


def now() -> datetime:
    return datetime.now(timezone.utc)


def log(msg: str) -> None:
    print(f"{now().strftime('%Y-%m-%dT%H:%M:%SZ')} {msg}", flush=True)


def run(cmd: list[str], cwd: str | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith("GIT_") or k in ("GH_HOST", "GH_REPO"))}
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, timeout=timeout)


def gh_json(*args: str):
    cp = run(["gh", *args])
    if cp.returncode:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {cp.stderr.strip()[:200]}")
    return json.loads(cp.stdout)


def git(wt: str, *args: str) -> str:
    cp = run(["git", "-C", wt, *args], timeout=30)
    return cp.stdout.strip() if cp.returncode == 0 else ""


def _load_gate():
    """pr_release_gate.py is the one owner of the GitHub-origin parser and of the publication
    policy (classic protection plus repository/organisation rulesets). Call it, never copy it."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("pr_release_gate_for_autopublish", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_GATE_MOD = None


def gate():
    global _GATE_MOD
    if _GATE_MOD is None:
        _GATE_MOD = _load_gate()
    return _GATE_MOD


_BARE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+)$")
_USERINFO = re.compile(r"^(https://)[^/@\s]+@")


def canonical_repo(text: str) -> str | None:
    """The one strict parser. A github.com https/ssh/git@ origin URL or a bare owner/repo becomes
    "owner/repo" (original case kept; compare with .lower()). Anything else, including a lookalike
    host or a malformed value, is None. Every repo name from any source goes through this."""
    text = (text or "").strip()
    if not text:
        return None
    bare = _BARE.match(text)
    if bare and bare.group(2) not in {".", "..", ".git"}:
        name = bare.group(2)
        return f"{bare.group(1)}/{name[:-4] if name.lower().endswith('.git') else name}"
    try:
        return gate().origin_github_repo(_USERINFO.sub(r"\1", text))
    except ValueError:
        return None


def same_repo(url: str, repo: str) -> bool:
    """True only when the remote URL names exactly owner/repo (not a fork or lookalike)."""
    a, b = canonical_repo(url), canonical_repo(repo)
    return bool(a) and bool(b) and a.lower() == b.lower()


def canonical_list(raw: str, what: str) -> list[str]:
    """Comma separated repo names, each through canonical_repo; an invalid entry is dropped and logged."""
    out = []
    for item in raw.split(","):
        if not item.strip():
            continue
        c = canonical_repo(item)
        if c is None:
            log(f"IGNORED invalid repo {item.strip()!r} in {what}")
        elif c not in out:
            out.append(c)
    return out


def excluded_repos() -> set[str]:
    extra = canonical_list(os.environ.get("RECEIPT_AUTOPUBLISH_EXCLUDE", ""), "RECEIPT_AUTOPUBLISH_EXCLUDE")
    floor = [canonical_repo(r) or r for r in EXCLUDED_REPOS]
    return {r.lower() for r in [*floor, *extra]}


def is_excluded(repo: str) -> bool:
    """Canonical forms only. A name that cannot be parsed is treated as excluded (fail closed)."""
    c = canonical_repo(repo)
    return c is None or c.lower() in excluded_repos() or c.lower().split("/")[1] in EXCLUDED_NAMES


def discover_repos(errors: list[str] | None = None) -> dict[str, list[str]]:
    """owner/repo -> checkout roots on this machine, read from each root's origin URL.
    Excluded repos are dropped here, before anything can ask GitHub about them. One broken
    root is appended to `errors` (owned by the caller's run) and skipped; it never stops the others."""
    errors = [] if errors is None else errors
    patterns = list(DISCOVERY_ROOTS) + [p for p in os.environ.get("RECEIPT_AUTOPUBLISH_ROOTS", "").split(os.pathsep) if p]
    found: dict[str, tuple[str, list[str]]] = {}
    for pattern in patterns:
        for root in sorted(glob.glob(pattern)):
            try:
                if not os.path.isdir(root) or not os.path.exists(os.path.join(root, ".git")):
                    continue
                name = canonical_repo(git(root, "config", "--get", "remote.origin.url"))
                if not name or is_excluded(name):
                    continue
                roots = found.setdefault(name.lower(), (name, []))[1]
                if root not in roots:
                    roots.append(root)
            except Exception as exc:  # TimeoutExpired, OSError: this root only
                errors.append(root)
                log(f"ERROR discovery {root}: {exc}")
    return {name: roots for name, roots in found.values()}


def is_listed(repo: str) -> bool:
    c = (canonical_repo(repo) or repo).lower()
    return c in {(canonical_repo(r) or r).lower() for r in [REPO, *EXTRA_REPOS]}


def repos(errors: list[str] | None = None) -> list[tuple[str, list[str]]]:
    """(repo, root globs) to scan. RECEIPT_AUTOPUBLISH_REPO set means that one repo only, as before.
    Otherwise the listed repos, then every other repo found in the checkouts on this machine.
    Problems are appended to `errors`, which the caller owns, so no run sees another run's errors."""
    errors = [] if errors is None else errors
    if "RECEIPT_AUTOPUBLISH_REPO" in os.environ:
        listed = [(REPO, ROOT_GLOBS)]
    else:
        listed = [(REPO, ROOT_GLOBS)] + [(r, g) for r, g in EXTRA_REPOS.items() if r != REPO]
        listed += [(r, [glob.escape(x) for x in roots]) for r, roots in discover_repos(errors).items() if not is_listed(r)]
    out = []
    for r, g in listed:
        c = canonical_repo(r)
        if c is None:
            errors.append(r)
            log(f"IGNORED invalid repo {r!r}")
        elif not is_excluded(c):  # also guards the listed repos and the override
            out.append((c, g))
    return out


def worktrees(repo: str | None = None, globs: list[str] | None = None) -> dict[str, list[str]]:
    """Map head SHA -> worktrees on this machine that hold a receipt file."""
    repo = repo or REPO
    seen: set[str] = set()
    for pattern in ROOT_GLOBS if globs is None else globs:
        for root in glob.glob(pattern):
            if not os.path.isdir(root) or not git(root, "rev-parse", "--git-dir"):
                continue
            listing = git(root, "worktree", "list", "--porcelain")
            for line in listing.splitlines():
                if line.startswith("worktree "):
                    seen.add(line[len("worktree "):])
    heads: dict[str, list[str]] = {}
    for wt in sorted(seen):
        if not os.path.isdir(wt) or not same_repo(git(wt, "config", "--get", "remote.origin.url"), repo):
            continue
        receipt = git(wt, "rev-parse", "--git-path", "pr-release-gate.json")
        if not receipt:
            continue
        rpath = receipt if os.path.isabs(receipt) else os.path.join(wt, receipt)
        if not os.path.isfile(rpath):
            continue
        head = git(wt, "rev-parse", "HEAD")
        if head:
            heads.setdefault(head, []).append(wt)
    return heads


def publisher_id() -> int:
    """The account `publish` posts the receipt as. A same-name status from anyone else
    proves nothing, so it must not make us skip the PR."""
    me = gh_json("api", "user")
    if not isinstance(me, dict) or type(me.get("id")) is not int:
        raise RuntimeError("could not establish the authenticated GitHub account")
    return me["id"]


def receipt_description_pattern():
    """One receipt-reader policy, derived from the registry rather than vendor copies.

    Admission still belongs to the release gate. A status cannot enable a disabled,
    unknown, metered or non-CLI lane. Unreadable registry data raises, never falls back.
    Older disabled lane labels remain historical data, not current release authority.
    """
    # Keep this a statically visible import: tier_classify follows this dependency
    # so changing the registry cannot become a Tier 2 self-authorisation.
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.append(scripts)
    import lane_registry as registry
    reviewers = sorted(row["id"] for row in registry.LANES
                       if row.get("enabled") is True
                       and row.get("transport") == "cli"
                       and row.get("cost_class") == "owned_subscription"
                       and row.get("credential", {}).get("kind") == "binary"
                       and {registry.SHELL, registry.FILE_REVIEW}.intersection(
                           row.get("capabilities", [])))
    names = "|".join(re.escape(name) for name in reviewers)
    return re.compile(r"PASS reviewer=(?:" + names + r") review=[0-9a-f]{12}"
                      if names else r"(?!)")


RECEIPT_DESCRIPTION = receipt_description_pattern()


LIST_PAGE = 100
LIST_PAGES = 50


def whole_list(read, url: str, error=RuntimeError) -> list:
    """Every item of a GitHub endpoint that answers a bare array, such as a commit's statuses.
    `url` ends ?per_page=100; pages are read until one comes back short. A page that is not a
    list, or a list still full after LIST_PAGES pages, raises: part of a list is never all of it."""
    found: list = []
    for number in range(1, LIST_PAGES + 1):
        part = read(["api", url if number == 1 else f"{url}&page={number}"])
        if not isinstance(part, list):
            raise error(f"page {number} of {url.split('?')[0]} is not a list: {str(part)[:200]}")
        found += part
        if len(part) < LIST_PAGE:
            return found
    raise error(f"{url.split('?')[0]} is still full after {LIST_PAGES} pages; not all of it was read")


def has_receipt(sha: str, actor: int, repo: str | None = None) -> bool:
    """True only for a success receipt status created by `actor` carrying the gate's
    own description shape. Used ONLY for a PR with no local receipt to verify against;
    where this machine holds the receipt, `publish` decides (it is idempotent)."""
    statuses = whole_list(lambda args: gh_json(*args), f"repos/{repo or REPO}/commits/{sha}/statuses?per_page=100")
    latest = next((s for s in statuses if s.get("context") == CONTEXT), None)
    return bool(latest and latest.get("state") == "success"
                and (latest.get("creator") or {}).get("id") == actor
                and RECEIPT_DESCRIPTION.fullmatch(str(latest.get("description") or "")))


ROLLUP_CUT = 100  # gh pr list asks for statusCheckRollup contexts(first:100) and reads no further


def rollup_cut(pr: dict) -> bool:
    """Whether the checks listed for this pull request may be only the first of them."""
    rollup = pr.get("statusCheckRollup")
    return isinstance(rollup, list) and len(rollup) >= ROLLUP_CUT


def others_green(pr: dict) -> tuple[bool, datetime | None]:
    """True only when the check data is present and every check on the head (bar our own
    receipt) has finished successfully. Missing, empty, unknown or still-running data is
    NOT green: an unavailable check must never read as a pass. Returns the last completion."""
    rollup = pr.get("statusCheckRollup")
    if not isinstance(rollup, list) or not rollup or rollup_cut(pr):
        return False, None
    last = None
    seen = 0
    for c in rollup:
        name = c.get("name") or c.get("context")
        if name == CONTEXT:
            continue
        seen += 1
        if c.get("__typename") == "StatusContext" or ("state" in c and "conclusion" not in c):
            if c.get("state") != "SUCCESS":
                return False, None
            continue
        if c.get("status") != "COMPLETED":
            return False, None
        if c.get("conclusion") not in ("SUCCESS", "SKIPPED", "NEUTRAL"):
            return False, None
        done = c.get("completedAt")
        if done:
            try:
                t = datetime.fromisoformat(done.replace("Z", "+00:00"))
            except ValueError:
                return False, None
            last = t if last is None or t > last else last
    if seen == 0:
        return False, None
    return True, last


PR_LIMIT = 500


def open_prs(repo: str, fields: str) -> list:
    """All open PRs. A result as long as the limit may be truncated, so it is an error."""
    prs = gh_json("pr", "list", "--repo", repo, "--state", "open", "--limit", str(PR_LIMIT), "--json", fields)
    if not isinstance(prs, list):
        raise RuntimeError(f"unexpected pr list response for {repo}")
    if len(prs) >= PR_LIMIT:
        raise RuntimeError(f"{repo}: {len(prs)} open PRs reaches the scan limit {PR_LIMIT}; list may be incomplete")
    return prs


def main() -> int:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    actor = publisher_id()
    stalls: list = []
    failed: list[str] = []
    todo = repos(failed)  # discovery problems land in this run's list only
    for repo, globs in todo:
        try:   # one repo failing (API error, protection unreadable) must not stop the others
            publish_repo(repo, globs, actor, stalls)
        except Exception as exc:  # one repo's failure is logged and makes this pass exit 1
            failed.append(repo)
            log(f"ERROR {repo}: {exc}")
    for repo in canonical_list(",".join(THREAD_REPOS), "RECEIPT_AUTOPUBLISH_THREAD_REPOS"):
        if is_excluded(repo):
            continue
        for pr in open_prs(repo, "number,headRefOid,headRefName,isDraft,statusCheckRollup"):
            said = any(p.get("cut") and (p["repo"], p["number"]) == (repo, pr["number"]) for p, _ in stalls)
            if not pr["isDraft"] and rollup_cut(pr) and not said:
                stalls.append(({**pr, "repo": repo, "cut": True}, None))
            if pr["isDraft"] or not others_green(pr)[0]:
                continue
            open_threads = unresolved_threads(repo, pr["number"])
            if open_threads:
                stalls.append(({**pr, "repo": repo, "threads": open_threads}, None))
    write_stalls(stalls)
    return 1 if failed else 0


def publish_repo(repo: str, globs: list[str], actor: int, stalls: list) -> None:
    if is_excluded(repo):
        return
    heads = worktrees(repo, globs)
    discovered = not is_listed(repo)
    if discovered and not heads:
        return  # nothing here holds a receipt for it: no GitHub call (bounds the API cost)
    if discovered:
        # The gate's own policy reader: classic protection plus repository/organisation rulesets.
        try:
            policy, _ = gate().publication_policy(Path(next(iter(next(iter(heads.values()))))), repo)
        except ValueError as exc:
            raise RuntimeError(f"{repo}: required-check policy unreadable: {exc}") from exc
        required = [c for c, _app in policy]
    else:
        required = gh_json("api", f"repos/{repo}/branches/main/protection/required_status_checks").get("contexts", [])
    if discovered and CONTEXT not in required:
        log(f"SKIP {repo}: main does not require {CONTEXT}")
        return
    prs = open_prs(repo, "number,title,headRefOid,headRefName,isDraft,statusCheckRollup")
    for pr in prs:
        pr = {**pr, "repo": repo}
        sha = pr["headRefOid"]
        if rollup_cut(pr):  # neither "green" nor "never ran" can be said from part of the list
            stalls.append(({**pr, "cut": True}, None))
            continue
        # A hand-started (workflow_dispatch) run is NOT counted for the PR by GitHub: #1257 and
        # #1259 (25/10) sat BLOCKED with every dispatch check green. Name it instead of waiting silently.
        present = {c.get("name") or c.get("context") for c in pr.get("statusCheckRollup") or []}
        missing = [r for r in required if r != CONTEXT and r not in present]
        if missing:
            stalls.append(({**pr, "missing": missing}, None))
            continue
        green, last = others_green(pr)
        if not green:
            continue
        holders = heads.get(sha, [])
        if not holders and has_receipt(sha, actor, repo):
            continue
        if not holders:
            waited = round((now() - last).total_seconds() / 60) if last else None
            if waited is None or waited >= STALL_MINUTES:
                stalls.append((pr, waited))
            continue
        for wt in holders:
            cp = run([sys.executable, str(GATE), "publish", "--repo-path", wt], timeout=600)
            tail = (cp.stdout + cp.stderr).strip().splitlines()[-1:] or [""]
            log(f"{pr.get('repo', REPO)} #{pr['number']} {sha[:8]} publish rc={cp.returncode} wt={wt} :: {tail[0][:240]}")
            if cp.returncode == 0:
                break
        else:
            stalls.append((pr, None))


# Repos whose main requires every review conversation resolved: a green PR with an open
# thread cannot merge, and nothing else says so (Synthex #1086 sat green overnight).
THREAD_REPOS = [r for r in os.environ.get(
    "RECEIPT_AUTOPUBLISH_THREAD_REPOS", "CleanExpo/Unite-Group,CleanExpo/Synthex").split(",") if r]  # canonicalised in main()


def unresolved_threads(repo: str, number: int) -> int:
    """Unresolved review threads, following every page. Incomplete data raises."""
    owner, name = repo.split("/", 1)
    query = ("query($o:String!,$n:String!,$p:Int!,$c:String){repository(owner:$o,name:$n){pullRequest(number:$p)"
             "{reviewThreads(first:100,after:$c){pageInfo{hasNextPage endCursor}nodes{isResolved}}}}}")
    cursor = None
    open_count = 0
    for _ in range(100):
        args = ["api", "graphql", "-f", f"query={query}", "-F", f"o={owner}", "-F", f"n={name}",
                "-F", f"p={number}"]
        if cursor:
            args += ["-f", f"c={cursor}"]
        data = gh_json(*args)
        if not isinstance(data, dict) or data.get("errors"):
            raise RuntimeError(f"{repo} #{number}: GraphQL returned errors; thread count unknown")
        try:
            threads = data["data"]["repository"]["pullRequest"]["reviewThreads"]
            nodes, info = threads["nodes"], threads["pageInfo"]
        except (KeyError, TypeError) as exc:
            raise RuntimeError(f"{repo} #{number}: malformed reviewThreads response") from exc
        if (not isinstance(nodes, list) or not isinstance(info, dict)
                or not isinstance(info.get("hasNextPage"), bool)
                or any(not isinstance(n, dict) or not isinstance(n.get("isResolved"), bool) for n in nodes)):
            raise RuntimeError(f"{repo} #{number}: malformed reviewThreads page")
        open_count += sum(1 for n in nodes if not n["isResolved"])
        if not info["hasNextPage"]:
            return open_count
        cursor = info.get("endCursor")
        if not isinstance(cursor, str) or not cursor:
            raise RuntimeError(f"{repo} #{number}: reviewThreads has a next page but no cursor")
    raise RuntimeError(f"{repo} #{number}: reviewThreads pagination did not finish")


def write_stalls(stalls: list) -> None:
    lines = ["# Release receipt stalls (written by receipt_autopublish.py on "
             f"{os.uname().nodename}, {now().strftime('%Y-%m-%d %H:%M UTC')})", ""]
    if not stalls:
        lines.append("None. Every open PR that is green has its receipt, or is still running checks.")
    for pr, waited in stalls:
        if pr.get("cut"):
            lines.append(f"- {pr['repo']} #{pr['number']} {pr['headRefName']} head {pr['headRefOid'][:12]}: GitHub "
                         f"lists only the first {ROLLUP_CUT} checks here, so whether all are green is unknown and "
                         "nothing is published from this pass. Owner: the lane that built it reads every check on "
                         "this head and runs the gate.")
            continue
        if pr.get("missing"):
            lines.append(f"- {pr['repo']} #{pr['number']} {pr['headRefName']} head {pr['headRefOid'][:12]}: "
                         f"{len(pr['missing'])} required check(s) never ran FOR THIS PR (a hand-started run does "
                         "not count). Owner: the lane that built it rebases the branch onto current main and "
                         "pushes, so the push run counts; then the gate re-issues the receipt.")
            continue
        if pr.get("threads"):
            lines.append(f"- {pr['repo']} #{pr['number']} {pr['headRefName']}: every check green, but "
                         f"{pr['threads']} review thread(s) unresolved, so it cannot merge. Owner: the lane that "
                         "built it fixes valid findings (new head, gate) or replies with a reason, then resolves.")
            continue
        lines.append(f"- {pr.get('repo', REPO)} #{pr['number']} {pr['headRefName']} head {pr['headRefOid'][:12]}: every other check green"
                     f"{f' for {waited} min' if waited is not None else ''}, but no receipt for this head on this "
                     "machine. Owner: the lane that built it runs the gate (review, issue, publish) on this exact head.")
    try:
        if STALL_FILE.parent.is_dir():
            STALL_FILE.write_text("\n".join(lines) + "\n")
    except OSError as exc:
        log(f"could not write stall file: {exc}")
    for pr, waited in stalls:
        if pr.get("cut"):
            log(f"STALL {pr['repo']} #{pr['number']} {pr['headRefOid'][:8]} checks unknown: only the first "
                f"{ROLLUP_CUT} were listed")
            continue
        if pr.get("missing"):
            log(f"STALL {pr.get('repo', REPO)} #{pr['number']} {pr['headRefOid'][:8]} required checks never ran for the PR: {len(pr['missing'])}")
            continue
        if pr.get("threads"):
            log(f"STALL {pr['repo']} #{pr['number']} green, {pr['threads']} unresolved thread(s)")
            continue
        log(f"STALL {pr.get('repo', REPO)} #{pr['number']} {pr['headRefOid'][:8]} green, no local receipt (waited {waited} min)")


def start_watcher() -> None:
    """Run the watcher once, before publishing. A child in its own group with its own limit, and
    nothing that happens to it reaches the publishing pass: it is logged and that is all."""
    try:
        p = subprocess.Popen([sys.executable, str(WATCHER)], stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            code = p.wait(WATCHER_LIMIT)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait(10)
            log(f"WATCHER stopped after {WATCHER_LIMIT} s")
            return
        if code:
            log(f"WATCHER exit {code}")
    except Exception as exc:
        log(f"WATCHER not run: {type(exc).__name__}: {exc}")


if __name__ == "__main__":  # only the job itself: a caller of main() starts no watcher
    start_watcher()
    try:
        sys.exit(main())
    except Exception as exc:  # launchd keeps running us; a failed pass must be loud, not silent
        log(f"ERROR {exc}")
        sys.exit(1)
