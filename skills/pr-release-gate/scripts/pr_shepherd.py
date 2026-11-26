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
  * for a green Dependabot PR with no receipt, bot_receipt.py: the full gate (independent
    review, issue, publish) when the diff is a pin-only bump, else a fleet board card;
  * for any other green PR with no receipt (mesh, CARSI conveyor, a person's branch), one
    owned board card per head, closed when the receipt appears or the PR closes. Before
    UNI-3575 this was a report line only, and 16 green PRs sat stranded for days.
Pass --dry-run to do none of them.

Usage: pr_shepherd.py --repo CleanExpo/Unite-Group --local /Users/phillmcgurk/Unite-Group [--dry-run]
Exit 0 always when it could read GitHub; 2 when it could not (a failed read is never an empty list).
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import board_outbox  # noqa: E402
import bot_receipt  # noqa: E402

GATE = Path.home() / ".claude/skills/pr-release-gate/scripts/pr_release_gate.py"
STATE = Path.home() / ".local/state/pr-shepherd"
RECEIPT = "nexus/release-receipt"
OK = {"SUCCESS", "NEUTRAL", "SKIPPED"}


def run(cmd, cwd=None, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)


def gh_json(*args):
    r = run(["gh", *args])
    if r.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout or "null")


def checks(rollup):
    """name -> state for every check except the receipt status itself."""
    out = {}
    for c in rollup or []:
        name = c.get("name") or c.get("context")
        if name == RECEIPT:
            continue
        out[name] = c.get("conclusion") or c.get("state") or c.get("status") or "UNKNOWN"
    return out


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--local", required=True, help="local clone whose worktrees hold receipts")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    STATE.mkdir(parents=True, exist_ok=True)
    asked_file = STATE / f"{a.repo.replace('/', '__')}-rebase-asked.json"
    asked = json.loads(asked_file.read_text()) if asked_file.is_file() else {}
    cards_file = STATE / f"{a.repo.replace('/', '__')}-receipt-cards.json"
    carded = json.loads(cards_file.read_text()) if cards_file.is_file() else {}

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

    rows = []
    for p in sorted(prs, key=lambda p: p["number"]):
        n, head = p["number"], p["headRefOid"]
        st = checks(p["statusCheckRollup"])
        has_receipt = any((c.get("context") == RECEIPT and (c.get("state") or "").upper() == "SUCCESS")
                          for c in p["statusCheckRollup"] or [])
        red = sorted(k for k, v in st.items() if v.upper() in {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"})
        pending = sorted(k for k, v in st.items() if v.upper() not in OK and k not in red)
        bot = p["author"]["login"] in ("app/dependabot", "dependabot[bot]", "dependabot")
        behind = int(gh_json("api", f"repos/{a.repo}/compare/{head}...{main_sha}", "--jq", "{n:.ahead_by}")["n"])
        action = ""
        if has_receipt and str(n) in carded and not a.dry_run:
            held, action = receipt_card(a.repo, n, "done", f"Receipt present on head {head[:12]}.")
            if held:
                carded.pop(str(n))
        if has_receipt and not red and not pending:
            need = "MERGE-READY: founder merges"
        elif pending:
            need = f"WAITING on GitHub checks: {pending}"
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
            need = f"RED on {red}" + (f" ({behind} behind main)" if behind else "") + ": needs a fix"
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
            elif bot:
                # Dependabot cannot run the gate, and a report line alone left #1361 waiting
                # six hours (04/11/2026). bot_receipt runs it for pin-only bumps and raises a
                # board card for everything else.
                result, why = bot_receipt.attempt(a.repo, a.local, n, head, p["headRefName"],
                                                  p["title"], dry_run=a.dry_run)
                need = "checks green, NO receipt: bot receipt lane"
                action = f"{result}: {why}"
            else:
                need = "checks green, NO receipt: needs independent review + receipt"
                if carded.get(str(n)) == head:
                    action = "card already raised for this head"
                elif not a.dry_run:
                    held, action = receipt_card(a.repo, n, "todo",
                                          f"Head {head[:12]} is green without {RECEIPT}. Owner: the "
                                          f"{a.repo.split('/')[-1]} repo-captain lane runs the release gate on this "
                                          f"exact head (independent review, issue, publish); Tier 1 diffs go to Phill.")
                    if held:
                        carded[str(n)] = head
                else:
                    action = "(dry-run) would raise a receipt card"
        rows.append((n, head[:8], p["title"][:60], need, action))

    open_numbers = {str(p["number"]) for p in prs}
    for n in [k for k in carded if k not in open_numbers]:
        if not a.dry_run:
            held, _ = receipt_card(a.repo, int(n), "done", "PR is no longer open.")
            if held:
                carded.pop(n)

    asked_file.write_text(json.dumps(asked, indent=1))
    if not a.dry_run:
        cards_file.write_text(json.dumps(carded, indent=1))
    for n, h, t, need, action in rows:
        print(f"#{n} {h} {t}\n    -> {need}" + (f"\n    done: {action}" if action else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
