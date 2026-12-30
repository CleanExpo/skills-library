#!/usr/bin/env python3
"""Is this PR ready for the founder to press Merge? Read-only.

  python3 pr_merge_ready.py --repo owner/repo --pr N [--head SHA] [--wait SECONDS]

READY needs all of: PR open and not draft, head equals --head when given, every
check run, commit status and workflow run on the head finished green, the independent
release receipt on the exact head, zero unresolved review threads, and GitHub's
mergeStateStatus CLEAN, or UNSTABLE only when the sole non-green checks come from
the Cursor GitHub app. A repo that requires conversation resolution stays BLOCKED
with every check green while one thread is open; this is the check that catches it.

The independent review is attested on the exact head by the `nexus/release-receipt`
status that `pr_release_gate.py publish` writes. The latest such status counts only
when it is state success, was created by the gate publisher, and fully matches
receipt_autopublish.RECEIPT_DESCRIPTION. That single owner derives reviewer identities
from enabled subscription CLI review lanes in lane_registry.py. The actual reviewer
is retained; this reader does not create or admit a review. B2 admission and the B5
bootstrap ruling remain separate prerequisites. Unknown and disabled reviewers fail
closed. CodeRabbit is not a review lane (founder, 16/11/2026).

The status list endpoint is read because the combined-status answer does not say who
created a status. No receipt is pending; a foreign creator or invalid shape is hard.
CodeRabbit statuses and Cursor GitHub-app check runs remain ignored by the shared CI
reader. Open review threads still block regardless of author.

--wait polls every 30s while something is still pending (checks running, receipt
not published on the head, merge state UNKNOWN). A hard blocker (failed check, open
thread, wrong head) stops at once. When the window ends with something still pending
the answer is NOT_READY and each missing thing is named.
Exit 0 READY, 1 NOT_READY, 2 could not read GitHub, 5 NOT_READY because GitHub refused to start a job
for account billing (never_started_report; the first line of output then says so).

A program that reports on many PRs (pr_shepherd.py) calls verdict(), which returns the
rule's answer as one word. It must not rebuild "ready" from check summaries of its own:
on 28/11/2026 the shepherd's own copy called two PRs with open threads merge-ready.
"""
import argparse
import base64
import datetime
import json
import re
import urllib.parse
import subprocess
import sys
import time

from receipt_autopublish import CONTEXT as RECEIPT_CONTEXT, RECEIPT_DESCRIPTION, publisher_id

GREEN = {"success", "skipped", "neutral"}
IGNORED_STATUSES = {"CodeRabbit"}  # founder, 16/11/2026: stop using CodeRabbit
IGNORED_CHECK_APPS = {"cursor"}  # founder, 18/11/2026: Cursor GitHub app is not a lane we use; its checks never finish.
DRAFT = "PR is a draft"
FOUNDER_STEPS_FILE = ".github/pr-release-gate-founder-steps.json"
ACTIONS_APP = "github-actions"  # the only app whose check runs a declared workflow produces
FOUNDER_STEP = "founder step: "  # prefix of a pending item that waits on the founder, not on CI
# The merge states GitHub gives a draft that has nothing else wrong (measured 28/11/2026:
# BLOCKED; DIRTY when it conflicts with main). An allow-list: a state not named here is not ready.
DRAFT_MERGE_STATES = {"BLOCKED", "DRAFT", "CLEAN"}
QUERY = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
pullRequest(number:$n){state isDraft mergeStateStatus headRefOid
reviewThreads(first:100){pageInfo{hasNextPage} nodes{isResolved path line
comments(first:1){nodes{author{login} body}}}}}}}"""


# GitHub's own sentence, recorded in tests/fixtures/never_started_billing.json. A note counts only when
# it STARTS with it: GitHub adds settings advice after it, and a note that quotes it is not the refusal.
BILLING_TEXT = ("The job was not started because recent account payments have failed or your spending "
                "limit needs to be increased")
BILLING_CARD = "RA-8831"
EXIT_BILLING = 5  # the same number here and in ci_wait
NEVER_STARTED_JOBS = 10  # at most this many failed jobs are looked at, two reads each


class ReadError(Exception):
    """A failed or wrong-shape read. `status` is the HTTP status gh itself reported, or None."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


HTTP_STATUS_LINE = re.compile(r"gh: [^()\n]*\(HTTP ([0-9]{3})\)")


def http_status(stderr):
    """The HTTP status gh reports as the LAST line of its full stderr, exactly "gh: <text> (HTTP NNN)".

    One owner, used by every gh adapter before it truncates the message. The status counts only
    when that whole line has gh's own shape AND it is the only "(HTTP " in the text: a second
    status anywhere (a diagnostic, an upstream message) makes the answer ambiguous, so None,
    which every caller treats as an unread answer, never as a missing file."""
    text = (stderr or "").strip()
    lines = text.splitlines()
    m = HTTP_STATUS_LINE.fullmatch(lines[-1].strip()) if lines else None
    if not m or text.count("(HTTP ") != 1:
        return None
    return int(m.group(1))


# What a failed or wrong-shape read of GitHub raises (e.g. "repository": null, a missing
# field). It is unreadable: never a crash, never a guess, and never ready or not ready.
# The one owner of "this answer could not be read" (pr_merge_ready, ci_wait and the release filter
# all catch exactly this set): a malformed answer is unread, never a crash and never a verdict.
UNREADABLE = (ReadError, RuntimeError, ValueError, KeyError, TypeError, AttributeError)


GH_TIMEOUT = 120      # seconds for one gh call


def gh_run(args):
    """Run gh with args; return (exit code, stdout, stderr). Never raises: a gh that cannot be
    started or does not answer in time is a failed read like any other (exit 1), so it reaches
    the caller as ReadError, never as an escaped exception that discards what is already known."""
    try:
        p = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8",
                           timeout=GH_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:  # ValueError: output that is not UTF-8
        return 1, "", f"gh did not answer: {type(e).__name__}: {e}"
    return p.returncode, p.stdout, p.stderr


def make_call(run):
    """The one GitHub adapter (pr_merge_ready, ci_wait and auto_merge all read through it):
    a failed or unparsable answer raises ReadError, carrying the HTTP status when gh names one."""
    def call(args):
        rc, out, err = run(args)
        if rc != 0:
            # A rate-limit refusal (HTTP 403/429) lands here like any other failed read: gh's own
            # message names it, and the caller reports it as unknown, never as a failed check.
            raise ReadError(f"gh {' '.join(args[:2])} exit {rc}: {err.strip()[:300]}", status=http_status(err))
        try:
            return strict_json(out)
        except (ValueError, RecursionError):  # nesting too deep to parse is no reading either
            raise ReadError(f"gh {' '.join(args[:2])} answered something that is not JSON")
    return call


def gh(args):
    return make_call(gh_run)(args)


def fetch(repo, pr, publisher=None):
    """`publisher` is the receipt publisher's account id. Default: the account this machine's
    gh is logged in as (the one `publish` posts as). The tier2-auto-merge workflow runs on
    GITHUB_TOKEN, which cannot call /user, so it passes the id of the account listed in the
    base branch's .github/receipt-publishers.txt instead."""
    owner, name = repo.split("/", 1)
    data = gh(["api", "graphql", "-f", f"query={QUERY}", "-f", f"owner={owner}",
               "-f", f"name={name}", "-F", f"n={pr}"])
    p = (data.get("data") or {}).get("repository", {}).get("pullRequest")
    if not p:
        raise ReadError(f"PR {repo}#{pr} not readable: {json.dumps(data)[:300]}")
    sha = p["headRefOid"]
    # Newest first. The list (unlike the combined status) carries each status's creator.
    listed = gh(["api", f"repos/{repo}/commits/{sha}/statuses?per_page=100"])
    if not isinstance(listed, list):
        raise ReadError(f"status list for {sha[:8]} is not a list: {json.dumps(listed)[:200]}")
    p["receiptStatuses"] = [s for s in listed if s.get("context") == RECEIPT_CONTEXT]
    p["publisherId"] = publisher_id() if publisher is None else publisher
    # Read on every fetch, so a --wait loop sees a declaration change; ci_wait reads once per run.
    # Losing the declaration between polls only turns the founder step back into a failure.
    p["founderSteps"] = read_founder_steps(repo)
    runs, statuses, wf = read_checks(repo, sha)
    read_founder_markers(repo, runs, wf, p["founderSteps"], sha=sha)
    return p, runs, statuses, wf


def read_founder_steps(repo, call=None):
    """Read the (workflow, check, marker) steps a repository declares as founder steps, from its DEFAULT branch.

    A founder step is a check that is red by design until the founder acts, e.g. RestoreAssist's
    "Migration applied on production", red until the migration is applied to production. It is
    never green while red; it is only named for what it is, so a waiter can keep waiting on the
    other checks instead of stopping as failed (board card ONEPCT-CIWAIT-MIGRATION-RED-HIDES-
    PENDING-20261123). The file is read from the default branch, never the PR head, so a pull
    request cannot declare its own red check.

    The file is JSON: {"founder_steps": [{"workflow": "...", "check": "...", "marker": "...", "why": "..."}]}.
    `marker` is the exact title of the annotation the check writes ONLY when it is red for the
    designed reason (RestoreAssist: the migration is not applied). A name proves which check ran,
    never why it failed; the marker is that proof, so a check that broke at checkout, or could not
    reach production, is never excused (founder_check_runs). Each field is matched exactly.
    Only gh's own HTTP 404 (ReadError.status) means no file; any other failed or wrong-shape read
    raises ReadError: an unread declaration is not an empty one. Errors name the field, never
    the response body, which is repository content."""
    call = call or gh
    where = f"{FOUNDER_STEPS_FILE} on {repo}"
    try:
        answer = call(["api", f"repos/{repo}/contents/{FOUNDER_STEPS_FILE}"])
    except ReadError as e:
        if e.status == 404:
            return frozenset()
        raise
    if not isinstance(answer, dict) or answer.get("type") != "file" or answer.get("encoding") != "base64":
        raise ReadError(f"{where} is not a base64 file answer")
    content = answer.get("content")
    if not isinstance(content, str):
        raise ReadError(f"{where} has no content string")
    try:
        # GitHub breaks the base64 with "\n" only; any other whitespace is not its encoding.
        data = strict_json(base64.b64decode(content.replace("\n", ""), validate=True).decode("utf-8"))
    except (ValueError, RecursionError):  # bad base64, UTF-8 or JSON, or nesting too deep to read
        raise ReadError(f"{where} is not valid base64 UTF-8 JSON")
    steps = data.get("founder_steps") if isinstance(data, dict) else None
    if not isinstance(steps, list) or set(data) != {"founder_steps"}:
        raise ReadError(f"{where} must be exactly {{\"founder_steps\": [...]}}")
    declared = set()
    for i, step in enumerate(steps):
        if (not isinstance(step, dict) or not set(step) <= {"workflow", "check", "marker", "why"}
                or not all(isinstance(step.get(k), str) and step[k].strip()
                           for k in ("workflow", "check", "marker"))
                or not isinstance(step.get("why", ""), str)):
            raise ReadError(f"{where} entry {i} needs non-empty string workflow, check and marker "
                            "(and optional why)")
        declared.add((step["workflow"], step["check"], step["marker"]))
    return frozenset(declared)


GITHUB_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def valid_time(value):
    """GitHub's UTC time, YYYY-MM-DDTHH:MM:SSZ in ASCII digits, naming a real calendar moment.
    Only such text sorts in time order, so only it may order two runs."""
    if not isinstance(value, str) or not GITHUB_TIME.fullmatch(value):
        return False
    try:
        datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def same_head(item, sha):
    """An item read for one SHA may not name another. `sha` "head" is a caller with no SHA in hand."""
    return sha == "head" or item.get("head_sha", sha) == sha


def strict_json(text):
    """The one JSON reader for GitHub answers and the founder-step declaration: a repeated key or a
    NaN/Infinity constant has no single meaning, so it raises ValueError instead of being resolved.
    Nesting too deep to parse raises ValueError too, so every reader refuses it the usual way."""
    try:
        return json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_no_constant)
    except RecursionError:
        raise ValueError("JSON nested too deeply to read") from None


def checked_workflow_runs(wf, sha):
    """The one validator for a head's workflow runs, used before any join or supersession. Each must
    be an object with a run id (unique on the head), a check-suite id, a workflow id and GitHub's
    UTC trigger time (YYYY-MM-DDTHH:MM:SSZ, so text order is time order). Anything else is unread
    evidence and raises ReadError: two descriptions of one run, or a time that does not sort, can
    otherwise make a red run look replaced."""
    seen = set()
    for w in wf:
        if (not isinstance(w, dict) or not valid_suite_id(w.get("id")) or w["id"] in seen
                or not valid_suite_id(w.get("check_suite_id")) or not valid_suite_id(w.get("workflow_id"))
                or not valid_time(w.get("created_at")) or not isinstance(w.get("name"), (str, type(None)))
                or not same_head(w, sha)):
            raise ReadError(f"a workflow run on {sha[:8]} lacks a unique run id, suite id, workflow id, "
                            "string name or real UTC trigger time, or names another head")
        seen.add(w["id"])
    return wf


def checked_check_runs(runs, sha):
    """The one validator for a head's check runs, used before any join: each is an object with a
    string name, status and (when finished) conclusion; a check-run id, when given, is a positive
    int that no other run on the page carries; and it names this head. Two descriptions of one
    check run, or a run of another commit, are unread evidence and raise ReadError."""
    seen = set()
    for r in runs:
        rid = r.get("id") if isinstance(r, dict) else None
        if (not isinstance(r, dict) or not isinstance(r.get("name"), str)
                or not isinstance(r.get("status"), str)
                or (r["status"] == "completed" and not isinstance(r.get("conclusion"), str))
                or ("id" in r and (not valid_suite_id(rid) or rid in seen))
                or not same_head(r, sha)):
            raise ReadError(f"a check run on {sha[:8]} lacks a string name, status or conclusion, repeats "
                            "a check-run id, or names another head")
        if "id" in r:
            seen.add(rid)
    return runs


def _unique_keys(pairs):
    """object_pairs_hook: a repeated key has two meanings, so it is refused, never resolved."""
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("repeated key")
    return dict(pairs)


def _no_constant(name):
    """parse_constant: NaN and Infinity are not JSON, so they are refused."""
    raise ValueError(f"not JSON: {name}")


def read_checks(repo, sha, call=None):
    """Read every check run, commit status and workflow run on one exact SHA.

    The one place a head's checks are read (pr_merge_ready and ci_wait both call it).
    `call` runs one `gh` argument list and returns parsed JSON; default `gh`.
    A partial page raises ReadError: an unread check is not a passed check."""
    call = call or gh
    runs = checked_check_runs(
        page(call(["api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100"]), "check_runs", sha), sha)
    status = call(["api", f"repos/{repo}/commits/{sha}/status?per_page=100"])
    statuses = page(status, "statuses", sha)
    if status.get("state") not in ("success", "pending", "failure", "error"):
        raise ReadError(f"combined status on {sha[:8]} has no known state: {json.dumps(status.get('state'))}")
    if status["state"] in ("failure", "error") and not any(s.get("state") in ("failure", "error")
                                                           for s in statuses):
        raise ReadError(f"combined status on {sha[:8]} is {status['state']} but no status failed; not trusted")
    wf = page(call(["api", f"repos/{repo}/actions/runs?head_sha={sha}&per_page=100"]), "workflow_runs", sha)
    checked_workflow_runs(wf, sha)  # it used to fail on a missing key only by a KeyError
    owners = suite_owners(wf)
    for r in runs:
        r["workflow"] = workflow_of(r, owners)
    return runs, statuses, wf


MARKER_PAGES = 10  # at most 1000 annotations are read for one candidate
PIN_READS = 2  # the candidate's workflow file, once on the default branch and once at the head
WORKFLOW_DIR = ".github/workflows/"  # GitHub reads workflows only from this folder itself, no subfolder
BLOB_SHA = re.compile(r"[0-9a-f]{40}")


def founder_candidates(runs, workflow_runs, founder_steps):
    """Return [(run, markers)] for each check run that could be a declared founder step, where
    markers are the titles its declaration accepts. The one owner of eligibility: the marker reader
    reads only these, and founder_check_runs excuses only these. A candidate finished `failure`;
    GitHub Actions made it; its suite joins exactly one workflow run (workflow_of); that workflow's
    name denotes one workflow id on this head; no other check of its name sits in its suite; no
    later green run superseded it; and a step declares its exact (workflow name, check name)."""
    if not founder_steps:
        return []
    owners = suite_owners(workflow_runs)
    named = unique_workflow_names(workflow_runs)
    per_suite = {}
    for r in runs:
        key = ((r.get("check_suite") or {}).get("id"), r.get("name"))
        per_suite[key] = per_suite.get(key, 0) + 1
    out = []
    for r in runs:
        sid = (r.get("check_suite") or {}).get("id")
        if not (r.get("status") == "completed" and r.get("conclusion") == "failure"
                and (r.get("app") or {}).get("slug") == ACTIONS_APP
                and workflow_of(r, owners) is not None
                and owners[sid].get("name") in named
                and per_suite[(sid, r.get("name"))] == 1
                and not superseded(r, runs)):
            continue
        markers = {m for w, c, m in founder_steps if w == owners[sid].get("name") and c == r.get("name")}
        if markers:
            out.append((r, frozenset(markers)))
    return out


def read_founder_markers(repo, runs, workflow_runs, founder_steps, call=None, *, sha):
    """Read each founder candidate's workflow pin, then its annotation titles (founder_candidates;
    nothing else is read). `sha` is the exact head the runs were read for.

    The pin first (RA-9118): on pull_request GitHub runs the HEAD's copy of a workflow file, so a
    pull request could edit the declared workflow to write the marker itself. The candidate's
    workflow file (its workflow run's `path`) is read on the default branch and at the head; only
    the same blob on both sides sets `workflow_pinned`. A different blob, a file missing on either
    side, or a path that is not a file in .github/workflows sets `workflow_changed` (the reason)
    and the annotations are not read: that run's marker proves nothing, so it is a plain failure.

    Then the annotations, read in full, page by page, up to the count GitHub reports for the run
    (output.annotations_count). The titles go on the run as `annotation_titles`. A read that
    fails, or is short, or has no count, id or path to read by, is recorded on the run as
    `marker_unread` (the reason) instead of raised: an unread marker is not an absent one and not
    a present one, but it says nothing about the head's other checks, so a proven failure
    elsewhere still decides the verdict (classify_checks)."""
    call = call or gh
    for r in runs:
        if isinstance(r, dict):
            for key in ("annotation_titles", "marker_unread", "workflow_pinned", "workflow_changed"):
                r.pop(key, None)
    owners = suite_owners(workflow_runs)
    for r, _ in founder_candidates(runs, workflow_runs, founder_steps):
        try:
            changed = workflow_file_change(repo, owners[r["check_suite"]["id"]], sha, call)
            if changed:
                r["workflow_changed"] = changed
                continue
            r["workflow_pinned"] = True
            r["annotation_titles"] = _annotation_titles(repo, r, call)
        except UNREADABLE as e:
            r["marker_unread"] = f"{type(e).__name__}: {e}"
    return runs


def workflow_file_change(repo, workflow_run, sha, call):
    """None when the workflow file this run came from is the same blob on the default branch and
    at `sha`; otherwise the reason it is not (it is then never a founder step). A read that fails
    or answers in the wrong shape raises ReadError: unread is not unchanged."""
    path = workflow_run.get("path")
    if not isinstance(path, str) or not path.strip():  # no location to compare is no reading
        raise ReadError(f"workflow run {workflow_run.get('id')} names no workflow file path")
    if not isinstance(sha, str) or not BLOB_SHA.fullmatch(sha):
        raise ReadError("no exact head SHA to read the workflow file at")
    url = workflow_file_url(path)
    if url is None:
        return f"its workflow {path!r} is not a file in .github/workflows, so it cannot be compared"
    base = _file_blob(repo, path, url, None, call)
    if base is None:
        return f"{path} is not on the default branch"
    head = _file_blob(repo, path, url, sha, call)
    if head is None:
        return f"{path} is not on this head"
    if base != head:
        # The default branch's tip, not the merge base: a head that is only behind a later change
        # to the workflow also differs, and is excused again once it is updated.
        return (f"{path}, the workflow that wrote the marker, differs between this head and the default "
                "branch (the PR edits it, or the head is behind a change to it)")
    return None


def workflow_file_url(path):
    """The contents-API path for a YAML file directly in .github/workflows, its name URL-encoded
    as one segment; None for anything else (a subfolder, a dynamic workflow, `.` or `..`, a
    control character): there is no repository file to compare."""
    name = path[len(WORKFLOW_DIR):] if path.startswith(WORKFLOW_DIR) else ""
    if (not name or "/" in name or "\\" in name or name in (".", "..")
            or not name.endswith((".yml", ".yaml")) or any(ord(c) < 32 or ord(c) == 127 for c in name)):
        return None
    return WORKFLOW_DIR + urllib.parse.quote(name, safe="")


def _file_blob(repo, path, url, ref, call):
    """The blob SHA of one file (`url`, its encoded contents-API path), on the default branch
    (ref None) or at `ref`; None when GitHub answers 404. Errors name the path, never the
    answer, which is repository content."""
    where = f"{path!r} on {repo} at {ref or 'the default branch'}"
    try:
        answer = call(["api", f"repos/{repo}/contents/{url}" + (f"?ref={ref}" if ref else "")])
    except ReadError as e:
        if e.status == 404:
            return None
        raise
    if (not isinstance(answer, dict) or answer.get("type") != "file"
            or not isinstance(answer.get("sha"), str) or not BLOB_SHA.fullmatch(answer["sha"])):
        raise ReadError(f"{where} is not a file answer with a blob SHA")
    return answer["sha"]


def _annotation_titles(repo, r, call):
    count = (r.get("output") or {}).get("annotations_count")
    if not valid_suite_id(r.get("id")) or not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise ReadError(f"check {r.get('name')!r} has no check-run id or annotation count to read its marker")
    titles, n = [], 1
    while len(titles) < count:
        if n > MARKER_PAGES:
            raise ReadError(f"check {r['name']!r} has over {MARKER_PAGES * 100} annotations; not all were read")
        got = call(["api", f"repos/{repo}/check-runs/{r['id']}/annotations?per_page=100&page={n}"])
        if (not isinstance(got, list) or not got
                or not all(isinstance(a, dict) and isinstance(a.get("title", None), (str, type(None)))
                           for a in got)):
            raise ReadError(f"annotations of check {r['name']!r} are not a full list of notes")
        titles += [a.get("title") or "" for a in got]  # GitHub's title is nullable: no title is no marker
        n += 1
    if len(titles) != count:
        raise ReadError(f"check {r['name']!r}: {len(titles)} annotations read, GitHub reports {count}")
    return frozenset(titles)


def page(answer, key, sha):
    """The one strict reader for a GitHub list page. Green needs positive evidence, so an answer that is
    not exactly {total_count: int, <key>: list} with the count matching the list raises ReadError: a
    missing key is never an empty list, and a partial page is never the whole set."""
    if not isinstance(answer, dict) or not isinstance(answer.get(key), list) or "total_count" not in answer:
        raise ReadError(f"{key} answer for {sha[:8]} is not the expected shape: {json.dumps(answer)[:200]}")
    if answer["total_count"] != len(answer[key]):
        raise ReadError(f"{key} on {sha[:8]}: total_count {answer['total_count']} but {len(answer[key])} read; "
                        "not all were read")
    return answer[key]


def superseded(r, runs):
    """A finished non-green Actions check run is superseded when the same check name from the same
    workflow has a later-TRIGGERED run on this head that finished green (a label-gated workflow
    re-run by the `labeled` event). Trigger time, not completion time: a rerun of the old run keeps
    its original payload and trigger. Runs without a known workflow are never superseded."""
    w = r.get("workflow")
    if not w:
        return False
    return any(o is not r and o.get("workflow") and o["name"] == r["name"]
               and o["workflow"]["id"] == w["id"] and o["workflow"]["created_at"] > w["created_at"]
               and o["status"] == "completed" and o["conclusion"] in GREEN
               for o in runs)


def replacement_unfinished(conclusion, workflow_id, created_at, workflow_runs):
    """A CANCELLED run (or a job of one) whose workflow has a later-created run on this head that has
    not finished: GitHub stopped it for that newer run, so the answer is not known yet (UNI-3856).

    The one owner of that question (classify_checks and ci_wait.required_gaps both call it). It only
    turns "failed" into "pending", never into green, and only until the newer run finishes; then the
    ordinary rule decides. Any other conclusion is a real result and is never deferred. A missing or
    malformed id or time, or an equal time, proves no replacement."""
    return (conclusion == "cancelled" and valid_suite_id(workflow_id) and valid_time(created_at)
            and any(o.get("workflow_id") == workflow_id and o.get("status") != "completed"
                    and valid_time(o.get("created_at")) and o["created_at"] > created_at
                    for o in workflow_runs))


def job_replacement_unfinished(r, workflow_runs):
    """replacement_unfinished for a check run, through its one known workflow (workflow_of)."""
    w = r.get("workflow") or {}
    return replacement_unfinished(r.get("conclusion"), w.get("id"), w.get("created_at"), workflow_runs)


def never_started_cause(run, sha, get):
    """Why GitHub never started the job behind a failed Actions check run (UNI-3706): "billing",
    "unknown", or None when it did start the job.

    The one owner of that question (ci_wait, this script and pr_release_gate's pre-PR check all ask
    it). `get` reads one path below repos/<repository>/; a check run's id is its job's id. A job that
    never started has a `steps` list and a `runner_name`, both empty. An answer without them, or about
    another job or commit, raises ReadError: an unread job is never called "not started". Its notes
    are read only for the cause, so a failed read of them leaves the cause unknown."""
    job = get(f"actions/jobs/{run['id']}")
    if (not isinstance(job, dict) or job.get("id", run["id"]) != run["id"] or not same_head(job, sha)
            or not isinstance(job.get("steps"), list) or "runner_name" not in job
            or not isinstance(job["runner_name"], (str, type(None)))):
        raise ReadError(f"the answer for job {run['id']} does not say whether it started")
    if job["steps"] or job["runner_name"]:
        return None
    try:
        notes = get(f"check-runs/{run['id']}/annotations?per_page=100")
        return "billing" if any(n["message"].startswith(BILLING_TEXT) for n in notes) else "unknown"
    except UNREADABLE:
        return "unknown"


def never_started_candidates(runs):
    """The finished red Actions check runs that no later green run replaced: the jobs worth asking about."""
    return [r for r in runs if r.get("status") == "completed" and r.get("conclusion") not in GREEN
            and (r.get("app") or {}).get("slug") == ACTIONS_APP and valid_suite_id(r.get("id"))
            and not superseded(r, runs)]


def never_started_causes(runs, sha, get):
    """{check run id: its never_started_cause, or the error that stopped the read}, for the first
    NEVER_STARTED_JOBS candidates. The one place that limit is applied, for every reader."""
    causes = {}
    for r in never_started_candidates(runs)[:NEVER_STARTED_JOBS]:
        try:
            causes[r["id"]] = never_started_cause(r, sha, get)
        except UNREADABLE as e:
            causes[r["id"]] = e
    return causes


def never_started_report(runs, sha, get):
    """Return (first line or None, notes) for a head already judged red. It names the cause and never
    changes the verdict. The first line is there when GitHub refused at least one job for billing."""
    found, causes = never_started_candidates(runs), never_started_causes(runs, sha, get)
    billing, notes = 0, []
    for r in found:
        cause = causes.get(r["id"])
        if isinstance(cause, Exception):
            notes.append(f"could not read whether GitHub started {r['name']}: {cause}")
        elif cause == "billing":
            billing += 1
            notes.append(f"GitHub never started this job (account billing): {r['name']}")
        elif cause:
            notes.append(f"GitHub never started this job (no runner, 0 steps; cause not stated): {r['name']}")
    if len(found) > len(causes):
        notes.append(f"{len(found) - len(causes)} more red job(s) were not looked at for this")
    first = (f"JOB NOT STARTED: ACCOUNT BILLING (GitHub refused to start {billing} job(s); nothing was tested "
             f"in them; re-running will not help; founder action, see {BILLING_CARD})") if billing else None
    return first, notes


def has_non_green_ignored_check(runs):
    """Whether an ignored app's unfinished or non-green check explains UNSTABLE."""
    return any((r.get("app") or {}).get("slug") in IGNORED_CHECK_APPS
               and (r.get("status") != "completed" or r.get("conclusion") not in GREEN)
               for r in runs)


def check_blockers(runs, statuses, workflow_runs):
    """Return (hard, pending) for a head's check runs, commit statuses and workflow runs.

    The one rule for which check counts as green (pr_merge_ready and ci_wait both call it).
    A workflow run that finished non-green blocks even when every check run under it is green:
    a workflow that fails at startup leaves no failed check run behind. It is superseded only
    by a later-triggered run of the same workflow on this head that finished green. A cancelled run is
    pending, not failed, while such a later run is still unfinished (replacement_unfinished)."""
    hard, pending, _, _ = classify_checks(runs, statuses, workflow_runs)
    return hard, pending


def valid_suite_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def suite_owners(workflow_runs):
    """Map a check-suite id to the ONE workflow run that carries it. An id that is missing or
    malformed, or that more than one workflow run carries (another workflow, or another run of the
    same one), maps to nothing: there is no owner to choose, so an unclear join excuses nothing."""
    seen = {}
    for w in workflow_runs:
        sid = w.get("check_suite_id") if isinstance(w, dict) else None
        if valid_suite_id(sid):
            seen.setdefault(sid, []).append(w)
    return {sid: ws[0] for sid, ws in seen.items() if len(ws) == 1}


def workflow_of(run, owners):
    """The one owner of the check-run -> workflow join (read_checks, pr_release_gate's supersession
    filter and the founder rule all use it). A run joins only through a valid check-suite id that
    exactly one workflow run carries (suite_owners), and only when that run names its workflow id
    and trigger time. Anything else is None: no workflow is known, so the run is never superseded
    and never excused."""
    sid = (run.get("check_suite") or {}).get("id")
    w = owners.get(sid) if valid_suite_id(sid) else None
    if not w or not valid_suite_id(w.get("workflow_id")) or not valid_time(w.get("created_at")):
        return None
    return {"id": w["workflow_id"], "created_at": w["created_at"]}


def unique_workflow_names(workflow_runs):
    """Workflow names that denote exactly one workflow id on this head. Two workflow files may
    share a display name; then the name says nothing about which one ran, so it excuses nothing."""
    ids = {}
    for w in workflow_runs:
        if isinstance(w, dict) and isinstance(w.get("name"), str):
            ids.setdefault(w["name"], set()).add(w.get("workflow_id"))
    return {name for name, found in ids.items() if len(found) == 1}


def founder_check_runs(runs, workflow_runs, founder_steps):
    """Return the check runs that are an ACTIVE declared founder step: finished red as designed.

    The one owner of which red is excused (classify_checks and ci_wait.judge both call it). Every
    one of these must hold, or the red is an ordinary failure:
      - it finished `failure` (cancelled, timed out or action_required is not the designed red);
      - GitHub Actions made it, and its suite joins exactly one workflow run (workflow_of);
      - that workflow's name denotes one workflow id on this head, and no other check of the
        same name sits in the same suite (a name must point at one job);
      - a step declares that exact (workflow name, check name), and the run carries that step's
        marker among its annotation titles (read_founder_markers). The name says which check
        ran; only the marker says it is red for the designed reason;
      - its workflow file is the same blob on the default branch and at the head
        (`workflow_pinned`, read_founder_markers): a head that edits the workflow could write
        the marker itself (RA-9118);
      - no later green run superseded it.
    A run with no titles attached (never read) carries no marker, so it is never excused.
    Eligibility is founder_candidates, the one owner; this adds only the marker."""
    return [r for r, markers in founder_candidates(runs, workflow_runs, founder_steps)
            if r.get("workflow_pinned") is True and markers & (r.get("annotation_titles") or frozenset())]


def classify_checks(runs, statuses, workflow_runs, founder_steps=frozenset()):
    """Return (hard, pending, founder, unread): check_blockers' rule, with declared founder steps named apart.

    unread holds the reds that could be a founder step but whose marker could not be read
    (read_founder_markers set `marker_unread`), and their workflow run when nothing else in it
    failed. They are neither a proven failure nor an excused one: callers keep them blocking and
    report them as unknown, while a proven failure in `hard` still decides on its own.

    founder holds the non-green items that are a declared founder step (founder_check_runs): such a
    check run, and its workflow run when that run finished `failure` and every non-green check run
    in its suite is a founder step. A workflow run with no failed check run under it
    (startup_failure) stays hard: nothing declared explains it. Running checks stay pending. A
    founder item is never green; callers keep it blocking and only stop treating it as a failure
    that ends the wait. With no declaration this is check_blockers exactly."""
    hard, pending, founder, unread = [], [], [], []
    designed = founder_check_runs(runs, workflow_runs, frozenset(founder_steps))
    designed_ids = {id(r) for r in designed}
    unread_ids = {id(r) for r, _ in founder_candidates(runs, workflow_runs, frozenset(founder_steps))
                  if r.get("marker_unread") and id(r) not in designed_ids}

    owners = suite_owners(workflow_runs)

    def founder_suite(w):
        """"founder" when every non-green check in this workflow run's suite is an excused founder
        step, "unread" when each is excused or has an unread marker (at least one unread), else None."""
        sid = w.get("check_suite_id")
        if w.get("conclusion") != "failure" or owners.get(sid) is not w:
            return None
        mine = [r for r in runs if (r.get("check_suite") or {}).get("id") == sid
                and r.get("status") == "completed" and r.get("conclusion") not in GREEN]
        if not mine:
            return None
        if all(id(r) in designed_ids for r in mine):
            return "founder"
        if all(id(r) in designed_ids or id(r) in unread_ids for r in mine):
            return "unread"
        return None

    for w in workflow_runs:
        name = w.get("name") or f"workflow {w.get('workflow_id')}"
        if w.get("status") != "completed":
            pending.append(f"workflow run {w.get('status')}: {name}")
        elif replacement_unfinished(w.get("conclusion"), w.get("workflow_id"), w.get("created_at"), workflow_runs):
            pending.append(f"workflow run cancelled, newer run unfinished: {name}")
        elif w.get("conclusion") not in GREEN and not any(
                o is not w and o.get("workflow_id") == w.get("workflow_id")
                and o.get("created_at", "") > w.get("created_at", "")
                and o.get("status") == "completed" and o.get("conclusion") in GREEN
                for o in workflow_runs):
            kind = founder_suite(w)
            if kind == "founder":
                founder.append(f"workflow run {w.get('conclusion')}: {name} (suite {w.get('check_suite_id')})")
            elif kind == "unread":
                unread.append(f"workflow run {w.get('conclusion')}: {name} (suite {w.get('check_suite_id')}; "
                              "founder-step marker unread)")
            else:
                hard.append(f"workflow run {w.get('conclusion')}: {name}")
    for r in runs:
        if (r.get("app") or {}).get("slug") in IGNORED_CHECK_APPS:
            continue
        if r["status"] != "completed":
            pending.append(f"check running: {r['name']}")
        elif job_replacement_unfinished(r, workflow_runs):
            pending.append(f"check cancelled, newer workflow run unfinished: {r['name']}")
        elif r["conclusion"] not in GREEN and not superseded(r, runs):
            if id(r) in designed_ids:
                founder.append(f"check {r['conclusion']}: {r['name']} (suite {r['check_suite']['id']})")
            elif id(r) in unread_ids:
                unread.append(f"check {r['conclusion']}: {r['name']} (suite {r['check_suite']['id']}; "
                              f"founder-step marker unread: {r['marker_unread']})")
            elif r.get("workflow_changed"):
                hard.append(f"check {r['conclusion']}: {r['name']} (not excused: {r['workflow_changed']})")
            else:
                hard.append(f"check {r['conclusion']}: {r['name']}")
    for s in statuses:
        if s["context"] in IGNORED_STATUSES:
            continue
        if s["state"] == "pending":
            pending.append(f"status pending: {s['context']}")
        elif s["state"] != "success":
            hard.append(f"status {s['state']}: {s['context']}")
    return hard, pending, founder, unread


def codex_blockers(p, statuses):
    """Judge the exact-head receipt with the publisher's shared registry-derived shape.

    Legacy function name retained for existing clients. Only the latest status counts;
    exact publisher, success state and full description remain mandatory. evaluate()
    also requires the listed and combined reads to agree before readiness is possible.
    """
    hard, pending = [], []
    sha = p["headRefOid"][:8]
    receipts = p["receiptStatuses"]
    if not receipts:
        pending.append(f"no independent release receipt on head {sha} yet "
                       f"(`pr_release_gate.py publish` writes the {RECEIPT_CONTEXT} status)")
        return hard, pending
    latest = receipts[0]
    state = latest.get("state")
    if state == "pending":
        pending.append(f"release receipt on head {sha} is pending")
        return hard, pending
    if state != "success":
        hard.append(f"release receipt on head {sha} is {state or 'in no known state'}")
        return hard, pending
    desc = str(latest.get("description") or "")
    creator = latest.get("creator") or {}
    if creator.get("id") != p["publisherId"]:
        hard.append(f"release receipt on head {sha} was not created by the gate publisher "
                    f"(created by {creator.get('login') or 'unknown'})")
    if not RECEIPT_DESCRIPTION.fullmatch(desc):
        hard.append(f"release receipt on head {sha} is not a registered subscription review PASS: {desc or 'no description'}")
    return hard, pending


def evaluate(p, runs, statuses, want_head=None, *, workflow_runs):
    """Return (hard, pending): two lists of blocker strings. READY when both are empty.
    workflow_runs has no default: a caller that forgets it would skip the failed-workflow rule."""
    hard, pending = [], []
    sha = p["headRefOid"]
    if p["state"] != "OPEN":
        hard.append(f"PR state is {p['state']}")
    if p["isDraft"]:
        hard.append(DRAFT)
    if want_head and sha != want_head:
        hard.append(f"head is {sha[:8]}, expected {want_head[:8]}")
    # The receipt is read twice from GitHub, at two moments: the status list (with creators,
    # judged by codex_blockers) and the combined status. Any disagreement between the two, in
    # either direction, means the receipt changed between the reads: pending, read again. Only
    # two reads that agree are judged (Codex reviews of 47820c31 and 975364f3, kind K2).
    in_combined = [(s.get("state"), s.get("description")) for s in statuses if s["context"] == RECEIPT_CONTEXT]
    in_list = [(r.get("state"), r.get("description")) for r in p["receiptStatuses"][:1]]
    if in_combined != in_list:
        pending.append(f"release receipt on head {sha[:8]} changed between reads "
                       f"(status list {in_list or 'none'}, combined {in_combined or 'none'}); reading again")
    others = [s for s in statuses if s["context"] != RECEIPT_CONTEXT]
    check_hard, check_pending, founder, unread = classify_checks(runs, others, workflow_runs,
                                                                 p.get("founderSteps") or frozenset())
    hard += check_hard
    pending += check_pending
    # An unread founder-step marker is not known red or excused: pending, so it is read again.
    pending += [f"unknown: {u}" for u in unread]
    # Never ready while a founder step is red; pending, not hard, so a waiter keeps waiting on the rest.
    pending += [FOUNDER_STEP + f for f in founder]
    codex_hard, codex_pending = codex_blockers(p, statuses)
    hard += codex_hard
    pending += codex_pending
    threads = p["reviewThreads"]
    if threads["pageInfo"]["hasNextPage"]:
        hard.append("more than 100 review threads; not all were read")
    for t in threads["nodes"]:
        if not t["isResolved"]:
            c = (t["comments"]["nodes"] or [{}])[0]
            who = (c.get("author") or {}).get("login", "?")
            first = (c.get("body") or "").strip().splitlines()[:3]
            hard.append(f"open thread {t['path']}:{t['line']} by {who}: {' '.join(first)[:160]}")
    ms = p["mergeStateStatus"]
    if ms == "UNKNOWN":
        pending.append("mergeStateStatus UNKNOWN (GitHub still computing)")
    elif ms == "DIRTY" and (founder or unread):
        # A founder step (or an unread marker that may be one) keeps the PR pending, which would
        # otherwise hide that it also conflicts with its base: the conflict is the author's to fix.
        hard.append(f"mergeStateStatus {ms}")
    elif ms != "CLEAN" and not hard and not pending:
        if not (ms == "UNSTABLE" and has_non_green_ignored_check(runs)):
            hard.append(f"mergeStateStatus {ms}")
    return hard, pending


def draft_only(hard, pending, merge_state):
    """True when being a draft is the ONLY thing wrong: evaluate() found nothing else, and the merge
    state (which it does not judge once something blocks) is one a sound draft has. The one owner of
    this rule: verdict() reports it and auto_merge.decide_pr acts on it."""
    return hard == [DRAFT] and not pending and isinstance(merge_state, str) and merge_state in DRAFT_MERGE_STATES


def verdict(repo, pr, want_head=None):
    """Return (state, head, blockers): one read of the rule, as one word, for a caller that
    reports on many PRs. The only place that word is worked out, so no caller keeps its own copy.

      "ready"       evaluate() found nothing wrong: ready for the founder to press Merge.
      "draft_only"  being a draft is the ONLY thing evaluate() found, and the merge state is
                    one a draft with nothing else wrong has. Not ready: no agent marks a PR
                    ready. "Ready for review" is the founder's click, or for a Tier 2 PR the
                    tier2-auto-merge workflow's; then the rule runs again.
      "not_ready"   anything else; blockers says why.
      "unreadable"  GitHub could not be read, or answered in the wrong shape. head is None
                    and blockers holds the one reason. Never ready and never not ready.

    evaluate() does not judge the merge state once something else blocks, so for a draft it
    is judged here: a draft that conflicts with main is not "only a draft"."""
    try:
        p, runs, statuses, workflow_runs = fetch(repo, pr)
        hard, pending = evaluate(p, runs, statuses, want_head, workflow_runs=workflow_runs)
        head, merge_state = p["headRefOid"], p["mergeStateStatus"]
    except UNREADABLE as e:
        return "unreadable", None, [f"{type(e).__name__}: {e}"]
    if not hard and not pending:
        return "ready", head, []
    if draft_only(hard, pending, merge_state):
        return "draft_only", head, [DRAFT]
    if hard == [DRAFT] and not pending:
        return "not_ready", head, [DRAFT, f"mergeStateStatus {merge_state}"]
    return "not_ready", head, hard + pending


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--head")
    ap.add_argument("--wait", type=int, default=0)
    a = ap.parse_args()
    deadline = time.time() + a.wait
    while True:
        try:
            p, runs, statuses, workflow_runs = fetch(a.repo, a.pr)
            hard, pending = evaluate(p, runs, statuses, a.head, workflow_runs=workflow_runs)
        except UNREADABLE as e:  # judging the answer is inside the try: a wrong shape is unreadable
            print(f"PR_MERGE_UNREADABLE {a.repo}#{a.pr}: {type(e).__name__}: {e}")
            return 2
        # Only founder steps left: CI has nothing more to say, so waiting longer cannot change the answer.
        if hard or all(b.startswith(FOUNDER_STEP) for b in pending) or time.time() >= deadline:
            break
        time.sleep(30)
    head = p["headRefOid"][:8]
    if not hard and not pending:
        print(f"PR_MERGE_READY {a.repo}#{a.pr} head={head} checks={len(runs)} statuses={len(statuses)} "
              f"review=codex threads_open=0 mergeState={p['mergeStateStatus']}")
        return 0
    first, notes = never_started_report(runs if hard else [], p["headRefOid"],
                                        lambda path: gh(["api", f"repos/{a.repo}/{path}"]))
    if first:
        print(first)  # before anything else: nothing below it was tested by GitHub
    print(f"PR_MERGE_NOT_READY {a.repo}#{a.pr} head={head} mergeState={p['mergeStateStatus']}")
    for b in hard + pending + notes:
        print(f"  - {b}")
    return EXIT_BILLING if first else 1


if __name__ == "__main__":
    sys.exit(main())
