#!/usr/bin/env python3
"""Run the full release gate for a green Dependabot PR that only moves dependency pins.

WHY (founder, 04/11/2026, on Unite-Group #1361 sitting paused for six hours): "Whats the
reason for it..Find it, repair it, and make sure the issue doesnt happen again". The
shepherd had printed "checks green, NO receipt: needs independent review + receipt" for
#1361 every 30 minutes from 17:53Z, but that line only reached a report file nobody reads,
and nothing ran the review. Dependabot cannot run the gate, so every bot PR waited for a
person to notice it (Unite-Group alone had 40 Dependabot PRs in October, each receipted by
hand).

This closes that hand-off gap for the narrow, mechanical case only:
  * GitHub Actions bumps where every changed line swaps the `uses: owner/action@<sha>` pin
    of the same action to another full commit SHA;
  * npm bumps that change nothing but dependency version strings in package.json and the
    lockfiles.
Anything else (a Dockerfile, a README, a script, a new or removed dependency, a tag pin)
takes the general lane below.

The general lane (UNI-3874, founder 11/12/2026: "EVERY PR is still getting hungup behind this
nexus/release-receipt"). Any green PR with no receipt, Dependabot or not, whose builder left it
without running the gate: the full independent review a builder runs. First the discovery
sweep (independent_review refuses a verdict round without one); any blocking finding it lists
is the verdict and goes on the card, since the lane cannot fix code. A clean sweep is followed
by one verdict round (no static-check skip; Tier 1 or 2 from tier_classify.py), then
`issue --affected-tests` under the repo's heavy lock, then `publish`. It refuses, without a review:
  * a head younger than QUIET_S (its builder may still be running the gate itself);
  * a PR Codex or Cursor built (branch prefix, author or Co-authored-by trailer), because the
    Codex reviewer would not be independent: a person card for a Claude-reviewer run by hand;
  * CleanExpo/CCW-CRM (founder lock, 13/11/2026).
A reviewer FAIL is a verdict: one card naming every blocking finding. Merging stays Phill's.

Steps: fetch the head -> classify the diff -> worktree on a local branch tracking the
Dependabot branch -> independent review on a non-Claude lane with a generated Tier 2
brief -> `issue` (which provisions, runs the CI mirror and verifies) -> `publish` ->
remove the worktree. It never merges, pushes, edits code or reads a secret, and it uses
the gate's own commands, so the gate's refusals still apply.

Only a verdict is final for a head (UNI-3575): `published`, or `needs-person` (the diff is
outside the lane, or the reviewer returned FAIL). A `failed` run is a fault on this
machine (a drive it could not read, a service that was not running), so the next run tries
the head again, at most MAX_FAILED_ATTEMPTS times; the last failure then becomes
`needs-person` with a board card that names the fault. Each retry runs the whole lane,
the review included. A later success closes the card.

That cap row is about the lane, not the PR, so it stores the lane's own code version
(UNI-3910). Once the lane's code changes, the head gets one fresh set of attempts; while
the version is the same, or cannot be read, the row stays final. A cap row written before
the version was stored (no version, and the cap's own reason text) gets the same single
fresh set; the next cap row it writes carries a version, so this cannot repeat. Every other `needs-person`
(a reviewer FAIL, no independent builder) is a verdict on the PR and stays final.

Lanes (receipt speed thread, 19/12/2026): up to BOT_RECEIPT_LANES (default 3, at most 8) PRs go
through the lane at once, one run per PR; set BOT_RECEIPT_LANES=1 for the old one-at-a-time
behaviour. Each run is still the full gate on its own exact head, with the same Codex reviewer.

Usage (normally called by pr_shepherd.py):
  bot_receipt.py run --repo CleanExpo/Unite-Group --local ~/Unite-Group --pr 1361 \
      --head <sha> --branch dependabot/github_actions/... --title "..." [--dry-run]
  bot_receipt.py check-diff    # inside a worktree: exit 0 only for an allowlisted diff
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import board_outbox  # noqa: E402
sys.path.append(str(SCRIPTS.parents[2] / "hooks" / "lib"))
import file_lock  # noqa: E402  the one cross-platform lock

GATE = SCRIPTS / "pr_release_gate.py"
REVIEW = SCRIPTS / "independent_review.py"
DISCOVERY = SCRIPTS / "discovery_sweep.py"
STATE = board_outbox.state_dir() / "bot-receipt"  # board_outbox owns the state folder rule
CARD_OWNER = "MacBook lead"  # the board's label for who runs the gate by hand
# Where the disposable review worktrees go. BOT_RECEIPT_WORKTREES wins; else the MacBook's
# documented external-SSD root (also scanned by receipt_autopublish) when it is writable;
# else ~/.claude-worktrees, which is read-only on the MacBook (16/11/2026 Permission denied).
SSD_WORKTREES = Path("/Volumes/MacBook SSD EXT/claude-worktrees")


def default_worktree_root() -> Path:
    override = os.environ.get("BOT_RECEIPT_WORKTREES")
    if override:
        return Path(override).expanduser()
    if SSD_WORKTREES.is_dir() and os.access(SSD_WORKTREES, os.W_OK | os.X_OK):
        return SSD_WORKTREES
    return Path.home() / ".claude-worktrees"


WORKTREES = default_worktree_root()


def worktree_root_problem(root: Path) -> str | None:
    """None when worktrees can be made under root, else one line saying why not."""
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return f"worktree root {root} cannot be created ({exc.strerror or exc})"
    if not os.access(root, os.W_OK | os.X_OK):
        return f"worktree root {root} is not writable"
    return None
NVM = Path.home() / ".nvm/versions/node"
REVIEW_LANE = "codex"
# The one owner of "is this head finished?" (UNI-3575). An allow-list: any result not
# named here, `failed` and any added later, leaves the head open for the next run.
# On 28/11/2026 `failed` was treated as final too, so two machine faults each parked a
# PR behind `done-before`, exit 0, until the stored row was removed by hand.
FINAL_RESULTS = ("published", "needs-person")
MAX_FAILED_ATTEMPTS = 3
# How many gate runs this machine may have going at once (receipt speed thread, 19/12/2026). Before, one machine-wide
# lock let ONE PR through the lane at a time, so N green PRs waited N whole runs (discovery,
# review, issue, publish: up to hours each) and the shepherd stopped on each one in turn.
# Unite-Group #1499-#1503 were green at 23:13Z on 13/12/2026 and got their receipts one by
# one between 06:22Z and 07:05Z on 15/12. Each lane is a slot lock; slot 0 is the old single
# lock file, so an older copy of this script still counts as one running lane. The heavy lock
# (tests) and every gate step are unchanged: this only stops one PR's review waiting on another's.
DEFAULT_LANES = 3
MAX_LANES = 8


def lane_limit() -> int:
    """BOT_RECEIPT_LANES, 1 to MAX_LANES; anything unreadable is the default."""
    try:
        n = int(os.environ.get("BOT_RECEIPT_LANES", DEFAULT_LANES))
    except ValueError:
        return DEFAULT_LANES
    return max(1, min(MAX_LANES, n))


def slot_paths(n: int | None = None) -> list[Path]:
    n = lane_limit() if n is None else n
    return [STATE / "lock"] + [STATE / f"lane-slot-{i}.lock" for i in range(1, n)]


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


def _take(path: Path):
    """An open, locked handle on path, or None when a live holder has it (never waits)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "w", encoding="utf-8")
    try:
        if file_lock.try_lock(handle):
            return handle
    except OSError:
        pass
    handle.close()
    return None


def _release(handle) -> None:
    if handle is not None:
        try:
            file_lock.unlock(handle)
        finally:
            handle.close()


class _Held:
    """A blocking whole-file lock as a context manager, for short critical sections."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a", encoding="utf-8")
        file_lock.lock(self.handle)
        return self

    def __exit__(self, *exc):
        _release(self.handle)
        return False


def git_lock(local) -> "_Held":
    """Serialises this lane's own writes to one local clone (fetch, worktree add/remove,
    branch -D): `worktree add --track` and `branch -D` rewrite .git/config, which git
    refuses to lock twice, and two fetches of one ref can refuse each other."""
    return _Held(STATE / "locks" / f"git-{_safe(str(Path(local).expanduser().resolve()))[-120:]}.lock")
NO_VERSION = object()  # "this row is not a cap row": the lane_version key is not written at all
# The reason the failure cap writes, in attempt(); the one place that text is made.
CAP_REASON_PREFIX = "bot lane failed "
# The lane's own limit on `issue`: never below the floor, else sized by issue_limit_s.
ISSUE_FLOOR_S = 5400
ISSUE_MARGIN_S = 1800  # everything in `issue` besides the longest job, run twice

WORKFLOW_DIRS = (".github/workflows/", ".github/actions/")
MANIFEST = "package.json"
LOCKFILES = {"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock"}
# Only these can be checked entry by entry with the standard library. A pnpm or yarn lockfile
# could carry anything (a new tarball host, a new package) and still look like a bump.
JSON_LOCKFILES = {"package-lock.json", "npm-shrinkwrap.json"}
REGISTRY = "https://registry.npmjs.org/"
ENTRY_FIELDS = ("version", "resolved", "integrity")
EXACT_RE = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
SRI_RE = re.compile(r"sha(?:1|256|384|512)-[A-Za-z0-9+/]+={0,2}")
DEP_KEYS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
USES_RE = re.compile(r"^\s*(?:-\s+)?uses:\s*([^\s@#'\"]+)@([^\s#'\"]+)\s*(?:#.*)?$")
SHA_RE = re.compile(r"[0-9a-f]{40}")
VERSION_RE = re.compile(r"[~^]?\d+(?:\.\d+){0,2}(?:[-+][0-9A-Za-z.-]+)?")

# What blocks is defined once, in references/what-blocks.md, which independent_review puts in
# every prompt. A tier says how much to read, never what a P0 or P1 is (UNI-4315).
TIER2 = "Tier 2 change (dependency bump). WHAT BLOCKS, below, is the only definition of P0 and P1."

# ---- the general lane (UNI-3874)
# Founder, 11/12/2026: "EVERY PR is still getting hungup behind this nexus/release-receipt".
# Only the builder session earned a receipt; when it stopped early the shepherd raised a card
# nobody picked up (Unite-Group #1487 waited 15 hours green). The general lane runs the same
# independent review a builder runs, on any green PR with no receipt, and publishes on PASS.
GENERAL = "general"
# A head younger than this may still have its builder at work, which runs the gate itself.
QUIET_S = 3600
# Founder lock 13/11/2026: no agent touches CCW-CRM. Compared case-insensitively.
EXCLUDED_REPOS = ("cleanexpo/ccw-crm",)
# The reviewer lane is Codex, so a PR Codex built would be reviewed by its own builder.
# Cursor-built PRs stay refused here too: Cursor can run any vendor's model. Read from
# identities and trailers only, never the message body: a message that names the Codex lane
# is not a Codex-built commit.
OTHER_BUILDER_RE = re.compile(r"codex|cursor|openai|chatgpt", re.I)
OTHER_BUILDER_BRANCHES = ("codex/", "cursor/")
# The allow-list (UNI-3874). Every commit base..head must positively show a builder that is
# not Codex: the Claude co-author trailer every Claude session adds, Dependabot as author, or
# a merge GitHub made for "Update branch". A block-list of Codex names failed three review
# rounds running, each time on a Codex build that carried no Codex name.
CLAUDE_MARK_RE = re.compile(r"^\s*co-authored-by:\s*claude\b[^\n<]*<noreply@anthropic\.com>\s*$", re.I | re.M)
DEPENDABOT_AUTHOR = "dependabot[bot]"
GITHUB_COMMITTER = ("GitHub", "noreply@github.com")
TIER1_TEXT = ("Tier 1 change (it touches auth, sessions, permissions, tenancy, billing, migrations, "
              "personal data, secrets or another Tier 1 area). Full review: read every changed line. "
              "WHAT BLOCKS, below, is the only definition of P0 and P1.")
TIER2_TEXT = "Tier 2 change. WHAT BLOCKS, below, is the only definition of P0 and P1."


# ---------------------------------------------------------------- diff classification (pure)

def changed_lines(base: str, head: str) -> tuple[list[str], list[str]]:
    """Every removed and added line. Opcodes, not unified_diff text: a content line that
    itself starts with '--' or '++' must never be mistaken for a diff header and skipped."""
    a, b = base.splitlines(), head.splitlines()
    removed: list[str] = []
    added: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            removed += a[i1:i2]
            added += b[j1:j2]
    return removed, added


def _uses(lines: list[str]) -> list[tuple[str, str]] | None:
    out = []
    for line in lines:
        m = USES_RE.match(line)
        if not m:
            return None
        out.append((m.group(1), m.group(2)))
    return out


def _manifest_problem(path: str, base: str, head: str) -> str | None:
    try:
        a, b = json.loads(base), json.loads(head)
    except ValueError:
        return f"{path} is not valid JSON"
    if not isinstance(a, dict) or not isinstance(b, dict):
        return f"{path} is not a JSON object"
    if {k: v for k, v in a.items() if k not in DEP_KEYS} != {k: v for k, v in b.items() if k not in DEP_KEYS}:
        return f"{path} changes something other than dependency versions"
    for key in DEP_KEYS:
        da, db = a.get(key, {}), b.get(key, {})
        if not isinstance(da, dict) or not isinstance(db, dict):
            return f"{path} {key} is not an object"
        if set(da) != set(db):
            return f"{path} adds or removes a dependency in {key}"
        for name, new in db.items():
            if new != da[name] and not (isinstance(new, str) and VERSION_RE.fullmatch(new)):
                return f"{path} sets {key}.{name} to {new!r}, which is not a plain version"
    return None


def _tarball(entry_key, version) -> str | None:
    """The npm registry tarball URL for a lockfile entry ("node_modules/@s/n" or a v1 "@s/n")."""
    if not entry_key or not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        return None
    name = entry_key.rsplit("node_modules/", 1)[-1]
    return f"{REGISTRY}{name}/-/{name.rsplit('/', 1)[-1]}-{version}.tgz"


def _entry_problem(path: str, where: str, key: str, x: dict, y: dict) -> str | None:
    """A lockfile package entry may change only by moving to another exact registry release:
    an exact version, that package's own registry tarball at it, and a new integrity hash.
    Every other value in it must stay byte-identical (checked by the walk)."""
    moved = [f for f in ENTRY_FIELDS if x.get(f) != y.get(f)]
    if not moved:
        return None
    version = y.get("version")
    if "version" not in moved:
        return f"{path} changes {where}/{moved[0]} without a version move"
    if not isinstance(version, str) or not EXACT_RE.fullmatch(version):
        return f"{path} sets {where}/version to {version!r}, which is not an exact registry version"
    if y.get("resolved") != _tarball(key, version):
        return f"{path} sets {where}/resolved to {y.get('resolved')!r}, not that package's registry tarball"
    integrity = y.get("integrity")
    if not isinstance(integrity, str) or not SRI_RE.fullmatch(integrity) or integrity == x.get("integrity"):
        return f"{path} sets {where}/integrity to {integrity!r}, which is not a new integrity hash"
    return None


def _lock_problem(path: str, base: str, head: str) -> str | None:
    """None only when the two npm lockfiles hold the same packages and keys, every changed
    package entry moves to another exact registry release (`_entry_problem`), and every other
    changed value is a plain version inside a dependency map. Anything else is a person's call.

    Three Codex rounds (04/11/2026) each found one more field that could change what is
    installed while passing as a bump; checking every field by type replaced patching them
    one at a time."""
    try:
        a, b = json.loads(base), json.loads(head)
    except ValueError:
        return f"{path} is not valid JSON"

    def walk(x, y, where, parent, grand):
        if isinstance(x, dict) and isinstance(y, dict):
            if set(x) != set(y):
                return f"{path} adds or removes {sorted(set(x) ^ set(y))[0]!r} under {where or 'the root'}"
            entry = "version" in x and parent not in DEP_KEYS + ("requires",)
            if entry:
                problem = _entry_problem(path, where, parent, x, y)
                if problem:
                    return problem
            for k in x:
                if entry and k in ENTRY_FIELDS:
                    continue  # judged together by _entry_problem
                problem = walk(x[k], y[k], f"{where}/{k}", k, parent)
                if problem:
                    return problem
            return None
        if x == y:
            return None
        if isinstance(x, str) and isinstance(y, str) and grand in DEP_KEYS + ("requires",) \
                and VERSION_RE.fullmatch(y):
            return None
        return f"{path} changes {where} to {y!r}, which is not a registry version move"

    return walk(a, b, "", None, None)


def classify(files: dict[str, tuple[str | None, str | None]]) -> tuple[str | None, str]:
    """('actions' | 'npm', why) for an allowlisted diff, else (None, the first reason it is not).

    `files` maps each changed path to (base text, head text); None means absent on that side."""
    if not files:
        return None, "no changed files"
    paths = sorted(files)
    for p in paths:
        if files[p][0] is None or files[p][1] is None:
            return None, f"{p} is added or deleted"
    if all(p.startswith(WORKFLOW_DIRS) and p.endswith((".yml", ".yaml")) for p in paths):
        for p in paths:
            removed, added = changed_lines(*files[p])
            old, new = _uses(removed), _uses(added)
            if old is None or new is None:
                return None, f"{p} changes a line that is not a `uses:` pin"
            if not new:
                return None, f"{p} has no line change"
            if sorted(name for name, _ in old) != sorted(name for name, _ in new):
                return None, f"{p} adds, removes or renames an action"
            mutable = [ref for _, ref in old + new if not SHA_RE.fullmatch(ref)]
            if mutable:
                return None, f"{p} pins to the mutable ref {mutable[0]}"
        return "actions", f"{len(paths)} workflow file(s), `uses:` SHA pin changes only"
    names = [Path(p).name for p in paths]
    if all(n == MANIFEST or n in LOCKFILES for n in names):
        if not any(n in LOCKFILES for n in names):
            return None, "package.json changed without a lockfile"
        for p in paths:
            name = Path(p).name
            if name in LOCKFILES and name not in JSON_LOCKFILES:
                return None, f"{p} cannot be checked entry by entry, so it needs a person"
            problem = (_manifest_problem if name == MANIFEST else _lock_problem)(p, *files[p])
            if problem:
                return None, problem
        return "npm", f"{len(paths)} manifest/lockfile(s), dependency versions only"
    outside = next(p for p in paths if Path(p).name != MANIFEST and Path(p).name not in LOCKFILES)
    return None, f"{outside} is outside the dependency-only allowlist"


# ---------------------------------------------------------------- git helpers

def run(cmd, cwd=None, env=None, timeout=None):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


def git(root, *args) -> str:
    r = run(["git", "-C", str(root), *args])
    if r.returncode:
        raise RuntimeError(f"git {' '.join(args[:2])} failed: {r.stderr.strip()[:200]}")
    return r.stdout


def diff_files(root, base: str, head: str) -> dict[str, tuple[str | None, str | None]]:
    files: dict[str, tuple[str | None, str | None]] = {}
    for line in git(root, "diff", "--no-renames", "--name-status", base, head).splitlines():
        status, _, path = line.partition("\t")
        files[path] = (None if status.startswith("A") else git(root, "show", f"{base}:{path}"),
                       None if status.startswith("D") else git(root, "show", f"{head}:{path}"))
    return files


def facts(root, kind: str, files) -> list[str]:
    """Builder-side facts for the brief. The reviewer is told to re-check every one."""
    out = []
    for p in sorted(files):
        removed, added = changed_lines(*files[p])
        if kind == "actions":
            for (name, old), (_, new) in zip(sorted(_uses(removed) or []), sorted(_uses(added) or [])):
                line = f"- {p}: {name} {old} -> {new}"
                repo = "/".join(name.split("/")[:2])
                r = run(["gh", "api", f"repos/{repo}/compare/{old}...{new}", "--jq",
                         '"ahead_by=\\(.ahead_by) behind_by=\\(.behind_by) commits=" + '
                         '([.commits[].commit.message|split("\\n")[0]]|join(" | "))'])
                line += f"\n  upstream compare: {r.stdout.strip()[:600]}" if r.returncode == 0 else \
                    "\n  upstream compare: NOT READ, check it yourself"
                out.append(line)
        elif Path(p).name == MANIFEST:
            a, b = json.loads(files[p][0]), json.loads(files[p][1])
            for key in DEP_KEYS:
                for name, new in (b.get(key) or {}).items():
                    if new != (a.get(key) or {}).get(name):
                        out.append(f"- {p}: {key}.{name} {a[key][name]} -> {new}")
        else:
            out.append(f"- {p}: lockfile, {len(removed)} line(s) removed, {len(added)} added")
    return out


def build_brief(repo: str, number: int, title: str, base: str, head: str, kind: str, fact_lines) -> str:
    suite = ("The diff touches only workflow files, so a YAML parse of each changed file, plus "
             "confirming no application code changed, is acceptable evidence." if kind == "actions" else
             "Run the affected package's install and test commands from CI. If that cannot finish "
             "inside the budget, mark it N/A with the reason; GitHub CI on this head is green.")
    checks = ("- Is each new pin a full 40-character SHA that matches the upstream release tag the "
              "comment names? Pinned, not a mutable tag?\n"
              "- Do the workflows' permissions, triggers, secrets or inputs change? (They should not.)\n"
              "- Does the upstream diff add any network call, permission or secret use beyond the "
              "version bump?" if kind == "actions" else
              "- Is every bumped package the real registry package (lockfile `resolved` on "
              "registry.npmjs.org, integrity present), not a git, file or tarball source?\n"
              "- Does any bumped version add an install script, a new transitive dependency of note, "
              "or a known advisory?\n"
              "- Is the bump within the same major unless the PR says otherwise, and does CI cover it?")
    return f"""INDEPENDENT REVIEWER, PR release gate. Plain correctness review.

{TIER2}

Repo: {repo}, PR #{number} (Dependabot): {title}
Your cwd is a disposable review worktree at the candidate head.
base_sha: {base}
head_sha: {head}
implementation_agent: claude
Scope: full review
Budget: ~30 tool calls.

REPORT CONTRACT (non-negotiable field names):
Write `reviewer-report.json` in your cwd ONCE, when the review is finished, never a draft or
progress copy: if the run stops early, a draft there is read as your verdict. Schema and exact field names are in
~/.claude/skills/pr-release-gate/references/reviewer-report-schema.md:
- schema 2; verdict PASS|FAIL.
- `blocking_findings` holds P0/P1 only. P2s go in the `warnings` list.
Set `implementation_agent` to exactly "claude", even though the PR author is dependabot.
A FAIL must name at least one blocking finding. If you cannot complete an item, mark it N/A with the reason.

Emit all eight checklist items, using these exact ids:
coverage-ledger, plan-conformance, weakened-checks, mutation-control, guard-falsification,
clean-environment-suite, blast-radius, outbound-actions.
- mutation-control and guard-falsification may be N/A with a reason: the diff adds no test or guard.
- clean-environment-suite: run what CI runs for this diff, via
  `python3 -I ~/.claude/skills/pr-release-gate/scripts/clean_env.py -- <cmd>` (no shell; works in the Codex Windows sandbox).
  {suite}

FAILURE-PATH INVENTORY
- Exits: the diff changes pins only; no code path, exit or error handling is added or removed.
- Races: none introduced; the lockfile and workflow pins are read by CI only.
- Readers and writers: the changed manifests and lockfiles are consumed by the install step; name any other.

KNOWN FACTS (computed by the shepherd's bot lane, not by a person; re-check every one):
- Diff class: {kind}. The lane's allowlist accepted it as a dependency-pin-only change.
{chr(10).join(fact_lines)}
- Every GitHub check on this head other than nexus/release-receipt was green when the lane started.

Check:
{checks}
"""


# ---------------------------------------------------------------- general lane (pure)

def excluded(repo: str) -> bool:
    return repo.strip().lower() in EXCLUDED_REPOS


def builder_problem(branch: str, commits: list[dict], pr_author: str = "") -> str | None:
    """None only when every commit base..head positively shows a builder that is not Codex.

    `commits` rows are commits_between's dicts. A Codex, Cursor or OpenAI name in the branch,
    the PR author, any identity or any Co-authored-by trailer refuses at once. Then each
    commit must carry a known-builder mark (CLAUDE_MARK_RE, Dependabot as author, or a
    GitHub "Update branch" merge); a commit with none is unknown provenance, and unknown is
    refused, never assumed independent."""
    if branch.lower().startswith(OTHER_BUILDER_BRANCHES):
        return f"branch {branch} was built by a Codex or Cursor agent"
    if pr_author and OTHER_BUILDER_RE.search(pr_author):
        return f"the PR was opened by {pr_author}, a Codex or Cursor account"
    if not commits:
        return "no commits between base and head"
    for cm in commits:
        trailers = [line for line in cm["message"].splitlines()
                    if line.strip().lower().startswith("co-authored-by:")]
        for text in (cm["an"], cm["ae"], cm["cn"], cm["ce"], *trailers):
            if OTHER_BUILDER_RE.search(text):
                return f"a commit names a Codex, Cursor or OpenAI builder ({text.strip()[:80]})"
    for cm in commits:
        known = (CLAUDE_MARK_RE.search(cm["message"])
                 or cm["an"] == DEPENDABOT_AUTHOR
                 or (len(cm["parents"]) > 1 and (cm["cn"], cm["ce"]) == GITHUB_COMMITTER))
        if not known:
            return (f"commit {cm['sha'][:12]} carries no builder mark (no Claude co-author trailer, "
                    "not Dependabot, not a GitHub update-branch merge), so who built it is unknown")
    return None


def tier_for(paths: list[str], tier1_list_text: str | None) -> tuple[int, list[str]]:
    """The one owner of the tier rule is tier_classify.py; its fail-safe (Tier 1) applies."""
    import tier_classify
    verdict = tier_classify.classify(paths, tier1_list_text)
    return verdict["tier"], verdict["reasons"]


def general_brief(repo: str, number: int, title: str, base: str, head: str,
                  tier: int, tier_reasons: list[str], paths: list[str]) -> str:
    listed = "\n".join(f"- {p}" for p in paths[:200])
    more = f"\n- ... and {len(paths) - 200} more" if len(paths) > 200 else ""
    return f"""INDEPENDENT REVIEWER, PR release gate. Plain correctness review.

{TIER1_TEXT if tier == 1 else TIER2_TEXT}

Repo: {repo}, PR #{number}: {title}
Your cwd is a disposable review worktree at the candidate head.
base_sha: {base}
head_sha: {head}
implementation_agent: claude
Scope: full review
Budget: ~60 tool calls.

Why you are reviewing it: the PR's builder pushed it and stopped before running the release
gate, so the shepherd's general lane runs the review the builder would have run. Read the
diff (`git diff {base[:12]}...{head[:12]}`), the PR's tests and the code they touch.

REPORT CONTRACT (non-negotiable field names):
Write `reviewer-report.json` in your cwd ONCE, when the review is finished, never a draft or
progress copy: if the run stops early, a draft there is read as your verdict. Schema and exact field names are in
~/.claude/skills/pr-release-gate/references/reviewer-report-schema.md:
- schema 2; verdict PASS|FAIL.
- `blocking_findings` holds P0/P1 only. P2s go in the `warnings` list.
Set `implementation_agent` to exactly "claude".
A FAIL must name at least one blocking finding. If you cannot complete an item, mark it N/A with the reason.

Emit all eight checklist items, using these exact ids:
coverage-ledger, plan-conformance, weakened-checks, mutation-control, guard-falsification,
clean-environment-suite, blast-radius, outbound-actions.
- clean-environment-suite: run the tests CI runs for the changed area, via
  `python3 -I ~/.claude/skills/pr-release-gate/scripts/clean_env.py -- <cmd>` (no shell).
  If the full suite cannot finish inside the budget, run the affected tests and say so;
  GitHub CI on this head is green.

FAILURE-PATH INVENTORY (the lane did not build this change: derive each list from the diff)
- Exits: every way the changed code can stop or return; name the test for each, or the gap.
- Races: every async or timing race the change adds; name the test for each, or the gap.
- Readers and writers: every other reader and writer of the data it changes; name the test for each, or the gap.

KNOWN FACTS (computed by the shepherd's general lane, not by a person; re-check every one):
- Tier {tier}: {"; ".join(tier_reasons)[:600]}
- Every GitHub check on this head other than nexus/release-receipt was green when the lane started.
- Changed paths ({len(paths)}):
{listed}{more}
"""


def heavy_lock(repo: str) -> Path:
    """The per-repo lock `issue --affected-tests` needs for a full-suite fallback (UNI-3541).
    pr_release_gate.heavy_lock_path owns the path (L27): this lane, a lead's `issue` and a queue
    job must queue on ONE file, so there is no lane-local directory or override here."""
    import pr_release_gate as gate  # lazy, as below: the gate never imports us
    return gate.heavy_lock_path(repo.split("/")[-1])


# ---------------------------------------------------------------- board card

def board_card(repo: str, number: int, status: str, text: str) -> tuple[bool, str]:
    """One owner for board writes: board_outbox queues the card when the Mini is away (UNI-3575).

    `owner` is what puts the card on someone's list: the board's readers route on that field,
    not on the note. The lane and the by-hand gate run are on the MacBook (UNI-3660).

    Returns (held, message); held False means the card is nowhere and must be retried."""
    card = {"id": f"MAC-BOT-RECEIPT-{repo.split('/')[-1].upper()}-{number}",
            "title": f"{repo} #{number}: PR needs a person for its release receipt",
            "owner": CARD_OWNER,
            "status": status, "note": text, "result": text}
    return board_outbox.send_ok(card)


def _sh(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


# ---------------------------------------------------------------- the lane

def node_bin(root: Path) -> Path | None:
    """The newest installed nvm Node whose major matches package.json engines.node."""
    try:
        spec = str(json.loads((root / "package.json").read_text(encoding="utf-8")).get("engines", {}).get("node", ""))
    except (OSError, ValueError, AttributeError):
        return None
    m = re.search(r"\d+", spec)
    if not m:
        return None
    found = [p for p in NVM.glob(f"v{m.group(0)}.*") if (p / "bin" / "node").is_file()]
    found.sort(key=lambda p: tuple(int(x) for x in re.findall(r"\d+", p.name)))
    return found[-1] / "bin" if found else None


def load_attempts() -> dict:
    f = STATE / "attempts.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
    except ValueError:
        return {}


def lane_version() -> str | None:
    """Full commit id of the checkout this script runs from, or None when it cannot be read."""
    try:
        r = subprocess.run(["git", "-C", str(SCRIPTS), "rev-parse", "HEAD"],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = r.stdout.strip()
    return sha if r.returncode == 0 and re.fullmatch(r"[0-9a-f]{40,64}", sha) else None


def save_attempt(key: str, head: str, result: str, reason: str, card_pending: dict | None = None,
                 attempts_made: int | None = None, version=NO_VERSION) -> None:
    # Lanes run side by side (receipt speed thread, 19/12/2026): the read-modify-write is one holder at a time, and
    # the file is replaced whole, so one lane's row can never drop another's.
    STATE.mkdir(parents=True, exist_ok=True)
    with _Held(STATE / "attempts.lock"):
        _save_attempt_locked(key, head, result, reason, card_pending, attempts_made, version)


def _save_attempt_locked(key, head, result, reason, card_pending, attempts_made, version) -> None:
    attempts = load_attempts()
    attempts[key] = {"head": head, "result": result, "reason": reason,
                     "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if card_pending:
        attempts[key]["card_pending"] = card_pending
    if attempts_made:
        attempts[key]["attempts"] = attempts_made
    if version is not NO_VERSION:  # a cap row always has the key; None means git could not say
        attempts[key]["lane_version"] = version
    tmp = STATE / f"attempts.json.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(attempts, indent=1), encoding="utf-8")
    os.replace(tmp, STATE / "attempts.json")


def failed_attempts(prior: dict | None, head: str) -> int:
    """How many times the lane has already failed on this head. A `failed` row stored
    before the count existed is one attempt; a row for another head counts for nothing."""
    if not prior or prior.get("head") != head or prior.get("result") != "failed":
        return 0
    made = prior.get("attempts")
    return made if isinstance(made, int) and made >= 1 else 1


def settled(prior: dict | None, head: str) -> bool:
    """A verdict is stored for this head, so the lane does not run on it again.

    A `needs-person` row stored only because the diff was not a pin-only bump is not a
    verdict any more (UNI-3874): the general lane now reviews that head. A `needs-person`
    row written by the failure cap carries the lane's code version (UNI-3910): it is final
    only while that version is the running one. A version that cannot be read keeps it final."""
    if not prior or prior.get("head") != head or prior.get("result") not in FINAL_RESULTS:
        return False
    if prior.get("result") == "needs-person":
        if "lane_version" in prior:
            stored, now = prior["lane_version"], lane_version()
            if stored and now and now != stored:
                return False  # the lane's code changed since it gave up on this head
        elif str(prior.get("reason", "")).startswith(CAP_REASON_PREFIX):
            return False  # a cap row from before the key existed: one fresh set (UNI-3910)
    return not str(prior.get("reason", "")).startswith("not a pin-only bump")


def head_age_s(local, head: str) -> float | None:
    """Seconds since the head commit was committed, or None when git cannot say."""
    try:
        return datetime.now(timezone.utc).timestamp() - int(git(local, "log", "-1", "--format=%ct", head).strip())
    except (RuntimeError, ValueError):
        return None


def commits_between(local, base: str, head: str) -> list[dict]:
    """One dict per commit base..head: sha, parents, an, ae, cn, ce (author and committer
    name and email) and message, as builder_problem reads them."""
    out = git(local, "log", "--format=%H%x1f%P%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%B%x1e", f"{base}..{head}")
    rows = []
    for record_ in out.split("\x1e"):
        parts = record_.strip("\n").split("\x1f")
        if len(parts) == 7:
            sha, parents, an, ae, cn, ce, message = parts
            rows.append({"sha": sha, "parents": parents.split(), "an": an, "ae": ae,
                         "cn": cn, "ce": ce, "message": message})
    return rows


def changed_paths(local, base: str, head: str) -> list[str]:
    """Names only: the general lane never decodes file contents, so a binary file cannot stop it."""
    return sorted(p for p in git(local, "diff", "--name-only", "--no-renames", base, head).splitlines() if p)


def record(key: str, head: str, result: str, reason: str,
           repo: str, number: int, status: str, text: str, version=NO_VERSION) -> str:
    """Send the card, then save the attempt with the card marked pending unless it is held.

    The attempt is the record that stops a second gate run on a head, so it is written
    after the card and carries whether the card still has to be delivered (review of
    28632901: saving first lost the card for good when the outbox could not hold it)."""
    held, msg = board_card(repo, number, status, text)
    save_attempt(key, head, result, reason, None if held else {"status": status, "text": text},
                 version=version)
    return msg


def last_line(r) -> str:
    lines = (r.stdout + r.stderr).strip().splitlines()
    return lines[-1][:240] if lines else f"exit {r.returncode}"


def attempt(repo: str, local: str, number: int, head: str, branch: str, title: str,
            dry_run: bool = False, lane: str = "bot", last_activity: float | None = None,
            pr_author: str = "") -> tuple[str, str]:
    """('published' | 'needs-person' | 'skipped' | 'failed' | 'done-before', reason). Never raises.

    lane "bot": a Dependabot PR; a pin-only bump takes the narrow lane, anything else the
    general lane. lane "general": any other green PR with no receipt (UNI-3874).
    `last_activity` is when GitHub last started a check on this head (epoch seconds), the
    shepherd's reading of when the builder last pushed or re-ran CI; None means unknown.
    'done-before' is returned only for a head whose stored result is in FINAL_RESULTS.
    'failed' means this run hit a fault and the next run tries the head again."""
    if excluded(repo):
        return "skipped", f"{repo} is excluded from every lane (founder lock)"
    STATE.mkdir(parents=True, exist_ok=True)
    key = f"{repo}#{number}"
    prior = load_attempts().get(key)
    if settled(prior, head):
        done = f"already tried this head: {prior['result']}: {prior['reason']}"
        card = prior.get("card_pending")
        if card and not dry_run:
            done += "; card retried: " + record(key, head, prior["result"], prior["reason"],
                                               repo, number, card["status"], card["text"],
                                               version=prior.get("lane_version", NO_VERSION))
        return "done-before", done
    # One run per PR, and at most lane_limit() runs on this machine (receipt speed thread, 19/12/2026).
    pr_lock = _take(STATE / "locks" / f"pr-{_safe(key)}.lock")
    if pr_lock is None:
        return "skipped", "another bot lane run is already on this PR"
    lock = None
    for slot in slot_paths():
        lock = _take(slot)
        if lock is not None:
            break
    if lock is None:
        _release(pr_lock)
        return "skipped", f"all {lane_limit()} bot lanes are busy; this PR is tried on the next run"
    try:
        # Read the stored row again now the lock is held: a run that finished while this
        # one was starting may have stored a verdict, or one more failure, for this head.
        prior = load_attempts().get(key)
        if settled(prior, head):
            return "done-before", f"already tried this head: {prior['result']}: {prior['reason']}"
        tries = failed_attempts(prior, head)
        try:
            with git_lock(local):
                git(local, "fetch", "--quiet", "origin", "main", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
            if git(local, "rev-parse", f"origin/{branch}").strip() != head:
                return "skipped", "the branch moved since GitHub was read"
            base = git(local, "merge-base", head, "origin/main").strip()
            kind, why = None, "not a Dependabot PR"
            if lane == "bot":
                try:
                    kind, why = classify(diff_files(local, base, head))
                except UnicodeDecodeError:  # a binary file is never a pin-only bump
                    kind, why = None, "the diff has a binary file"
            commits = commits_between(local, base, head) if kind is None else []
        except (RuntimeError, UnicodeDecodeError) as exc:
            return "skipped", f"could not read the diff: {exc}"
        if kind is None:
            # Not a pin-only bump: the general lane runs the full review (UNI-3874).
            kind, why = GENERAL, f"general lane ({why})"
            if last_activity is None:
                return "skipped", "GitHub gave no check start time for this head, so its builder may still be at work"
            commit_age = head_age_s(local, head)
            if commit_age is None:
                return "skipped", "could not read the head commit's time"
            # The later of the commit and the last check GitHub started on this head: an old
            # commit pushed a minute ago is a builder at work (sweep of bc15c607).
            age = min(commit_age, time.time() - last_activity)
            if age < QUIET_S:
                return "skipped", (f"last activity on this head was {int(age // 60)} min ago; its builder "
                                   f"gets {QUIET_S // 60} min to run the gate itself")
            # Every general-lane head, Dependabot's included: a Codex commit pushed onto a
            # Dependabot branch is still Codex's work (sweep of bc15c607).
            problem = builder_problem(branch, commits, pr_author)
            if problem:
                reason = f"the Codex reviewer would not be independent: {problem}"
                if dry_run:
                    return "skipped", reason
                text = (f"Head {head[:12]} is green without a receipt, and {reason}. Owner: "
                        "macbook-lead runs the gate by hand with a Claude reviewer.")
                return "needs-person", f"{reason}; {record(key, head, 'needs-person', reason, repo, number, 'todo', text)}"
        if dry_run:
            return "skipped", f"(dry-run) would run the gate: {why}"
        if tries >= MAX_FAILED_ATTEMPTS:  # a stored row already at the limit: never a further run
            result, reason = "failed", prior["reason"]
        else:
            result, reason = _run_gate(repo, local, number, head, branch, title, base, kind)
            tries += result == "failed"
        if result == "failed" and tries < MAX_FAILED_ATTEMPTS:
            # A fault on this machine, not a verdict: no person card yet, and the stored
            # row stays open so the next run tries this head again.
            save_attempt(key, head, "failed", reason, attempts_made=tries)
            return "failed", (f"{reason}; attempt {tries} of {MAX_FAILED_ATTEMPTS}, "
                              "this head is tried again on the next run")
        cap_version = NO_VERSION
        if result == "failed":
            result = "needs-person"
            text = (f"Bot lane failed {tries} times on head {head[:12]}; last fault: {reason}. "
                    "Owner: macbook-lead fixes that fault and runs the gate on this head by hand.")
            reason = f"{CAP_REASON_PREFIX}{tries} times on this head, last fault: {reason}"
            status = "todo"
            cap_version = lane_version()  # a fix to the lane earns this head one fresh set of attempts
        elif result == "needs-person":
            status, text = "todo", (f"Head {head[:12]} needs a person: {reason}. Owner: macbook-lead "
                                    "reads the review and runs the gate by hand.")
        else:
            status, text = "done", f"Bot lane published the receipt on head {head[:12]}."
        return result, f"{reason}; {record(key, head, result, reason, repo, number, status, text, cap_version)}"
    finally:
        _release(lock)
        _release(pr_lock)


def issue_limit_s(wt: Path) -> int:
    """The lane's limit on `issue`, which runs the CI mirror up to twice: on the head, then on
    the head merged with main. It follows from the declared job limits of both, never from a
    number copied here. On 30/11/2026 a fixed 5400 s was about to be shorter than one job
    allowed 100 minutes (UNI-3677). A queue wait for the mirror lock still counts inside it."""
    import ci_mirror  # needs PyYAML, as `issue` itself does; not needed to import this module
    import yaml
    texts = [p.read_text(encoding="utf-8") for p in (wt / ".github/workflows").glob("*.y*ml")]
    texts += [git(wt, "show", f"origin/main:{name}") for name in
              git(wt, "ls-tree", "--name-only", "origin/main", ".github/workflows/").splitlines()
              if name.endswith((".yml", ".yaml"))]
    longest = 0
    for text in texts:
        for job in ((yaml.safe_load(text) or {}).get("jobs") or {}).values():
            if str(job.get("timeout-minutes", "")).isdigit():  # an expression has no number yet
                longest = max(longest, ci_mirror.step_limit_s(job, None)[0])
    return max(ISSUE_FLOOR_S, 2 * longest + ISSUE_MARGIN_S)


def _run_gate(repo, local, number, head, branch, title, base, kind) -> tuple[str, str]:
    problem = worktree_root_problem(WORKTREES)
    if problem:  # refuse before any step runs, not mid-run when the worktree is added
        return "failed", f"{problem}; set BOT_RECEIPT_WORKTREES to a writable directory"
    tag = f"{repo.split('/')[-1]}-{number}-{head[:8]}"
    work = STATE / tag
    work.mkdir(parents=True, exist_ok=True)
    wt = WORKTREES / f"bot-receipt-{tag}"
    local_branch = f"bot-receipt/{number}-{head[:8]}"
    env = {k: v for k, v in os.environ.items() if k != "GIT_ASKPASS"}
    if wt.exists():
        # Never clear a worktree this run did not make: it may hold someone's unsaved work.
        return "failed", f"worktree {wt} already exists; left for a person"
    if run(["git", "-C", local, "rev-parse", "--verify", "--quiet", f"refs/heads/{local_branch}"]).returncode == 0:
        # Never reset or delete a branch this run did not make: it may carry unmerged commits.
        return "failed", f"branch {local_branch} already exists; left for a person"
    log = open(work / "lane.log", "a", encoding="utf-8")
    created = False

    def step(name, cmd, cwd, timeout):
        log.write(f"\n== {name}: {' '.join(map(str, cmd))}\n")
        log.flush()
        r = run(cmd, cwd=cwd, env=env, timeout=timeout)
        log.write(r.stdout[-20000:] + r.stderr[-20000:])
        log.flush()
        return r

    try:
        with git_lock(local):
            r = step("worktree", ["git", "-C", local, "worktree", "add", "--track", "-b", local_branch,
                                  str(wt), f"origin/{branch}"], None, 300)
        if r.returncode:
            return "failed", f"worktree: {last_line(r)}"
        created = True
        nb = node_bin(wt)
        if nb:
            env["PATH"] = f"{nb}:{env.get('PATH', '')}"
        brief = work / "brief.md"
        report = work / "reviewer-report.json"
        review_cmd = [sys.executable, str(REVIEW), "--brief", str(brief), "--base", base, "--head", head,
                      "--out", str(report), "--repo", str(wt),
                      "--lane", REVIEW_LANE]
        if kind == GENERAL:
            # The full review a builder runs: no discovery or static-check skip (UNI-3874).
            paths = changed_paths(local, base, head)
            try:
                tier1_list = git(local, "show", "origin/main:.github/tier1-paths.txt")
            except RuntimeError:
                tier1_list = None  # tier_classify then fails safe to Tier 1
            tier, tier_reasons = tier_for(paths, tier1_list)
            brief.write_text(general_brief(repo, number, title, base, head, tier, tier_reasons, paths), encoding="utf-8")
            # The gate's own brief check, called, never copied: a brief it refuses would
            # stop the sweep with exit 3 and no review (sweep of bc15c607).
            import independent_review
            problem = independent_review.brief_problem(brief)
            if problem:
                return "failed", f"general brief refused by the gate's brief check: {problem[:200]}"
            # independent_review refuses a verdict round until a discovery sweep is recorded
            # for the merge-base (exit 3). A builder runs the sweep, fixes every blocking
            # finding, then runs one verdict round. The lane cannot fix code, so a sweep
            # that lists any blocking finding is the verdict, and it goes on the card.
            # Each try gets its own folder, so a retry after a later fault starts clean and
            # the earlier try's findings stay for a person to read.
            sweep_dir = work / f"discovery-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
            # The tests this change can affect run before any lane (UNI-4023), under the same
            # heavy lock `issue --affected-tests` takes below.
            r = step("discovery", [sys.executable, str(DISCOVERY), "--brief", str(brief), "--base", base,
                                   "--head", head, "--repo", str(wt), "--out-dir", str(sweep_dir),
                                   "--lane", REVIEW_LANE, "--heavy-lock", str(heavy_lock(repo))],
                     wt, 4200)
            if r.returncode:
                return "failed", f"discovery sweep: {last_line(r)}"
            try:
                merged = json.loads((sweep_dir / "discovery-findings.json").read_text(encoding="utf-8-sig"))
                found = [f for g in merged.get("groups") or [] for f in g.get("findings") or []]
            except (OSError, ValueError, AttributeError, TypeError) as exc:
                return "failed", f"discovery sweep: findings unreadable ({exc})"
            blocking = [f for f in found if isinstance(f, dict) and f.get("bucket") == "blocking_findings"]
            if blocking:
                label = " | ".join(str(f.get("title") or f.get("summary") or f)[:160] for f in blocking[:5])
                return "needs-person", (f"discovery sweep ({REVIEW_LANE}) found {len(blocking)} "
                                        f"blocking: {label}; every finding is in "
                                        f"{sweep_dir / 'discovery-findings.json'}")
        else:
            brief.write_text(build_brief(repo, number, title, base, head, kind, facts(local, kind, diff_files(local, base, head))), encoding="utf-8")
            review_cmd += [
                # A classify()-allowlisted pin-only bot bump has no defect classes
                # to sweep for; the skip is recorded in the report.
                "--skip-discovery", f"bot_receipt: allowlisted {kind} pin-only bump",
                # Its `issue` binds only check-diff, never lint (UNI-3540).
                "--skip-static-check",
                f"bot_receipt: allowlisted {kind} pin-only bump; issue runs check-diff",
                "--skip-tests",
                f"bot_receipt: allowlisted {kind} pin-only bump; issue runs check-diff"]
        if kind == GENERAL:
            review_cmd += ["--heavy-lock", str(heavy_lock(repo))]
        report.unlink(missing_ok=True)
        r = step("review", review_cmd, wt, 5400 if kind == GENERAL else 3600)
        if r.returncode or not report.is_file():
            return "failed", f"review lane {REVIEW_LANE}: {last_line(r)}"
        verdict = json.loads(report.read_text(encoding="utf-8-sig"))
        answer = str(verdict.get("verdict") or "").upper()
        blocking = verdict.get("blocking_findings") or []
        if answer == "FAIL" and isinstance(blocking, list) and blocking:
            # Every blocking finding goes on the card, so it says what to fix (UNI-3874).
            label = " | ".join(
                (str(f.get("title") or f.get("summary") or f)[:160] if isinstance(f, dict) else str(f)[:160])
                for f in blocking[:5])
            # The reviewer's FAIL is a verdict on the PR, so it is final: running the review
            # again for a different answer would be review shopping.
            return "needs-person", (f"reviewer {REVIEW_LANE} FAIL, {len(blocking)} blocking: {label}; "
                                    f"the whole report is {report}")
        if answer != "PASS":
            # Neither a PASS nor a FAIL that names a finding: the review did not work, which
            # is a fault to run again, never a verdict on the PR.
            return "failed", (f"review lane {REVIEW_LANE}: report has no usable verdict "
                              f"({str(verdict.get('verdict'))[:40]!r}, {len(blocking)} blocking)")
        issue_cmd = [sys.executable, str(GATE), "issue", "--primary-agent", "claude",
                     "--review-report", str(report)]
        if kind == GENERAL:
            # The tests this change can affect, or the full suite under the repo's heavy lock
            # (UNI-3541), exactly as a builder's `issue` runs them.
            issue_cmd += ["--affected-tests", "--heavy-lock", str(heavy_lock(repo))]
        else:
            issue_cmd += ["--test", f"{sys.executable} {Path(__file__).resolve()} check-diff"]
        r = step("issue", issue_cmd, wt, issue_limit_s(wt))
        if r.returncode:
            return "failed", f"issue: {last_line(r)}"
        r = step("publish", [sys.executable, str(GATE), "publish", "--repo-path", str(wt)], wt, 900)
        if r.returncode:
            return "failed", f"publish: {last_line(r)}"
        import pr_release_gate as gate  # lazy, as in heavy_lock: the gate never imports us
        # Nobody reads this lane's log, so the P2 count travels with the result (UNI-4315).
        return "published", (f"receipt published after {REVIEW_LANE} PASS ({kind})"
                             + "".join(f"; {line}: {report}" for line in gate.open_warnings(verdict)[:1]))
    except subprocess.TimeoutExpired as exc:
        return "failed", f"timed out: {' '.join(map(str, exc.cmd))[:120]}"
    except Exception as exc:  # a lane failure must be reported, never crash the shepherd
        return "failed", f"{type(exc).__name__}: {exc}"[:240]
    finally:
        log.close()
        if created:  # this run's own disposable checkout; the reviewer may have left files in it
            with git_lock(local):
                run(["git", "-C", local, "worktree", "remove", "--force", str(wt)])
                run(["git", "-C", local, "branch", "-D", local_branch])


def check_diff() -> int:
    """The receipt's bound test: this worktree's diff is still an allowlisted pin-only bump,
    and every changed workflow still parses as YAML."""
    root = Path(git(".", "rev-parse", "--show-toplevel").strip())
    base = git(root, "merge-base", "HEAD", "origin/main").strip()
    files = diff_files(root, base, git(root, "rev-parse", "HEAD").strip())
    kind, why = classify(files)
    if kind is None:
        print(f"BOT_DIFF_REFUSED {why}")
        return 1
    if kind == "actions":
        import yaml
        for p, (_, text) in files.items():
            try:
                yaml.safe_load(text)
            except yaml.YAMLError as exc:
                print(f"BOT_DIFF_REFUSED {p} does not parse: {exc}")
                return 1
    print(f"BOT_DIFF_OK {kind}: {why}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    for flag in ("--repo", "--local", "--head", "--branch", "--title"):
        r.add_argument(flag, required=True)
    r.add_argument("--pr", type=int, required=True)
    r.add_argument("--dry-run", action="store_true")
    sub.add_parser("check-diff")
    a = ap.parse_args()
    if a.cmd == "check-diff":
        return check_diff()
    result, reason = attempt(a.repo, a.local, a.pr, a.head, a.branch, a.title, a.dry_run)
    print(f"BOT_RECEIPT {result}: {reason}")
    return 0 if result in (*FINAL_RESULTS, "skipped", "done-before") else 1


if __name__ == "__main__":
    sys.exit(main())
