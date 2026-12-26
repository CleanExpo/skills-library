#!/usr/bin/env python3
"""Walk every open PR in a repo, do the safe mechanical steps, and say what each one needs.

WHY (founder, 05/10/2026): "Where are there all these 11 PRs stalled ... Go through them
all and fucking fix them", then "nothing but absolute bullshit ... build the build/test
harness to fix these issues". Eleven Unite-Group PRs sat BLOCKED because every step after
the code was done by hand in a chat: noticing main had gone red, asking Dependabot to
rebase, attesting a receipt that already existed. This does those steps with no model in
the loop, so a PR only waits on the parts that genuinely need judgement (a review) or the
founder (a merge).

It never merges, pushes, edits code or reads a secret. Its only writes are:
  * a `@dependabot rebase` comment, once per head, on a Dependabot PR that is red while
    `main` is green and the PR is behind `main`;
  * `pr_release_gate.py attest` for a PR whose exact head has a verified receipt in a
    local worktree and whose GitHub checks are otherwise all green;
  * for any green PR with no receipt, bot_receipt.py runs the full gate (independent review,
    issue, publish): the narrow lane for a pin-only Dependabot bump, the general lane for
    everything else (UNI-3874). Before UNI-3575 this was a report line only, and 16 green
    PRs sat stranded for days; after it, a board card nobody picked up (Unite-Group #1487,
    15 hours, 11/12/2026). bot_receipt raises a card only when a person is truly needed
    (a reviewer FAIL, a Codex-built PR, a repeated machine fault). Cards the shepherd
    raised before UNI-3874 are still closed when the receipt appears or the PR closes.
  * for a PR that is waiting on Phill's click, one board card addressed to him with the PR
    link (MAC-MERGE-READY-<REPO>-<N>), raised once per head and closed when the PR merges,
    closes, or stops being ready (UNI-3620). Before this nothing told him a PR was ready.
Pass --dry-run to do none of them.

"Ready" is never worked out here. Every open PR is put to pr_merge_ready.verdict, the one
owner of the merge rule, and the report and the card repeat its answer. On 28/11/2026 this
script's own copy of the rule (receipt present and its check summary green) called a draft
with four open review threads "MERGE-READY" while the rule said NOT_READY. The check triage
below only chooses the next mechanical step for a PR the rule does not call ready.

Usage: pr_shepherd.py --repo CleanExpo/Unite-Group --local /Users/phillmcgurk/Unite-Group [--dry-run]
Exit 0 when it could read GitHub; 2 when it could not: the first read failed (a failed read
is never an empty list), or the merge rule could not be read for a PR (that PR is reported
UNKNOWN, never ready, and nothing is done for it; the other PRs are still handled), or
GitHub could not say how far behind main a red PR is (its line says UNKNOWN, never "0 behind",
and no rebase is asked for it this run). One failed read for one PR never ends the report.
"""
from __future__ import annotations  # pr_shepherd_all.sh may run /usr/bin/python3, 3.9 on the MacBook

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import board_outbox  # noqa: E402
import bot_receipt  # noqa: E402
import pr_merge_ready  # noqa: E402
import state_write  # noqa: E402

GATE = Path(__file__).resolve().with_name("pr_release_gate.py")  # same copy as this file (UNI-3944)
# board_outbox owns where the shepherd state lives (HOME, as pr_shepherd_all.sh uses).
# Path.home() ignores HOME on Windows, so a test that moved HOME still wrote here into
# the real profile, and state from one test leaked into the next.
STATE = board_outbox.state_dir()
RECEIPT = "nexus/release-receipt"
OK = {"SUCCESS", "NEUTRAL", "SKIPPED"}


def run(cmd, cwd=None, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)


def behind_main(repo, head, main_sha):
    """How many commits main has that this head lacks, or None when GitHub could not say.
    None is never read as 0: a failed read must not look like an up-to-date branch."""
    try:
        return int(gh_json("api", f"repos/{repo}/compare/{head}...{main_sha}", "--jq", "{n:.ahead_by}")["n"])
    except (RuntimeError, ValueError, KeyError, TypeError):
        return None


def gh_json(*args):
    r = run(["gh", *args])
    if r.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout or "null")


def pr_gone(repo, number):
    """True when GitHub says this PR is merged or closed, False when it is still open, None when
    GitHub could not be read. A PR missing from the open list is not evidence on its own: that
    list is capped, so a card is closed only on the PR's own state."""
    try:
        state = gh_json("pr", "view", str(number), "-R", repo, "--json", "state")["state"]
    except (RuntimeError, KeyError, TypeError):
        return None
    return {"MERGED": True, "CLOSED": True, "OPEN": False}.get(state)


def checks(rollup):
    """name -> state for every check except the receipt status itself."""
    out = {}
    for c in rollup or []:
        name = c.get("name") or c.get("context")
        if name == RECEIPT:
            continue
        out[name] = c.get("conclusion") or c.get("state") or c.get("status") or "UNKNOWN"
    return out


def last_check_start(rollup) -> float | None:
    """Epoch seconds of the latest check GitHub started on this head, receipt excluded, or None.

    The latest, not the earliest: a re-run or a push counts as the builder still at work."""
    from datetime import datetime
    times = []
    for c in rollup or []:
        if (c.get("name") or c.get("context")) == RECEIPT or not c.get("startedAt"):
            continue
        try:
            times.append(datetime.fromisoformat(str(c["startedAt"]).replace("Z", "+00:00")).timestamp())
        except ValueError:
            continue
    return max(times) if times else None


def worktree_with_receipt(local, head):
    """A worktree of `local` checked out at `head` that holds a receipt file, else None."""
    r = run(["git", "-C", local, "worktree", "list", "--porcelain"])
    path = None
    for line in r.stdout.splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line.startswith("HEAD ") and line[5:] == head and path:
            rp = run(["git", "-C", path, "rev-parse", "--git-path", "pr-release-gate.json"]).stdout.strip()
            rp = Path(rp) if Path(rp).is_absolute() else Path(path) / rp
            if rp.is_file():
                return path
    return None


def receipt_card(repo, number, status, note):
    """(held, message): held only when the board or the durable outbox has the card."""
    return board_outbox.send_ok({"id": f"MAC-RECEIPT-{repo.split('/')[-1].upper()}-{number}",
                              "title": f"{repo} #{number}: green PR has no release receipt",
                              "status": status, "note": note, "result": note})


def merge_card(repo, number, head, kind, status, note=None):
    """(held, message) for the one card that tells Phill a PR is waiting on his click.

    `kind` is the word pr_merge_ready.verdict gave ("ready" or "draft_only"); nothing here
    decides readiness. The id is per PR, so a new head, or a draft he has marked ready,
    updates the same card instead of adding one. needs_phill puts it under "Needs Phill" on
    the Mini's morning page."""
    url = f"https://github.com/{repo}/pull/{number}"
    if kind == "ready":
        title = f"Phill: {repo} #{number} is ready for you to merge"
        todo = (f"{url} has passed everything the merge rule asks for on commit {head[:12]}: GitHub checks "
                "green, Codex review receipt present, no open review comments, no conflict with main. "
                "Your step: open the link and press Merge.")
    else:
        title = f"Phill: {repo} #{number} is a draft that has passed everything else"
        todo = (f"{url} is still marked as a draft. On commit {head[:12]} everything else the merge rule asks "
                "for has passed: GitHub checks green, Codex review receipt present, no open review comments. "
                'Your step: open the link and press "Ready for review", then press Merge when GitHub shows '
                "the green Merge button. If the button is not green, leave it: the shepherd checks again "
                "within 30 minutes and this card will say when it is ready.")
    note = todo if status == "todo" else note
    return board_outbox.send_ok({"id": f"MAC-MERGE-READY-{repo.split('/')[-1].upper()}-{number}",
                                 "title": title, "status": status, "note": note, "result": note,
                                 "needs_phill": status == "todo", "url": url})


def sync_merge_card(repo, number, head, state, why, cards, save, dry_run):
    """Raise, keep or close this PR's merge card to match the rule's verdict; returns what was done.

    `cards` maps PR number -> {"head", "kind"} for each card raised and not yet closed. An
    entry changes only once the card is held (on the board or in the durable outbox) and is
    saved at once, so a run that dies later does not raise the same card again and a card
    that was not held is sent again next run. "unreadable" changes nothing: not knowing is
    neither a reason to tell Phill to merge nor a reason to withdraw the card."""
    key = str(number)
    have = cards.get(key)
    if state == "unreadable":
        return ""
    if state in ("ready", "draft_only"):
        want = {"head": head, "kind": state}
        if have == want:
            return "merge card already raised for this head"
        if dry_run:
            return "(dry-run) would raise a merge card for Phill"
        held, action = merge_card(repo, number, head, state, "todo")
        if held:
            cards[key] = want
            save()
        return action
    if not have:
        return ""
    if dry_run:
        return "(dry-run) would close the merge card"
    held, action = merge_card(repo, number, have["head"], have["kind"], "done",
                              f"No longer waiting on Phill. On commit {head[:12]} the merge rule says: "
                              + "; ".join(why)[:400])
    if held:
        cards.pop(key)
        save()
    return action


def run_lanes(jobs):
    """Run bot_receipt.attempt for each (row, merge_action, kwargs) job, at most
    bot_receipt.lane_limit() at a time, and yield (row, merge_action, result, why) in row order.
    attempt never raises by contract; a thread that does anyway is reported as a failed lane,
    never as a pass, and the other lanes still finish."""
    if not jobs:
        return []
    out = []
    with ThreadPoolExecutor(max_workers=min(len(jobs), bot_receipt.lane_limit())) as pool:
        futures = [(i, m, pool.submit(lambda kw=kw: bot_receipt.attempt(
            kw.pop("repo"), kw.pop("local"), kw.pop("number"), kw.pop("head"), kw.pop("branch"),
            kw.pop("title"), **kw))) for i, m, kw in jobs]
        for i, m, f in futures:
            try:
                result, why = f.result()
            except Exception as exc:  # noqa: BLE001  a crash is a fault to report, never a verdict
                result, why = "failed", f"{type(exc).__name__}: {exc}"[:240]
            out.append((i, m, result, why))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--local", required=True, help="local clone whose worktrees hold receipts")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    STATE.mkdir(parents=True, exist_ok=True)
    asked_file = STATE / f"{a.repo.replace('/', '__')}-rebase-asked.json"
    asked = json.loads(asked_file.read_text(encoding="utf-8")) if asked_file.is_file() else {}
    cards_file = STATE / f"{a.repo.replace('/', '__')}-receipt-cards.json"
    carded = json.loads(cards_file.read_text(encoding="utf-8")) if cards_file.is_file() else {}
    merge_file = STATE / f"{a.repo.replace('/', '__')}-merge-cards.json"
    merge_cards = json.loads(merge_file.read_text(encoding="utf-8")) if merge_file.is_file() else {}

    def save_merge_cards():
        state_write.write_atomic(merge_file, json.dumps(merge_cards, indent=1).encode())

    try:
        main_sha = gh_json("api", f"repos/{a.repo}/commits/main", "--jq", "{sha:.sha}")["sha"]
        runs = gh_json("api", f"repos/{a.repo}/commits/{main_sha}/check-runs?per_page=100",
                       "--jq", "[.check_runs[]|{name,conclusion,status}]")
        prs = gh_json("pr", "list", "-R", a.repo, "--state", "open", "--limit", "100", "--json",
                      "number,title,author,headRefName,headRefOid,isDraft,statusCheckRollup")
    except RuntimeError as exc:
        print(f"SHEPHERD_READ_FAILED {exc}")
        return 2
    main_red = sorted(r["name"] for r in runs
                      if r["status"] == "completed" and (r["conclusion"] or "").upper() not in {"SUCCESS", "NEUTRAL", "SKIPPED"})
    main_pending = [r["name"] for r in runs if r["status"] != "completed"]
    print(f"main {main_sha[:8]}: " + (f"RED on {main_red}" if main_red else
          "pending" if main_pending else "green"))

    rows, unreadable, lane_jobs = [], [], []
    for p in sorted(prs, key=lambda p: p["number"]):
        n, head = p["number"], p["headRefOid"]
        state, _, why = pr_merge_ready.verdict(a.repo, n, head)
        if state == "unreadable":  # GitHub drops the odd call: read once more before saying unknown
            state, _, why = pr_merge_ready.verdict(a.repo, n, head)
        merge_action = sync_merge_card(a.repo, n, head, state, why, merge_cards, save_merge_cards, a.dry_run)
        if state == "unreadable":
            unreadable.append(n)
            rows.append((n, head[:8], p["title"][:60], "UNKNOWN: the merge rule could not read GitHub for this PR "
                         f"({why[0][:200]}); nothing was done for it this run", ""))
            continue
        st = checks(p["statusCheckRollup"])
        has_receipt = any((c.get("context") == RECEIPT and (c.get("state") or "").upper() == "SUCCESS")
                          for c in p["statusCheckRollup"] or [])
        red = sorted(k for k, v in st.items() if v.upper() in {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"})
        pending = sorted(k for k, v in st.items() if v.upper() not in OK and k not in red)
        bot = p["author"]["login"] in ("app/dependabot", "dependabot[bot]", "dependabot")
        # Only a red PR's line depends on it, so only a red PR pays for the read or can lose it.
        behind = behind_main(a.repo, head, main_sha) if red and state not in ("ready", "draft_only") else 0
        if behind is None:
            unreadable.append(n)
        action = ""
        if has_receipt and str(n) in carded and not a.dry_run:
            held, action = receipt_card(a.repo, n, "done", f"Receipt present on head {head[:12]}.")
            if held:
                carded.pop(str(n))
        if state == "ready":
            need = "READY FOR PHILL'S MERGE (the pr_merge_ready rule passed on this head)"
        elif state == "draft_only":
            need = 'DRAFT, everything else passed: Phill presses "Ready for review", then Merge'
        elif pending:
            need = f"WAITING on GitHub checks: {pending}"
        elif not st:
            # An empty check list is unknown, not green: never start the review lane on it
            # (sweep of bc15c607).
            need = "no GitHub check has run on this head: nothing to call green"
        elif red and bot and behind and not main_red:
            need = f"red on {red}, {behind} behind a green main: Dependabot rebase"
            if asked.get(str(n)) != head:
                if not a.dry_run:
                    r = run(["gh", "pr", "comment", str(n), "-R", a.repo, "--body", "@dependabot rebase"])
                    if r.returncode == 0:
                        asked[str(n)] = head
                        action = "asked Dependabot to rebase"
                    else:
                        action = f"rebase comment FAILED: {r.stderr.strip()[:160]}"
                else:
                    action = "(dry-run) would ask Dependabot to rebase"
            else:
                action = "rebase already asked for this head"
        elif red:
            need = f"RED on {red}" + (" (UNKNOWN how far behind main: GitHub could not be read)" if behind is None
                                      else f" ({behind} behind main)" if behind else "") + ": needs a fix"
        elif has_receipt:
            need = "NOT READY for merge: " + "; ".join(why)[:400]
        else:
            wt = worktree_with_receipt(a.local, head)
            if wt:
                need = "receipt exists locally: attest"
                if not a.dry_run:
                    env = {k: v for k, v in os.environ.items() if k != "GIT_ASKPASS"}
                    r = run([sys.executable, str(GATE), "attest", "--repo-path", wt], env=env)
                    last = (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
                    action = f"attest exit {r.returncode}: {last[0][:200]}"
                else:
                    action = f"(dry-run) would attest from {wt}"
            else:
                # Nobody else runs the gate for a PR whose builder stopped early. A report line
                # left #1361 waiting six hours (04/11/2026); a board card nobody picked up left
                # #1487 waiting fifteen (11/12/2026, UNI-3874). bot_receipt runs the review:
                # the narrow lane for a pin-only Dependabot bump, the general lane otherwise.
                # It raises its own card only when a person is genuinely needed.
                # Started below, side by side, up to bot_receipt.lane_limit() at once (receipt speed thread, 19/12/2026):
                # one PR's hours-long review no longer holds every other green PR behind it.
                lane_jobs.append((len(rows), merge_action, dict(
                    repo=a.repo, local=a.local, number=n, head=head, branch=p["headRefName"],
                    title=p["title"], dry_run=a.dry_run, lane="bot" if bot else bot_receipt.GENERAL,
                    last_activity=last_check_start(p["statusCheckRollup"]),
                    pr_author=p["author"]["login"])))
                need = "checks green, NO receipt: " + ("bot receipt lane" if bot else "general receipt lane")
                action = "(lane result below)"
        rows.append((n, head[:8], p["title"][:60], need, "; ".join(x for x in (merge_action, action) if x)))

    for i, merge_action, result, why in run_lanes(lane_jobs):
        n, h, t, need, _ = rows[i]
        rows[i] = (n, h, t, need, "; ".join(x for x in (merge_action, f"{result}: {why}") if x))

    open_numbers = {str(p["number"]) for p in prs}
    missing = sorted({k for k in list(merge_cards) + list(carded) if k not in open_numbers}, key=int)
    gone = {n: pr_gone(a.repo, int(n)) for n in missing}
    for n in missing:
        if gone[n] is not True:
            unreadable.append(int(n))
            print(f"#{n} has a card and is not in the open-PR list, but GitHub " +
                  ("says it is still open" if gone[n] is False else "could not be read") + ": card kept")
    for n in [k for k in merge_cards if gone.get(k) is True]:
        if not a.dry_run:
            held, _ = merge_card(a.repo, int(n), merge_cards[n]["head"], merge_cards[n]["kind"], "done",
                                 "No longer waiting on Phill: the PR is merged or closed.")
            if held:
                merge_cards.pop(n)
                save_merge_cards()
    for n in [k for k in carded if gone.get(k) is True]:
        if not a.dry_run:
            held, _ = receipt_card(a.repo, int(n), "done", "PR is no longer open.")
            if held:
                carded.pop(n)

    asked_file.write_text(json.dumps(asked, indent=1), encoding="utf-8")
    if not a.dry_run:
        cards_file.write_text(json.dumps(carded, indent=1), encoding="utf-8")
    for n, h, t, need, action in rows:
        print(f"#{n} {h} {t}\n    -> {need}" + (f"\n    done: {action}" if action else ""))
    if unreadable:
        print(f"SHEPHERD_READ_FAILED GitHub could not be read for PR(s) {unreadable}: "
              "reported UNKNOWN, never ready")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
