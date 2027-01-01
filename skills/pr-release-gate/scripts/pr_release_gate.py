#!/usr/bin/env python3
"""Exact-SHA pre-push/PR receipt and Claude PreToolUse interlock."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import importlib.util
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = 1
MAX_AGE = timedelta(hours=24)
STATE_DIR = Path.home() / ".local" / "state" / "pr-release-gate"
CI_MIRROR = Path(__file__).resolve().parent / "ci_mirror.py"
# gh pr ready is refused unless GitHub's own checks for the PR head are all in this set.
REMOTE_OK = {"SUCCESS", "SKIPPED", "NEUTRAL"}
KEY_PATH = STATE_DIR / "attestation.key"
# Beside this skill, not under ~/.claude: run from a release copy (release_copy.py, UNI-3944),
# the gate must load the engineering gate of the same commit, never the live checkout's.
ENGINEERING_GATE = (
    Path(__file__).resolve().parents[2] / "engineering-requirements"
    / "scripts" / "engineering_gate.py"
)
# The schema-1 coverage field. Kept because schema-1 reports still exist and
# accept_verdict.py still reads them; NOT used to admit a PASS any more, and the
# reason is the whole point of REVIEW_SCHEMA 2 below.
REQUIRED_DIMENSIONS = {
    "architecture", "correctness", "security", "tests", "error-handling",
    "duplication", "conventions",
}

# WHY A SECOND REVIEW SCHEMA (2026-08-13)
#
# Schema 1 defined PASS as an ABSENCE: "zero unresolved P0/P1". Nothing in it
# distinguished a reviewer that read the whole diff and found nothing from one
# that read a tenth of it and found nothing, and `reviewed_dimensions` — the
# field meant to carry coverage — was validated against a CONSTANT, so a
# reviewer discharged it by copying seven strings out of the schema example.
#
# Measured, on one branch (feature/spm-software-factory, 13 rounds, 0 PASS):
# five consecutive rounds declared byte-identical `reviewed_dimensions` while
# returning 3, 2, 1, 11 and 11 blocking findings. The rounds that returned 1-3
# were not cleaner heads; they were narrower reads, and the report could not
# say so. A bar that a fraction-of-the-surface read satisfies is not a bar.
#
# Schema 2 replaces the constant with two things a reviewer cannot satisfy by
# copying: a per-item checklist where every item carries the evidence that
# discharged it, and a coverage ledger checked against the real changed-file
# set computed HERE, from git, not from the report. PASS now means "every
# obligation below was answered, with evidence" AND "no unresolved P0/P1",
# instead of the second clause alone.
#
# Schema 1 is still readable for a FAIL — a drain loop in flight anywhere in
# the estate keeps working, because findings are the payload of a FAIL and they
# do not depend on this. Only a PASS, the verdict that releases code, requires
# schema 2.
REVIEW_SCHEMA = 2

# Eight obligations. Each names what DISCHARGES it, because "reviewed for X" is
# the claim schema 1 could not check. Deliberately finite: eight falsifiable
# items beat fifteen aspirational ones.
REVIEW_CHECKLIST = {
    "coverage-ledger":
        "Every file in the two-dot diff appears in `coverage`, each not-reviewed "
        "entry carrying a reason.",
    "plan-conformance":
        "The diff implements what was approved, not something adjacent to it.",
    "weakened-checks":
        "Searched for removed assertions, added skips, silenced linters, tests "
        "that assert nothing, and swallowed errors. Name the search.",
    "mutation-control":
        "Every test claiming to prevent X was DEMONSTRATED failing under a mutant "
        "reintroducing X, and the source restored byte-identical.",
    "guard-falsification":
        "For each guard or allow-list, the bad input was PLANTED AND RUN. Reading "
        "the regex does not discharge this.",
    "clean-environment-suite":
        "Suites run once, exactly as CI invokes them, through "
        "`scripts/clean_env.py -- <cmd>` (no shell; UNI-3754). Record the counts.",
    "blast-radius":
        "Direct callers of every changed function or contract were examined.",
    "outbound-actions":
        "Nothing in the diff creates an account, sends a message, publishes, "
        "purchases, or pushes.",
}
CHECKLIST_VERDICTS = {"PASS", "N/A"}

# Lessons K-E (17/11/2026): a Codex run that died mid-review left a draft reading verdict
# PASS with every item N/A ("Review in progress"), and this gate would have signed it. These
# five items need only the diff, so a finished review answers them. In 271 finished PASS
# reports surveyed that day, none answered the coverage ledger N/A and none answered more than
# one of the other four N/A; the two dead-run drafts on disk answered all five N/A.
# independent_review.DESK_CHECKLIST_ITEMS mirrors this; tests/unfinished_cases.py runs one
# case table against both.
DESK_CHECKLIST_ITEMS = ("coverage-ledger", "plan-conformance", "weakened-checks",
                        "blast-radius", "outbound-actions")


def unfinished_checklist_problem(verdicts: dict[str, str]) -> str | None:
    """Why a PASS checklist reads as a review that did not finish, or None."""
    if verdicts.get("coverage-ledger") == "N/A":
        return ("checklist item 'coverage-ledger' is N/A on a PASS: the review did not finish. "
                "The ledger needs only the diff, so a finished review always answers it.")
    skipped = sorted(i for i in DESK_CHECKLIST_ITEMS if verdicts.get(i) == "N/A")
    if len(skipped) > 1:
        return (f"checklist items {skipped} are N/A on a PASS: the review did not finish. "
                "They need only the diff; a finished review leaves at most one of them N/A, "
                "with a specific reason.")
    return None

# RA-7876: a mutation-control PASS used to be discharged by any prose. It now carries one
# record per mutant, so "planted, failed under it, passed once restored" is a set of fields
# a validator can refuse rather than a sentence it cannot. The record is still self-reported;
# what this buys is a concrete, re-runnable command and exit codes instead of an adjective.
# independent_review._check_schema2_pass mirrors this rule, and tests/mutant_cases.py runs
# one case table against both so they cannot drift.
MUTANT_TEXT_FIELDS = ("file", "planted", "test_command")
# Lanes with no shell (independent_review.py: "You have NO shell, NO repo and NO tools").
# A mutant record from one of them cannot describe a run that happened.
# "ollama" is not a lane any more (deleted 21/10/2026). It stays here for one narrow
# job: a mutation-control PASS carrying a `mutants` record from a reviewer named
# ollama* is refused. Nothing else about such a report is refused here, and this
# tuple never selects a lane.
REASONING_ONLY_LANES = ("gemini", "openrouter", "ollama")
MIN_FREE_ENV = "PR_RELEASE_GATE_MIN_FREE_GB"
# Not measured yet: on 02/10/2026 runs died having STARTED at 13 GB free, so the default
# must sit above that. Every ledger line records free GB at the start and end of an issue,
# which is the measurement this number should eventually be replaced with.
DEFAULT_MIN_FREE_GB = 20.0
GIT_PUSH = re.compile(r"\bgit\b(?:(?![;&|]).)*?\bpush\b")
GIT_INVOCATION = re.compile(r"\bgit\b")
# The `pr` noun as gh reads it. `\bpr\b` alone also matched the `pr` in a file name such as
# `pr-checks.yml` or `pr.yml` (a hyphen or dot is a word boundary), so the hook refused
# `gh workflow run pr-checks.yml` as an unknown `gh pr` action (RA-7894). A `pr` followed by
# a hyphen, dot or slash (`pr-checks.yml`, `pr.yml`, `./pr/out`) is never the word gh
# dispatches on. Every pattern below uses this one owner.
PR_WORD = r"\bpr(?![\w./-])"
GH_PR_ANY = re.compile(rf"\bgh\b(?:(?![;&|]).)*?{PR_WORD}")
GH_PR_RELEASE = re.compile(
    rf"\bgh\b(?:(?![;&|]).)*?{PR_WORD}(?:(?![;&|]).)*?\b(?:create|ready|merge)\b"
)
NONRELEASE_ACTIONS = {"view", "list", "checks", "diff", "status", "comment", "close", "reopen", "review", "edit", "lock", "unlock"}
RELEASE_ACTIONS = {"create", "ready", "merge"}
# Refused for every agent whatever the receipt says (founder ruling 24/11/2026, R2).
AGENT_FORBIDDEN_ACTIONS = {"ready", "merge"}
# `gh pr update-branch` makes GitHub merge main into the PR branch. It publishes no local
# code, but it moves the PR head off the receipted commit, so it is gated rather than
# allowed: the receipted head must be the PR head, and `resign-after-update` decides whether
# the receipt may follow the merge commit (12/11/2026, RestoreAssist#2543 stranded BEHIND).
UPDATE_ACTIONS = {"update-branch"}
# --- branch-deletion exemption -------------------------------------------------------------
# Refs a delete must never be waved through for, even with an explicit `--delete`. Deleting a
# trunk is not cleanup, and `HEAD` resolves to whatever is checked out.
DELETION_PROTECTED_REFS = {"main", "master", "develop", "trunk", "release", "HEAD"}
# Flags that make a `--delete` push act on refs the command never names, so the static read can
# no longer say the push publishes nothing.
DELETION_DISQUALIFYING_FLAGS = {
    "--mirror", "--all", "--tags", "--follow-tags", "--prune", "--force", "-f",
    "--force-with-lease", "--porcelain-force", "--set-upstream", "-u",
}
# Flags of `git push` that consume the FOLLOWING token as their value. While one is present no
# other token's meaning can be read by membership, because git may be treating it as an argument
# rather than as a flag: `git push -o --delete origin feature/x` publishes at rc=0 (demonstrated
# against a real remote 2026-08-09) precisely because `--delete` is the value of `--push-option`
# there, not a request to delete anything. Refused outright rather than parsed positionally --
# reproducing git's option grammar is the losing move this file keeps relearning.
#
# `--recurse-submodules` and `--signed` are here on an independent review's finding
# (2026-08-09, head 17f1f1a). They validate their value against an enum, so
# `git push --recurse-submodules --delete origin feature` aborts with "bad
# recurse-submodules argument: --delete" rather than publishing -- verified by running it
# against a real remote, remote heads unchanged. But git DID swallow `--delete` as the
# value, so the guard's read of that command was wrong and only git's own enum check stood
# between it and a waived receipt. Membership here does not depend on whether a particular
# flag happens to reject a particular value. Widening this set can only ever narrow the
# exemption, so the bar for adding a flag is "it consumes the next token", nothing more.
DELETION_VALUE_FLAGS = {
    "-o", "--push-option", "--repo", "--receive-pack", "--exec",
    "--recurse-submodules", "--signed",
}
NO_VERIFY = re.compile(r"--no-verify\b")
FORCE = re.compile(r"(?:--force(?:-with-lease)?|-f\b)")
PUSH_INTENT = re.compile(r"\bpush\b")
SHELL_SUBSTITUTION = re.compile(r"(?:\$\(|<\(|>\(|`)")
CD_COMMAND = re.compile(r"\bcd\s+(?:\"([^\"]+)\"|'([^']+)'|([^\s;&|]+))\s*(?:&&|;)")
GIT_CWD = re.compile(r"\bgit\s+-C\s+(?:\"([^\"]+)\"|'([^']+)'|([^\s;&|]+))")
GH_EXPLICIT_REPO = re.compile(
    r"\bgh\b(?:(?![;&|]).)*?(?:--repo(?:=|\s+)|-R(?:=|\s*)?)\S+"
)
GH_REPO_ASSIGN = re.compile(
    r"(?:^|[\s;&|])(?:env\s+)?GH_REPO=(?:\"[^\"]+\"|'[^']+'|[^\s;&|]+)"
)
# File-descriptor redirections (`2>&1`, `>&2`, `&>log`, `2>&-`) contain `&`, which shlex's
# punctuation_chars treats as a command separator. Left alone they split a single command into
# multiple segments and every release check below then misreads it as a compound command.
# Stripped before lexing; this can only ever remove characters, so a real `&&`/`&` separator
# survives and the gate still fails closed.
FD_REDIRECT = re.compile(r"\d*[<>]&(?:\d+-?|-)|&>>?")
GIT_TARGET_OVERRIDE = re.compile(
    r"(?:^|[\s;&|])(?:env\s+)?(?:GIT_DIR|GIT_WORK_TREE)=(?:\"[^\"]+\"|'[^']+'|[^\s;&|]+)"
    r"|\bgit\b(?:(?![;&|]).)*?--(?:git-dir|work-tree)(?:=|\s+)\S+"
)


def run_git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=False
    )
    if result.returncode:
        raise RuntimeError(
            f"{shlex.join(['git', *args])} failed (exit {result.returncode}), "
            f"stderr: {result.stderr.strip() or '<empty>'}")
    return result.stdout.strip()


def repo_state(cwd: Path | None = None) -> tuple[Path, str, str]:
    """Return (root, head, base) where base is the MERGE-BASE, not origin/main's tip.

    WHY THIS CHANGED. `base` was `git rev-parse origin/main`, and verify_receipt
    requires `receipt["base_sha"] == base`. So ANY merge to main invalidated EVERY
    outstanding receipt on EVERY branch on EVERY machine in the estate. Observed
    2026-08-31: a five-commit branch of estate-sync security fixes could not be
    pushed because an unrelated PR had merged to main minutes earlier. Across four
    surfaces a receipt's lifetime was however long it took someone else to merge.

    THE TIP WAS BUYING NOTHING. Every consumer of `base` already derives the merge
    base itself before diffing -- has_content_delta (line ~183), changed_files
    (~403), and the requirements check (~537) each call
    `git merge-base base head` first. So the reviewed diff is IDENTICAL whether
    `base` holds the tip or the merge base. The tip only ever affected the equality
    check in verify_receipt, i.e. it only ever caused invalidation. It added no
    review coverage in exchange.

    Storing the merge base keeps every property that matters:
      - the diff each consumer computes is bit-identical to before;
      - a REBASE still invalidates the receipt, because the merge base moves;
      - a NEW COMMIT still invalidates it, via head_sha;
      - and it stops being invalidated by other people's merges, which the reviewer
        never examined and which the tests do not exercise.

    It is also more correct in one place. has_content_delta compares
    `tree_entry(root, base, path)` against head. With the tip, a file that main and
    this branch changed IDENTICALLY compared equal, and the branch read as having no
    content delta. Against the merge base it correctly reads as changed.

    WHAT IS DELIBERATELY NOT COVERED: this does not assert the branch is current with
    main. It never did -- re-issuing after a merge re-ran the tests against the same
    worktree, not against a merged tree, so the old binding produced churn rather
    than assurance. "Is this branch behind main" is a merge-time question and belongs
    to the PR's own checks, which evaluate the real merge commit.
    """
    root = Path(run_git("rev-parse", "--show-toplevel", cwd=cwd)).resolve()
    head = run_git("rev-parse", "HEAD", cwd=root)
    # Fall back to the tip when there is no common ancestor (an orphan branch, or a
    # fresh clone whose origin/main is unrelated). Failing closed here would block a
    # push for a topology the gate has no opinion about.
    try:
        base = run_git("merge-base", "HEAD", "origin/main", cwd=root)
    except Exception:
        try:
            base = run_git("rev-parse", "--verify", "origin/main", cwd=root)
        except RuntimeError as exc:
            raise RuntimeError(
                f"origin/main is missing from this clone. {exc}. Run git fetch origin "
                "+refs/heads/main:refs/remotes/origin/main. If the clone is shallow, set "
                "fetch-depth: 0 or run git fetch --unshallow.") from exc
    return root, head, base


def receipt_path(root: Path) -> Path:
    path = Path(run_git("rev-parse", "--git-path", "pr-release-gate.json", cwd=root))
    return path.resolve() if path.is_absolute() else (root / path).resolve()


def clean(root: Path) -> bool:
    return not run_git("status", "--porcelain", cwd=root)


DIRTY_SHOWN = 20


def dirty_paths(root: Path) -> str:
    """The rows clean() refuses on, status columns intact, untracked directories expanded."""
    def status(*extra: str) -> str:
        # Not run_git: its strip() moves an unstaged mark into the staged column.
        return subprocess.run(["git", "status", "--porcelain", *extra], cwd=root, text=True,
                              encoding="utf-8", errors="replace",
                              capture_output=True, check=False).stdout.rstrip()
    text = status()
    if re.search(r"^\?\? ", text, re.M):
        text = status("--untracked-files=all") or text  # a failed second read keeps the first
    rows = text.split("\n")
    more = len(rows) - DIRTY_SHOWN  # an untracked dependency folder can hold thousands of files
    return "\n".join(rows[:DIRTY_SHOWN] + ([f"... and {more} more"] if more > 0 else []))


def tree_entry(root: Path, ref: str, path: str) -> str:
    return run_git("ls-tree", ref, "--", path, cwd=root)


def merge_base_of(root: Path, base: str, head: str) -> str:
    try:
        return run_git("merge-base", base, head, cwd=root)
    except RuntimeError as exc:
        raise RuntimeError(
            f"merge-base could not be computed for origin/main and HEAD. {exc}. "
            "This is usually a shallow clone. Set fetch-depth: 0 or run git fetch --unshallow. "
            "With full history, check origin/main for unrelated history after a force-push."
        ) from exc


def has_content_delta(root: Path, base: str, head: str) -> bool:
    return any(tree_entry(root, base, path) != tree_entry(root, head, path)
               for path in changed_files(root, base, head))


def check_candidate(root: Path, base: str, head: str) -> None:
    """Refuse a dirty worktree or a candidate with no content, naming each cause that is true."""
    problems = []
    if not clean(root):
        problems.append("dirty worktree: commit or move these changes before retrying:\n"
                        + dirty_paths(root))
    try:
        if not has_content_delta(root, base, head):
            problems.append(
                f"empty effective content delta: no candidate paths differ between base {base} "
                f"and HEAD {head}. Check the branch and commit a change before retrying.")
    except (RuntimeError, ValueError) as exc:  # ValueError: a path that is not UTF-8 (repo_paths)
        if not problems:
            raise
        problems.append(str(exc))
    if problems:
        raise ValueError("\n".join(problems))


def is_release_command(command: str) -> bool:
    return bool(GIT_PUSH.search(command) or GH_PR_RELEASE.search(command))


# Raw-text segment split, used only by the obfuscation checks. It deliberately
# does NOT use shell_segments(): shlex chokes on the very substitution syntax we
# are trying to detect, and its lex-failure path returns [], which would read as
# "nothing to see here" on exactly the input that matters most.
RAW_SEGMENT_SPLIT = re.compile(r"(?:\|\||&&|[;&|\n\r])")
GIT_OR_GH = re.compile(r"\b(?:git|gh)\b")
# Release intent in raw text. Broader than GIT_PUSH on purpose: it fires on the
# bare word, so a push buried in a long script still trips the multiline refusal.
RELEASE_INTENT = re.compile(rf"\bpush\b|\bgh\b(?:(?![;&|]).)*?{PR_WORD}")
# git flags that consume the following token, so the subcommand scan skips both.
GIT_VALUE_FLAGS = {"-C", "--git-dir", "--work-tree", "-c", "--namespace", "--exec-path"}


# --- inert text -------------------------------------------------------------------------
# The obfuscation checks below scan raw command text, so a note that merely MENTIONS push
# (a commit-message heredoc, `echo 'push later'`, `sed -i '' 's/$(security ...)/'`) used to
# be refused like a real push. inert_text_removed() blanks text the shell only ever treats
# as data. It is deliberately narrow and returns the command with only the proven-data
# heredocs removed (so the strict checks see everything else) whenever it cannot prove the
# single-quoted text is data:
#   * heredoc bodies only for a cat/tee data heredoc (see _data_heredoc) and the
#     `git commit|tag ... "$(cat <<'EOF' ... EOF )"` idiom; `bash <<'EOF'`, `cat <<EOF | sh`
#     and python/node heredocs execute their body and stay visible;
#   * single-quoted strings only, never double-quoted ones (those expand `$(`);
#   * no single-quote stripping when an interpreter/eval word, a command-position string,
#     `-c`, a git alias, a command-position variable, a remaining substitution or an
#     unterminated quote is present.
# This only feeds the multiline and substitution checks; is_push_invocation and every other
# check still read the raw command.
#
# A DATA HEREDOC IS RECOGNISED BY ITS STRUCTURE, NOT BY A LINE SHAPE (grill 18, 07/11/2026).
# The 30/10 fix matched one whole-line shape, `^cat [plain-path] <<'EOF'`. A note written as
# `G="C:/a b/n.md"; cat >> "$G" <<'EOF'` fell outside it twice over (an assignment before
# `cat`, a quoted target), so its body stayed visible and prose quoting `gh` beside `$(` was
# refused as a hidden release. Listing more shapes would repeat the defect. The rule now
# states WHY a body is data: the delimiter is quoted (the shell expands nothing in it), the
# command receiving it is cat or tee (neither executes its input), and every other word of
# that command and of the rest of the line is a file name or redirection that cannot run
# anything (no substitution, no pipe, no separator). Text before that command on the same
# line stays visible to every check. The independent review of 34a601ae added three limits:
# no trailing backslash (the next line could pipe the body into a shell), no target under
# .git (git runs hooks from there), and every other segment of the command must pass
# _safe_surroundings, an allow-list, so nothing can rebind `cat` or `tee` first.
# The same review removed a "mention only" rule that let `echo "$(g''it push)"` through.
_HEREDOC_OP = re.compile(r"""<<(?P<dash>-?)\s*(?P<q>['"])(?P<d>\w+)(?P=q)""")
_HEREDOC_DATA_OWNERS = {"cat", "tee"}
# A word that only names a file or a redirection: plain characters, $NAME / ${NAME}, a
# single-quoted string, or a double-quoted string holding no `$(` or backtick.
_FILE_WORD = re.compile(
    r"""(?:>>?|[\w./~+:@%=,\\-]+|\$\w+|\$\{\w+\}|'[^']*'|"(?:[^"\\`$]|\\.|\$(?![(]))*")+""")


def _only_file_words(text: str) -> bool:
    return all(_FILE_WORD.fullmatch(word) for word in _quoted_words(text))


def _quoted_words(text: str) -> list[str]:
    """Split on spaces outside quotes, keeping the quotes. Unbalanced quotes -> one bad word."""
    words, buf, quote = [], "", None
    for ch in text:
        if quote:
            buf += ch
            quote = None if ch == quote else quote
        elif ch in "'\"":
            buf, quote = buf + ch, ch
        elif ch in " \t":
            if buf:
                words.append(buf)
            buf = ""
        else:
            buf += ch
    if buf or quote:
        words.append(buf + ("\0" if quote else ""))
    return words


def _data_heredoc(line: str) -> dict | None:
    """{'dash', 'd'} when this line opens a heredoc whose body is pure data, else None."""
    op = _HEREDOC_OP.search(line)
    if not op or _HEREDOC_OP.search(line, op.end()):
        return None
    # An open quote before `<<` means the `<<` is inside a string, there is no heredoc, and
    # a `$(...)` on the following lines would run. Unbalanced -> not data.
    if any("\0" in w for w in _quoted_words(line[:op.start()])):
        return None
    # A trailing backslash continues the line, so whatever the next line pipes into would
    # receive the body (review of 34a601ae: `cat <<'EOF' \` then `| bash`).
    if line.rstrip().endswith("\\"):
        return None
    owner = RAW_SEGMENT_SPLIT.split(line[:op.start()])[-1]
    words = _quoted_words(owner)
    if not words or words[0] not in _HEREDOC_DATA_OWNERS:
        return None
    if not _only_file_words(" ".join(words[1:])) or not _only_file_words(line[op.end():]):
        return None
    # A file under .git can be executed by git itself (hooks), so it is not a note.
    targets = words[1:] + _quoted_words(line[op.end():])
    if any(_GIT_DIR_PATH.search(re.sub(r"['\"\\]", "", w)) for w in targets):
        return None
    if not _documentation_destinations(targets, line[:op.start()]):
        return None
    return {"dash": op["dash"], "d": op["d"]}


# THE CLASS FIX FOR KIND B (Codex review of 1a5eb783, fourth instance; global 3-attempt rule).
# Rounds 1, 2, 5 and 6 each found another place a written file is later run from: a .git hook, a
# same-call runner, a symlinked hook, a new ~/.gitconfig whose fsmonitor runs on `git status`.
# Shell rc files, Makefiles and package.json scripts are the same kind. A list of runnable places
# is never complete, so the rule is an allow-list of DESTINATIONS instead: a heredoc body is data
# only when every file the command writes or reads has a documentation suffix that no tool runs,
# or it goes to stdout. Literal assignments earlier on the line are expanded first; any other
# variable means the destination is unknown, so the body stays visible. The name and on-disk rules
# (_targets_inert) remain as further layers.
_DOCUMENTATION_SUFFIXES = (".md", ".markdown", ".txt", ".log", ".rst", ".adoc", ".csv")


# ONE READER FOR "WHAT FILE DOES THIS WORD NAME" (security review threads on #185). Two copies
# substituted text and then judged the result, which is not what the shell does: an unquoted
# variable splits and globs (`g='a.md .git/config b.md'; tee $g`), `tee g=a.md` is a file and not
# an assignment, and an assignment that is repeated, conditional or in a background job has no one
# value. So a variable counts only when a segment of nothing but assignments sets it exactly once,
# and only inside a wholly double-quoted word. $HOME alone may stay unquoted. Anything else is an
# unknown destination, and an unknown destination is never data.
_VARIABLE_REFERENCE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
_REDIRECT_PREFIX = re.compile(r"^\d*>>?")


_SEGMENT_WITH_OPERATOR = re.compile(f"({RAW_SEGMENT_SPLIT.pattern})")


def _segments_binding(text: str):
    """Yield (segment, binds): binds is False when an assignment there may not set the name in
    this shell. After `&&` or `||` it may not run; before `&` or `|` it runs in a subshell. The
    name then keeps whatever value it inherited, which this gate cannot read."""
    parts = _SEGMENT_WITH_OPERATOR.split(text)
    operators = parts[1::2]
    for index, segment in enumerate(parts[0::2]):
        before = operators[index - 1] if index else None
        after = operators[index] if index < len(operators) else None
        yield segment, before in (None, ";", "\n", "\r") and after not in ("&", "|")


def _record_assignments(words: list[str], values: dict[str, str | None], binds: bool = True) -> bool:
    """Record a segment made only of literal assignments. A second assignment, or one that may
    not bind (see _segments_binding), poisons the name."""
    if not words or not all(_LITERAL_ASSIGNMENT.fullmatch(word) for word in words):
        return False
    for word in words:
        name, raw = word.split("=", 1)
        values[name] = None if name in values or not binds else re.sub(r"^['\"]|['\"]$", "", raw)
    return True


def _resolved_word(word: str, values: dict[str, str | None]) -> str | None:
    """The literal text of a word as the shell reads it, or None when that cannot be proven."""
    body = _REDIRECT_PREFIX.sub("", word)
    quoted = len(body) >= 2 and body[0] == body[-1] == '"' and '"' not in body[1:-1]
    unknown = False

    def expand(match: re.Match) -> str:
        nonlocal unknown
        name = match[1] or match[2]
        if name == "HOME" and name not in values:
            return match[0]
        if values.get(name) is None or not quoted:
            unknown = True
            return ""
        return values[name]

    path = _VARIABLE_REFERENCE.sub(expand, body)
    if unknown or "$" in _SAFE_VARIABLE.sub("", path) or "`" in path:
        return None
    return re.sub(r"^['\"]|['\"]$", "", path)


def _documentation_destinations(targets: list[str], prefix: str) -> bool:
    values: dict[str, str | None] = {}
    for segment, binds in _segments_binding(prefix):
        _record_assignments(_quoted_words(segment), values, binds)
    for word in targets:
        if not _REDIRECT_PREFIX.sub("", word) or word == "-" or (word.startswith("-") and "$" not in word):
            continue  # an operator on its own, stdin, or a literal flag such as tee -a
        path = _resolved_word(word, values)
        if path is None or not path.lower().endswith(_DOCUMENTATION_SUFFIXES):
            return False
    return True


_GIT_DIR_PATH = re.compile(r"(?:^|[/\\])\.git(?:[/\\]|$)")
# What may surround a data heredoc in the same command: only segments led by a command that
# cannot change how this shell resolves `cat` or `tee` (one list: _DATA_COMMANDS below), or a
# literal assignment that does not touch PATH. An allow-list, so `hash -p`, `alias`, `enable`,
# a function definition, `source`, `eval`, `{ ...; }` or a pipe into `bash` all fail it without
# being named (review of 34a601ae found `hash -p` missing from the old deny pattern).
_LITERAL_ASSIGNMENT = re.compile(
    r"""(?P<n>[A-Za-z_]\w*)=(?:'[^']*'|"(?:[^"\\`$]|\\.)*"|[^\s;&|<>()`$'"]*)""")


# A DATA HEREDOC MUST LAND IN A FILE GIT CANNOT RUN (Codex review of 3d796c71, P1). The .git
# check above read the target as written, so `G=.git/hooks/pre-commit; cat > "$G"`, `cd .git/hooks
# && cat > pre-commit`, a later `mv n .git/hooks/pre-commit` and a hook file under a custom
# core.hooksPath all wrote a push into a hook. One rule for the kind, over EVERY word left around
# the heredoc once the bodies are gone: after literal assignments on the same command are
# expanded, the word is literal (no `$` except $HOME), names nothing under .git, and its file
# name is not a git hook. Over-blocking a note that mentions a hook name is the accepted cost.
_GIT_HOOK_NAMES = frozenset({
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit",
    "prepare-commit-msg", "commit-msg", "post-commit", "pre-rebase", "post-checkout",
    "post-merge", "pre-push", "pre-receive", "update", "proc-receive", "post-receive",
    "post-update", "reference-transaction", "push-to-checkout", "pre-auto-gc", "post-rewrite",
    "sendemail-validate", "fsmonitor-watchman", "p4-changelist", "p4-prepare-changelist",
    "p4-post-changelist", "p4-pre-submit", "post-index-change"})
_SAFE_VARIABLE = re.compile(r"\$(?:HOME\b|\{HOME\})")


# THE ON-DISK INVARIANT (Codex review of 442d6ae4, P1: `note` was a symlink to an executable
# hook). Names cannot say what a write lands on; the disk can. Git runs only a file that is
# already executable, and a `>` / `>>` / tee redirect never creates one: it can only rewrite one
# that exists. So no word around the heredoc may resolve, from the hook's cwd or a literal cd
# target, to an existing symlink or executable file. _HOOK_CWD is set once, by the hook, from
# the payload, so every pass over the same command reads the same directory.
_HOOK_CWD: str | None = None


def _git_could_run(real: str) -> bool:
    """True when git could run this existing file as a hook, on any platform (kind K8).

    Post-merge Codex review of cdd35fa3: `os.access(real, os.X_OK)` is True for every existing
    file on Windows, so a note appended to an existing README.md was refused on the PC while
    Linux CI passed. ONE platform-neutral answer instead: execute bits from stat (Windows maps
    them from the extension), a `#!` first line (how Git for Windows decides a hook runs), or
    a second name for the same file (a hard link may be a hook under another name).
    """
    st = os.stat(real)
    if st.st_mode & 0o111 or st.st_nlink > 1:
        return True
    with open(real, "rb") as handle:
        return handle.read(2) == b"#!"


def _lands_on_runnable(path_word: str, bases: list[str]) -> bool:
    path = os.path.expanduser(path_word.replace("${HOME}", "~").replace("$HOME", "~"))
    for base in bases:
        candidate = os.path.join(base, path)
        try:
            real = os.path.realpath(candidate)
            # A link to a file, a dangling link, a file git could run, or anything that resolves
            # under .git. A link to a directory (macOS /tmp -> /private/tmp) is not itself a risk;
            # what it leads to is judged by the same rules through realpath.
            if (os.path.islink(candidate) and not os.path.isdir(real)) \
                    or (os.path.isfile(real) and _git_could_run(real)) \
                    or (os.path.lexists(candidate) and _GIT_DIR_PATH.search(real.replace("\\", "/"))):
                return True
        except (OSError, ValueError):
            return True
    return False


def _targets_inert(reduced: str) -> bool:
    values: dict[str, str | None] = {}
    root = _HOOK_CWD or os.getcwd()
    bases = [root]
    for segment, binds in _segments_binding(reduced):
        words = _quoted_words(segment)
        if _record_assignments(words, values, binds):
            continue
        for index, word in enumerate(words):
            # `>note` and `2>>note` are one word: the target is what follows the operator.
            unquoted = _resolved_word(word, values)
            if unquoted is None:
                return False
            plain = re.sub(r"['\"\\]", "", unquoted)
            if _GIT_DIR_PATH.search(plain) or re.split(r"[\\/]", plain)[-1] in _GIT_HOOK_NAMES:
                return False
            if index > 0 and words[index - 1] in ("cd", "pushd"):
                bases.append(os.path.join(root, os.path.expanduser(unquoted)))
            # The command word itself is found on PATH, not in this directory, unless it has a /.
            if (index > 0 or "/" in unquoted) and unquoted not in (">", ">>") \
                    and _lands_on_runnable(unquoted, bases):
                return False
    return True


def _path_has_relative() -> bool:
    return any(not entry or not os.path.isabs(entry)
               for entry in os.environ.get("PATH", "").split(os.pathsep))


def _safe_surroundings(reduced: str) -> bool:
    if not _targets_inert(reduced):
        return False
    # Only what runs BEFORE the heredoc command can change what `cat` or `tee` resolves to
    # (`hash -p`, review of 34a601ae; `printf -v PATH`, Codex review of 41950d70). Rather than
    # list such commands, nothing but literal assignments and cd/pushd may run before it; the
    # allow-list below applies only to commands after it.
    heredoc_seen = False
    for segment in RAW_SEGMENT_SPLIT.split(reduced):
        words = _quoted_words(segment)
        while words and (m := _LITERAL_ASSIGNMENT.fullmatch(words[0])):
            if "PATH" in m["n"].upper() or m["n"] in ("BASH_ENV", "ENV", "IFS"):
                return False
            words = words[1:]
        if _HEREDOC_OP.search(segment):
            heredoc_seen = True
        elif not heredoc_seen and words and (
                re.sub(r"['\"\\]", "", words[0]) not in ("cd", "pushd") or _path_has_relative()):
            return False  # with `.` or an empty entry on PATH, a cd changes what cat resolves to
        if not words:
            continue
        name = re.sub(r"['\"\\]", "", words[0])
        # sed runs a command only through `e`; _SED_EXECUTES is the one detector for that.
        if name == "sed" and not any(_SED_EXECUTES.search(re.sub(r"^['\"]|['\"]$", "", w))
                                     for w in words[1:]):
            continue
        if name not in _HEREDOC_SURROUNDINGS:
            return False
    return True
_COMMIT_HEREDOC = re.compile(
    r"""^(?P<pre>(?:\s*git\s+[^;&|`$()<>\n"']*&&)*\s*git\s+(?:-C\s+\S+\s+)?(?:commit|tag)\b"""
    r"""[^|;&`$()<>\n]*?)"\$\(\s*cat\s*<<(?P<dash>-?)\s*(?P<q>['"])(?P<d>\w+)(?P=q)\s*$""")
_INTERPRETER = re.compile(
    r"\b(?:eval|exec|source|sh|bash|zsh|dash|ksh|csh|tcsh|fish|python[\d.]*|node|nodejs|deno|bun|"
    r"perl|ruby|php|lua|awk|gawk|osascript|xargs|env|command|builtin|nohup|sudo|ssh|expect|"
    r"npx|npm|pnpm|yarn|make|find|parallel|timeout|tmux|swift|java|launchctl|crontab|claude|"
    r"codex)\b|\balias\.|(?:^|[\s;&|(])\.\s|(?:^|[;&|(\n])\s*\"?\$")
# A single-quoted string is code for many programs (trap, watch, ssh, sed's `e`, awk, ...), so
# it is blanked only when the command that owns it is known to treat it as data.
_DATA_COMMANDS = {
    "echo", "printf", "grep", "egrep", "fgrep", "rg", "cat", "head", "tail", "wc", "ls", "git",
    "gh", "sed", "jq", "cut", "sort", "uniq", "tr", "test", "[", "true", "false", "touch",
    "mkdir", "cp", "mv", "rm", "cd", "diff", "tee",
}
# What may run in the same tool call as a data heredoc: only commands with NO way to run a file
# (Codex reviews of 3d796c71 and d29ebe68, one kind: the body is written as a note, then something
# in the same call runs it). _DATA_COMMANDS minus every member that can execute a file through an
# option or config: git and gh (core.fsmonitor, core.pager, aliases, extensions), rg (--pre) and
# sort (GNU --compress-program). sed is allowed only with no `e` command or flag (_SED_EXECUTES). An allow-list, so a program not named
# here refuses without being thought of. The cost: a note and a git command in one call are
# refused; split them into two calls.
_HEREDOC_SURROUNDINGS = _DATA_COMMANDS - {"git", "gh", "sed", "rg", "sort"}
# sed runs text as a shell command with the `e` flag/command (s/x/y/e, 1e cmd).
_SED_EXECUTES = re.compile(r"/[0-9gIiMmpw]*e[0-9gIiMmpw]*$|(?:^|[;{\s])[0-9$,]*e(?:\s|$)")
# Functions and aliases defined earlier on the same line can turn `cat` or `date` into
# anything, so the heredoc/quote reasoning is void once the command redefines a name.
_REDEFINES = re.compile(r"(?:^|[\s;&|{(])[\w.:-]+\s*\(\s*\)|\bfunction\s+\w|\balias\b|\bshopt\b|\bbuiltin\b")
_COMMAND_POSITION_STRING = re.compile(r"(?:^|[;&|(\n])\s*''|\s-[A-Za-z]*c\s+''")


# git and gh are the release commands themselves. A quoted word at their command or subcommand
# position is part of WHAT is run (`gh 'pr' create`, `git 'push'`), not data, so a string after
# them is blanked only when the words before it, all plain and unquoted, already name a
# subcommand that cannot release. Anything else stays visible. (Second review of c9561429:
# blanking `'pr'` made the classifier see `gh  create` and ALLOW what the shell runs as `gh pr
# create`.) Quoted message bodies after `git commit -m` are still blanked.
_RELEASE_CAPABLE = {"git", "gh"}
_SAFE_GIT_SUBCOMMANDS = {
    "commit", "tag", "log", "status", "add", "diff", "show", "grep", "branch", "config", "notes",
    "stash", "checkout", "switch", "merge", "rebase", "fetch", "pull", "commit-tree", "blame",
    "describe", "rev-parse", "rm", "mv", "restore", "reset", "cherry-pick", "revert", "worktree",
}
_PLAIN_WORD = re.compile(r"[\w@%+=:,./~-]+")


def _plain_nonrelease_subcommand(command: str, words: list[str]) -> bool:
    """True when the plain words after `git`/`gh` already name a subcommand that cannot release."""
    rest = words[1:]
    if not all(_PLAIN_WORD.fullmatch(w) for w in rest):
        return False
    if command == "git":
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            if rest[i] in GIT_VALUE_FLAGS:
                i += 1
            i += 1
        return i < len(rest) and rest[i] in _SAFE_GIT_SUBCOMMANDS
    # gh: only `gh pr <non-release action>` and other noun groups that are not `pr`. A flag
    # before the noun (`gh -R x/y 'pr' merge`) may take a value, so the noun cannot be read.
    nouns = [w for w in rest if not w.startswith("-")]
    if not nouns or rest[0].startswith("-"):
        return False
    if nouns[0] != "pr":
        return nouns[0] != "alias"
    return len(nouns) > 1 and nouns[1] in NONRELEASE_ACTIONS


def _strip_single_quoted(text: str) -> str | None:
    """text with outside-quote single-quoted contents blanked; None if it can't be read safely."""
    out: list[str] = []
    i, n, in_dq = 0, len(text), False
    while i < n:
        c = text[i]
        if in_dq:
            if c == "\\":
                out.append(text[i:i + 2])
                i += 2
                continue
            if c == "`" or text.startswith("$(", i):
                return None
            in_dq = c != '"'
            out.append(c)
            i += 1
            continue
        if c == "\\":
            out.append(text[i:i + 2])
            i += 2
        elif c == "#" and (i == 0 or text[i - 1] in " \t\n;&|("):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append(text[i:j])
            i = j
        elif c == '"':
            in_dq = True
            out.append(c)
            i += 1
        elif c == "'" or text.startswith("$'", i):
            start, ansi = i, c == "$"
            i += 2 if ansi else 1
            while i < n and text[i] != "'":
                i += 2 if (ansi and text[i] == "\\") else 1
            if i >= n:
                return None
            i += 1
            before = text[start - 1] if start else " "
            after = text[i] if i < n else " "
            if before not in " \t\n;&|(" or after not in " \t\n;&|)":
                return None  # glued to a word: part of a larger word, not a string
            owner = re.split(r"[;&|(\n]", "".join(out))[-1].split()
            word = os.path.basename(owner[0].strip("\"")) if owner else ""
            if word not in _DATA_COMMANDS:
                return None
            if word in _RELEASE_CAPABLE and not _plain_nonrelease_subcommand(word, owner):
                return None
            if word == "sed" and _SED_EXECUTES.search(text[start + 1:i - 1]):
                return None
            out.append("''")
        else:
            out.append(c)
            i += 1
    return None if in_dq else "".join(out)


def _strip_data_heredocs(command: str) -> str:
    lines = command.split("\n")
    out: list[str] = []
    stripped_plain = False
    i = 0
    while i < len(lines):
        line = lines[i]
        before = "\n".join(out)
        plain = _data_heredoc(line)
        commit = None if plain else _COMMIT_HEREDOC.match(line)
        match = plain or commit
        if (
            match
            and not (out and out[-1].endswith("\\"))
            and _strip_single_quoted(before) is not None
            and (not commit or _strip_single_quoted(before + "\n" + match["pre"]) is not None)
        ):
            end = i + 1
            while end < len(lines) and (
                lines[end].lstrip("\t") if match["dash"] else lines[end]
            ) != match["d"]:
                end += 1
            closed = end < len(lines) and (not commit or (end + 1 < len(lines) and lines[end + 1].startswith(')"')))
            if closed:
                if commit:
                    out.append(match["pre"] + '"msg"' + lines[end + 1][2:])
                    i = end + 2
                else:
                    out.append(line)
                    i = end + 1
                    stripped_plain = True
                continue
        out.append(line)
        i += 1
    reduced = "\n".join(out)
    # cat/tee bodies are data only if nothing around them can rebind cat or tee.
    return command if stripped_plain and not _safe_surroundings(reduced) else reduced


def data_heredocs_removed(command: str) -> str:
    """The command with only proven-data heredoc bodies blanked; unchanged if names are redefined."""
    if _REDEFINES.search(command):
        return command
    reduced = _strip_data_heredocs(command)
    return command if _REDEFINES.search(reduced) else reduced


def inert_text_removed(command: str) -> str:
    if _REDEFINES.search(_strip_data_heredocs(command)):
        return command
    reduced = _strip_data_heredocs(command)
    stripped = _strip_single_quoted(reduced)
    if stripped is None or SHELL_SUBSTITUTION.search(stripped):
        return reduced
    if _INTERPRETER.search(re.sub(r"[\\'\"]", "", stripped)) or _COMMAND_POSITION_STRING.search(stripped):
        return reduced
    return stripped


def substitution_near_git(command: str) -> bool:
    """True when shell substitution sits in the same segment as git/gh.

    Substitution is banned around release commands because it can hide the verb
    itself: `git p$(echo u)sh` defeats every token-level check in this file. The
    ban used to trigger on GIT_INVOCATION -- the bare word "git" anywhere in the
    command -- so an unrelated `$(...)` elsewhere on the line killed `git status`,
    `git log` and `git commit`. Scoping it to the segment that actually contains
    git or gh keeps the evasion blocked and lets ordinary work through.
    """
    return any(
        GIT_OR_GH.search(segment) and SHELL_SUBSTITUTION.search(segment)
        for segment in RAW_SEGMENT_SPLIT.split(inert_text_removed(command))
    )


# A SUBSTITUTION BODY IS A COMMAND (independent review, 07/11/2026). substitution_near_git looks
# for the word git/gh in the raw text, so `echo "$(g''it push)"`, `$(g\it push)` and
# `` `g''it push` `` ran a push the hook never saw: the shell removes the quotes, the regex does
# not. On main six of eight such spellings were allowed. A list of spellings is never complete,
# so each body is decided by the same functions that decide a top-level command (shell
# dequoting, eval/sh -c expansion, aliases, gh api), never by a new pattern.
def _closing_paren(text: str, start: int) -> int:
    depth, i, n, quote = 1, start, len(text), ""
    while i < n:
        c = text[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n  # unclosed: the rest of the text is the body


# NAMED LIMIT K1 (07/11/2026, repeated-finding rule): this hook reads shell text, and no
# reader of shell text is the shell. Three review rounds found 14 spellings the shell runs and
# this reader did not see as a release; every fix found more. Round 2 on cd4450a2 found
# `echo $'x\''$(g''it push)` (an ANSI-C quote the scanner misreads), `bash <<<$'git push'`
# (a here-string) and PowerShell `iex 'git push'`. These are NOT patched one by one and are NOT
# tested for again. The checks that see the real action, whatever the spelling:
#   1. the git pre-push hook from this skill (runs inside git, after the shell is done);
#   2. GitHub's required nexus/release-receipt status on main, plus human merge only.
# This hook stays as an early, friendly refusal of the plain spellings, not as the lock.
# Recorded in hooks/control-register.json (pr_release_gate.named_limits).


def substitution_bodies(text: str) -> list[str]:
    """Every command run inside $(...), `...`, <(...) or >(...), nested ones included.

    Single-quoted text is skipped (`'$(git push)'` is a literal). Double-quoted text is not:
    the shell still runs "$(...)" inside double quotes.
    """
    bodies: list[str] = []
    i, n, in_dq = 0, len(text), False
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "'" and not in_dq:
            j = text.find("'", i + 1)
            if j < 0:
                break
            i = j + 1
            continue
        if c == '"':
            in_dq = not in_dq
            i += 1
            continue
        if c == "`":
            j = i + 1
            while j < n and text[j] != "`":
                j += 2 if text[j] == "\\" else 1
            body, i = text[i + 1:j], j + 1
        elif text.startswith("$(", i) or (not in_dq and text.startswith(("<(", ">("), i)):
            j = _closing_paren(text, i + 2)
            body, i = text[i + 2:j], j + 1
        else:
            i += 1
            continue
        bodies.append(body)
        bodies.extend(substitution_bodies(body))
    return bodies


def substitution_release_reason(body: str, cwd: str | None = None) -> str | None:
    """Why this substitution body is (or may be) a release, decided as a top-level command."""
    # `$()` and an empty backtick pair expand to nothing, so `g$()it` is `git`.
    body = data_heredocs_removed(re.sub(r"\$\(\s*\)|``", "", body))
    for view in (body, normalised_command(body)):
        reason = hidden_release_reason(view, cwd)
        if reason:
            return reason
        if is_push_invocation(view):
            return "it runs git push"
        if any(action not in NONRELEASE_ACTIONS for action in literal_gh_pr_actions(view)):
            return "it runs a gh pr action"
    return None


def _git_subcommand_index(tokens: list[str]) -> int | None:
    """Index of the git subcommand in a segment: first non-flag token after `git`."""
    try:
        index = tokens.index("git") + 1
    except ValueError:
        return None
    while index < len(tokens) and tokens[index].startswith("-"):
        flag = tokens[index].split("=", 1)[0]
        index += 2 if flag in GIT_VALUE_FLAGS and "=" not in tokens[index] else 1
    return index if index < len(tokens) else None


def git_subcommand(tokens: list[str]) -> str | None:
    """The git subcommand in a segment: first non-flag token after `git`."""
    index = _git_subcommand_index(tokens)
    return tokens[index] if index is not None else None


def _ansi_c_unquoted(command: str) -> str:
    """Rewrite $'...' (outside other quotes) as an ordinary quoted string with escapes decoded.

    shlex does not know ANSI-C quoting and reads `$'pr'` as the word `$pr`, so `gh $'pr' create`
    looked like no PR command at all.
    """
    out: list[str] = []
    i, n, quote = 0, len(command), ""
    while i < n:
        c = command[i]
        if quote:
            if c == "\\" and quote == '"':
                out.append(command[i:i + 2])
                i += 2
                continue
            quote = "" if c == quote else quote
            out.append(c)
            i += 1
        elif c == "\\":
            out.append(command[i:i + 2])
            i += 2
        elif command.startswith("$'", i):
            j = i + 2
            while j < n and command[j] != "'":
                j += 2 if command[j] == "\\" else 1
            if j >= n:
                out.append(command[i:])
                break
            body = command[i + 2:j]
            try:
                body = body.encode("latin-1", "backslashreplace").decode("unicode_escape")
            except Exception:
                pass
            out.append(shlex.quote(body))
            i = j + 1
        else:
            quote = c if c in "'\"" else ""
            out.append(c)
            i += 1
    return "".join(out)


def dequoted_text(command: str) -> str:
    """The command as the shell reads its words: quotes, escapes and ANSI-C strings resolved."""
    return " ".join(" ".join(tokens) for tokens in shell_segments(command))


def invokes(command: str, word: str) -> bool:
    """True when `word` is a word of the command, by raw text or after dequoting."""
    pattern = re.compile(rf"\b{word}\b")
    return bool(pattern.search(command) or pattern.search(dequoted_text(command)))


def shell_segments(command: str) -> list[list[str]]:
    try:
        lexer = shlex.shlex(FD_REDIRECT.sub(" ", _ansi_c_unquoted(command)), posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return []
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token and set(token).issubset(set(";&|")):
            if segments[-1]:
                segments.append([])
        else:
            segments[-1].append(token)
    return [segment for segment in segments if segment]


def is_draft_undo(command: str) -> bool:
    """True only for ONE plain `gh pr ready … --undo` and nothing else.

    Review round 23 on a7c30db: a raw-string search waived `gh pr ready 54 --undo && git
    push` (a chained push rode along) and `gh pr ready 54 # --undo` (bash strips the
    comment, so the PR is marked READY). So: one segment, no substitution or newline, the
    comment cut off the way bash would, and `--undo` a real token of that segment.
    """
    if any(c in command for c in "\n\r`") or "$(" in command or is_push_invocation(command):
        return False
    segments = shell_segments(command)
    if len(segments) != 1:
        return False
    tokens = segments[0]
    tokens = tokens[:next((i for i, t in enumerate(tokens) if t.startswith("#")), len(tokens))]
    # Allow-list of the whole command, not a search for `--undo` (UNI-3547 review round 2:
    # `gh pr ready 54 --undo --undo=false` was waived, and gh's last boolean wins, so it
    # marked the PR ready). Exactly `gh pr ready [<one selector>] --undo`, in either order.
    if tokens[:3] != ["gh", "pr", "ready"]:
        return False
    rest = tokens[3:]
    flags = [t for t in rest if t.startswith("-")]
    selectors = [t for t in rest if not t.startswith("-")]
    return flags == ["--undo"] and len(selectors) <= 1


def gh_pr_action(tokens: list[str]) -> str | None:
    value_flags = {"--repo", "-R", "--hostname"}
    try:
        gh_index = tokens.index("gh")
        pr_index = tokens.index("pr", gh_index + 1)
    except ValueError:
        return None
    index = pr_index + 1
    while index < len(tokens) and tokens[index].startswith("-"):
        flag = tokens[index].split("=", 1)[0]
        index += 2 if flag in value_flags and "=" not in tokens[index] else 1
    return tokens[index] if index < len(tokens) else None


def gh_command_word(tokens: list[str]) -> str | None:
    """The word gh dispatches on: the first word after `gh` and its global flags."""
    value_flags = {"--repo", "-R", "--hostname"}
    try:
        index = tokens.index("gh") + 1
    except ValueError:
        return None
    while index < len(tokens) and tokens[index].startswith("-"):
        flag = tokens[index].split("=", 1)[0]
        index += 2 if flag in value_flags and "=" not in tokens[index] else 1
    return tokens[index] if index < len(tokens) else None


# PR_WORD lets `pr-checks.yml` through as a file name. In the command-word position the same
# spelling can be a gh alias or extension that expands to `pr create` (`gh pr-release`), which
# `\bpr\b` used to refuse. Position decides: an argument is a file name, the command word is not.
_GH_PR_LOOKALIKE_WORD = re.compile(r"pr\W")
_GH_PR_LOOKALIKE_RAW = re.compile(r"\bgh\b(?:(?![;&|]).)*?\bpr\W")


def gh_pr_lookalike(command: str) -> bool:
    """True when a gh command word is `pr` followed by punctuation (`pr-release`, `pr.x`, `pr/x`)."""
    segments = shell_segments(command)
    if not segments:  # unparseable: keep the old raw-text verdict so it still fails closed
        return bool(_GH_PR_LOOKALIKE_RAW.search(command))
    return any((word := gh_command_word(tokens)) is not None and _GH_PR_LOOKALIKE_WORD.match(word)
               for tokens in segments)


def literal_gh_pr_actions(command: str) -> list[str | None]:
    return [action for tokens in shell_segments(command) if (action := gh_pr_action(tokens)) is not None]


# A gh short-flag cluster that names the repo: `-R`, `-Rx/y`, `-R=x/y`, or `-dR x/y` (gh's flag
# parser reads `-dR` as `-d -R`). Single dash only: `--Repo` is not this flag.
_GH_REPO_SHORT = re.compile(r"-[A-Za-z]*R")


def gh_names_repo(command: str) -> bool:
    """True when a gh command in `command` carries a real `-R` / `--repo` flag token.

    The one owner of the `--repo` refusal (UNI-3545). GH_EXPLICIT_REPO searched the raw text, so
    a `--body-file` path holding `-Recovery-` read as `-R` and a correct `gh pr create` was
    refused. Words are read as the shell splits them: a path or a quoted title is one word that
    does not start with `-R`. A value of another flag that is itself spelled `-R...` still
    refuses, which only ever errs towards refusing. Unparseable text keeps the raw-text verdict,
    so it still fails closed. A release hidden inside `sh -c '...'` is refused by the
    literal-subcommand and plain-release rules, not here."""
    segments = shell_segments(command)
    if not segments:
        return bool(GH_EXPLICIT_REPO.search(command))
    for tokens in segments:
        if not any(_command_name(token) == "gh" for token in tokens):
            continue
        for token in tokens:
            if token == "--repo" or token.startswith("--repo=") or _GH_REPO_SHORT.match(token):
                return True
    return False


def is_push_invocation(command: str) -> bool:
    """True when the command really invokes `git push`.

    `GIT_PUSH` is a cheap prefilter that also matches the word "push" inside a quoted commit
    message, which used to route ordinary `git commit` calls into the release path and block
    them. Confirm at token level. If lexing failed (empty segments) keep the regex verdict so
    an unparseable command still fails closed.
    """
    segments = shell_segments(command)
    if not segments:
        return bool(GIT_PUSH.search(command))
    return any(
        git_subcommand(tokens) == "push" or _shell_text_pushes(tokens) for tokens in segments
    )


# `sh -c "git push"` and `eval "git push"` hand a whole command line to a shell as ONE token,
# so the git_subcommand scan above never saw the push (found 30/10/2026 while testing the
# inert-text fix: both were allowed). Look inside the string when the command word is a shell.
_SHELL_WORDS = {"sh", "bash", "zsh", "dash", "ksh", "eval"}


def _shell_text_pushes(tokens: list[str]) -> bool:
    if os.path.basename(tokens[0]) not in _SHELL_WORDS:
        return False
    return any(" " in token and is_push_invocation(token) for token in tokens[1:])


# --- wrappers, paths and inline aliases (UNI-3103) -----------------------------------------
# Release detection used to key on the literal first word being exactly `git` / `gh`, so
# `env bash -c "git push"`, `/usr/bin/git push`, `sudo git push`, `git -c alias.x=push x` and
# `gh api -X PUT .../merge` all slipped through. normalise_segment() reduces one simple command
# to the command the shell will really run (assignments and wrappers stripped, path reduced to
# its basename, `sh -c STRING` expanded), and the hook classifies THAT.
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# wrapper -> options that consume the NEXT token as their value
_WRAPPER_VALUE_FLAGS = {
    "env": {"-u", "--unset", "-C", "--chdir"},
    "command": set(),
    "builtin": set(),
    "exec": {"-a"},
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-r", "-t", "-U", "-D", "-R", "-T",
             "--user", "--group", "--host", "--prompt", "--close-from", "--role", "--type",
             "--chdir", "--other-user", "--command-timeout"},
    "nice": {"-n", "--adjustment"},
    "nohup": set(),
    "time": {"-o", "-f", "--output", "--format"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
    "xargs": {"-I", "-n", "-P", "-L", "-s", "-d", "-E", "-a", "-l", "-i",
              "--max-args", "--max-procs", "--max-lines", "--max-chars", "--delimiter",
              "--arg-file", "--replace", "--eof"},
    # wsl.exe runs the command after its options (`wsl.exe -d Ubuntu -- git push`, or after
    # -e/--exec), so it is a wrapper too. Without this, `wsl.exe -- bash -lc "git push"` was
    # never classified as a release and returned 0 (Codex P1, 14/11/2026).
    "wsl": {"-d", "--distribution", "-u", "--user", "--cd"},
}
_INTERPRETER_SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
_SWITCH_USER = {"su", "runuser"}  # run a -c / --command string as another user
_MAX_NORMALISE_DEPTH = 6
_WSL_NAMES = {"wsl", "wsl.exe"}


def is_wsl_word(word: str) -> bool:
    """True for wsl / wsl.exe in any case, bare or as a Windows or POSIX path."""
    return os.path.basename(word.replace("\\", "/")).lower() in _WSL_NAMES


def _option_width(token: str, value_flags: set[str]) -> int:
    """How many tokens one option uses (1 or 2), read the way getopt reads it: `--name=value`,
    `--name value`, `-C/path`, and short clusters such as `-iC /path`, where the first letter
    that takes a value ends the cluster. Read wrongly, `env -iC /x git push` looked like the
    command `/x` and the push behind it was not found."""
    if token.startswith("--"):
        return 2 if token.split("=", 1)[0] in value_flags and "=" not in token else 1
    for index, letter in enumerate(token[1:], start=1):
        if "-" + letter in value_flags:
            return 1 if index + 1 < len(token) else 2
    return 1


def _strip_wrapper(tokens: list[str]) -> tuple[list[str], bool, bool]:
    """Remove ONE leading wrapper or assignment run. Returns (tokens, changed, lookup_only)."""
    if not tokens:
        return tokens, False, False
    index = 0
    while index < len(tokens) and _ASSIGNMENT.match(tokens[index]):
        index += 1
    if index:
        return tokens[index:], True, False
    name = "wsl" if is_wsl_word(tokens[0]) else os.path.basename(tokens[0])
    if name not in _WRAPPER_VALUE_FLAGS:
        return tokens, False, False
    value_flags = _WRAPPER_VALUE_FLAGS[name]
    rest = tokens[1:]
    position = 0
    while position < len(rest):
        token = rest[position]
        if token == "--":
            position += 1
            break
        if name == "env" and _ASSIGNMENT.match(token):
            position += 1
            continue
        if name == "env" and token in ("-S", "--split-string") and position + 1 < len(rest):
            try:
                return shlex.split(rest[position + 1]) + rest[position + 2:], True, False
            except ValueError:
                return [], True, False
        if token.startswith("-") and len(token) > 1:
            if name == "command" and re.fullmatch(r"-[A-Za-z]*[vV][A-Za-z]*", token):
                return [], True, True  # `command -v git` only looks the name up
            position += _option_width(token, value_flags)
            continue
        break
    rest = rest[position:]
    if name == "timeout" and rest:
        rest = rest[1:]  # the DURATION operand
    return rest, True, False


def normalise_segment(tokens: list[str], depth: int = 0,
                      seen: set[str] | None = None) -> tuple[list[list[str]], bool]:
    """The command(s) this segment really runs, and whether anything was rewritten.

    `seen` collects "wsl" when a wsl wrapper that runs a command is stripped, at any depth.
    """
    changed = False
    while True:
        stripped, did, lookup = _strip_wrapper(tokens)
        if not did:
            break
        if seen is not None and stripped and is_wsl_word(tokens[0]):
            seen.add("wsl")
        changed = True
        tokens = stripped
        if lookup or not tokens:
            return [], True
    if tokens:
        # The one owner of the command name (UNI-3401, round 7: `gh.exe api -X POST .../pulls`
        # returned 0 while `gh api ...` was refused, because each reader compared the name its
        # own way). Every spelling -- a Windows or POSIX path, any case, a .exe suffix -- of
        # git, gh, a shell or a wrapper becomes its plain name here, and every check reads
        # the normalised form.
        name = _command_name(tokens[0])
        if name != tokens[0] and (name in ("git", "gh") or name in _INTERPRETER_SHELLS
                                  or name in _WRAPPER_VALUE_FLAGS):
            tokens = [name] + tokens[1:]
            changed = True
            if name in _WRAPPER_VALUE_FLAGS:
                return normalise_segment(tokens, depth, seen)
    if tokens and depth < _MAX_NORMALISE_DEPTH:
        name = os.path.basename(tokens[0])
        text = None
        if name in _INTERPRETER_SHELLS:
            for position, token in enumerate(tokens[1:], start=1):
                if not token.startswith(("-", "+")):
                    break
                if token.startswith("-") and not token.startswith("--") and "c" in token[1:]:
                    if position + 1 < len(tokens):
                        text = tokens[position + 1]
                    break
        elif name == "eval" and len(tokens) > 1:
            text = " ".join(tokens[1:])
        elif name in _SWITCH_USER:
            # `su -c "git push" u` runs the string in a shell: read it like `sh -c`, so a
            # release inside is found (before, it was not seen at all).
            for position, token in enumerate(tokens[1:], start=1):
                if token in ("-c", "--command") and position + 1 < len(tokens):
                    text = tokens[position + 1]
                    break
                if token.startswith("--command="):
                    text = token.split("=", 1)[1]
                    break
        if text is not None:
            inner = shell_segments(text)
            if inner:
                out: list[list[str]] = []
                for segment in inner:
                    expanded, _ = normalise_segment(segment, depth + 1, seen)
                    out.extend(expanded)
                return out, True
    return ([tokens] if tokens else []), changed


def _first_word(raw: list[str]) -> str:
    """The command word of a typed segment: the first word after leading NAME=value words."""
    index = 0
    while index < len(raw) and _ASSIGNMENT.match(raw[index]):
        index += 1
    return raw[index] if index < len(raw) else raw[0]


def _decided_elsewhere(raw: list[str]) -> bool:
    """A segment the walker leaves alone: plain git / gh, which the release path itself
    decides (aliases resolved in the caller's repository), or a program that never runs its
    arguments. Exact names only: `git.exe` is not plain, so the walker reads it."""
    name = os.path.basename(_first_word(raw))
    return name in ("git", "gh") or name in _DATA_ONLY


def wsl_runs_a_command(command: str) -> bool:
    """True when wsl runs a command anywhere in `command`: behind any word, inside any
    multi-word argument (cmd.exe /c, powershell -Command, sh -c, eval), or in any segment of a
    compound command. Same walker as release_not_plain, so the two cannot read a command
    differently (UNI-3401, round 6)."""
    return any(not _decided_elsewhere(raw) and _segment_may_release(raw, wsl_only=True)
               for raw in shell_segments(command))


def release_not_plain(command: str) -> str | None:
    """The word in front of a possible release that is not plain git / gh, or None.

    Allow-list (UNI-3401, round 3): a push or gh PR release is decided only when its own
    segment, as typed, starts with git or gh (a path to them and leading NAME=value
    assignments allowed; `git -C <repo>` names the repository). Any other word in front --
    env, sudo, timeout, xargs, sh -c, eval, su -c, chroot, cmd.exe /c, or a program the gate
    has never heard of -- can change where or how the release runs, so it is refused instead
    of being modelled. The normaliser is still used, but only to FIND releases behind such
    words.
    """
    for raw in shell_segments(command):
        if not _decided_elsewhere(raw) and _segment_may_release(raw):
            return _first_word(raw)
    return None


_MAX_TEXT_DEPTH = 3
# Programs that never run their arguments as a command: `grep -rn "git push" docs/` searches
# for text and releases nothing. An allow-list of safe programs; rg is left out (its --pre
# option runs a command), as are find, sed and awk (-exec, e, system()).
_DATA_ONLY = {"echo", "printf", "grep", "egrep", "fgrep", "cat", "head", "tail", "wc", "ls",
              "test", "["}
# Behind a word that is not plain git / gh, the gate cannot resolve an alias: it may be
# defined in another repository, another user's config, or inside WSL. So only these git
# built-ins are known not to release there. Git never lets an alias replace a built-in.
# Left out on purpose: push, send-pack and http-push (they publish); submodule, bisect,
# rebase, filter-branch, difftool and mergetool (they can run a command given to them).
_GIT_NO_RELEASE = {
    "add", "am", "annotate", "apply", "archive", "blame", "branch", "bundle", "cat-file",
    "check-attr", "check-ignore", "check-ref-format", "checkout", "cherry", "cherry-pick",
    "clean", "clone", "commit", "commit-tree", "config", "count-objects", "describe", "diff",
    "diff-files", "diff-index", "diff-tree", "fetch", "for-each-ref", "format-patch", "fsck",
    "gc", "grep", "hash-object", "help", "init", "log", "ls-files", "ls-remote", "ls-tree",
    "merge", "merge-base", "mktag", "mktree", "mv", "name-rev", "notes", "prune", "pull",
    "range-diff", "read-tree", "reflog", "remote", "repack", "replace", "reset", "restore",
    "rev-list", "rev-parse", "revert", "rm", "shortlog", "show", "show-branch", "show-ref",
    "sparse-checkout", "stash", "status", "stripspace", "switch", "symbolic-ref", "tag",
    "update-index", "update-ref", "var", "verify-commit", "verify-tag", "version",
    "whatchanged", "worktree", "write-tree",
}
# gh top-level commands known not to open, ready or merge a PR. An alias (`gh co`) or an
# extension can run anything, so a name not listed here is refused behind such a word.
_GH_NO_RELEASE = {
    "api", "attestation", "auth", "browse", "cache", "codespace", "completion", "config",
    "gist", "gpg-key", "help", "issue", "label", "org", "pr", "project", "release", "repo",
    "ruleset", "run", "search", "secret", "ssh-key", "status", "variable", "version",
    "workflow",
}
# `gh pr` actions known not to release. update-branch writes to the PR branch on GitHub.
_GH_PR_NO_RELEASE = {"checkout", "checks", "close", "comment", "diff", "edit", "list", "lock",
                     "reopen", "review", "status", "unlock", "view"}


def _command_name(word: str) -> str:
    """git, gh or wsl however the word spells it: a Windows or POSIX path, any case, .exe."""
    name = os.path.basename(word.replace("\\", "/")).lower()
    return name[:-4] if name.endswith(".exe") else name


def _may_release(segment: list[str]) -> bool:
    """A command found behind a word that is not plain git / gh: can it release?"""
    if not segment:
        return False
    name = _command_name(segment[0])
    if name == "git":
        subcommand = git_subcommand(["git"] + segment[1:])
        return subcommand is not None and subcommand not in _GIT_NO_RELEASE
    if name == "gh":
        top = segment[1] if len(segment) > 1 else None
        if top is None:
            return False
        if top.startswith("-"):
            return len(segment) > 2  # a flag before the command word: fail closed
        if top not in _GH_NO_RELEASE:
            return True
        if top == "pr":
            action = gh_pr_action(["gh"] + segment[1:])
            return action is not None and action not in _GH_PR_NO_RELEASE
    return False


def _segment_may_release(tokens: list[str], depth: int = 0, wsl_only: bool = False) -> bool:
    """The one walker for a segment that is not plain git / gh: True when, starting at ANY
    word or inside any multi-word argument, wsl runs a command, or (unless wsl_only) a
    command that may release starts.

    UNI-3401: round 4 found `flock X /usr/bin/git push` unseen, because detection looked only
    at the command position after the wrappers it knew. Round 6 found `cmd.exe /c wsl.exe --
    git p` unseen, because WSL detection still read past known wrappers only and release
    detection knew only the literal word push, while `p` may be an alias defined inside WSL.
    Such a segment is refused when this returns True, so no list of wrappers is needed, and
    an alias the gate cannot read counts as a possible release."""
    for start in range(len(tokens)):
        found: set[str] = set()
        expanded, _ = normalise_segment(tokens[start:], seen=found)
        if "wsl" in found:
            return True
        if wsl_only:
            continue
        # The raw suffix keeps leading GIT_CONFIG_* assignments; the normalised segments carry
        # the plain command name, so the alias and API checks read every spelling.
        if hidden_release_reason(shlex.join(tokens[start:])) is not None or any(
                _may_release(segment) or hidden_release_reason(shlex.join(segment)) is not None
                for segment in expanded):
            return True
    if depth < _MAX_TEXT_DEPTH:
        for token in tokens:
            if any(character.isspace() for character in token):
                if any(_segment_may_release(segment, depth + 1, wsl_only)
                       for segment in shell_segments(token)):
                    return True
    return False


def _release_is_plain(command: str) -> bool:
    word = release_not_plain(command)
    if word:
        refuse("release-not-plain", f"a release must be a plain git or gh command (git -C <repo> "
               f"names the repository); `{word}` in front of it can change where or how it runs")
    return not word


def normalised_command(command: str) -> str:
    """The command rewritten to what the shell runs; unchanged text when nothing was hidden."""
    segments = shell_segments(command)
    if not segments:
        return command
    out: list[list[str]] = []
    changed = False
    for segment in segments:
        expanded, did = normalise_segment(segment)
        out.extend(expanded)
        changed = changed or did
    if not changed:
        return command
    return " ; ".join(shlex.join(segment) for segment in out) or "true"


_GH_API_VALUE_FLAGS = {"-X", "--method", "-H", "--header", "-f", "--raw-field", "-F", "--field",
                       "--input", "-q", "--jq", "-t", "--template", "--hostname", "--cache", "-p",
                       "--preview"}
_GH_API_FIELD_FLAGS = {"-f", "--raw-field", "-F", "--field", "--input"}
_PR_MUTATIONS = re.compile(
    r"mergePullRequest|createPullRequest|markPullRequestReadyForReview|enablePullRequestAutoMerge",
    re.I)


# A review comment is conversation, not a release (UNI-3103 review P2): writes to these paths
# stay allowed. Everything else under /pulls (create, edit, merge, update-branch, reviewers)
# is still refused on a write.
# Anchored, and a path with a `.` or `..` segment never qualifies, so `comments/../merge` is
# still refused.
_PR_COMMENT_PATH = re.compile(r"/pulls/(?:\d+/comments(?:/\d+/replies)?|comments/\d+)$")
# `git config` read modes. A read flag is NOT proof of a read on its own: git permutes options,
# so `git config alias.d push --show-origin` is a write, and `--file --get alias.h push` writes
# to a file named `--get`. _git_config_is_read() accepts only one exact shape.
_GIT_CONFIG_READS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list"}
_GIT_CONFIG_READ_MODIFIERS = {"--global", "--local", "--system", "--worktree", "--show-origin",
                              "--show-scope", "--name-only", "-z", "--null", "--includes",
                              "--no-includes"}
_RELEASE_WORDS = {"push", "pr", "api"}
# `$GIT`, `${GIT}`, `${X:-g}it` or `g$(echo i)t` as the command word: the shell builds a name
# the hook never sees. Any `$` or backtick in the word counts, not only a leading one (review
# 07/11/2026). `$(...)` bodies are also decided on their own by substitution_release_reason.
_VARIABLE_WORD = re.compile(r"[$`]")
_MAX_ALIAS_DEPTH = 3


class _AliasUnknown(Exception):
    """The gate could not learn what `git <name>` expands to in the config git will read."""


# Commands git ships. Git runs its own command and ignores an alias of the same name, so an
# unreadable alias table cannot turn one of these into a push. Everything else may be an alias.
_GIT_BUILTINS = _GIT_NO_RELEASE | {"push", "send-pack", "http-push", "submodule", "bisect",
                                   "rebase", "filter-branch", "difftool", "mergetool"}
# Environment names the lookup reproduces: they change which config files git reads. An
# allow-list: any OTHER assignment on the command (PATH picks a different git, LD_*/DYLD_*
# change what it runs, an unlisted GIT_* changes what it reads) makes the alias unknown.
_GIT_CONFIG_ENV = {"HOME", "XDG_CONFIG_HOME", "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR",
                   "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM", "GIT_NAMESPACE"}
# What bash expands in an assignment value or argument word: tilde, `$` (parameter, command
# and arithmetic expansion) and backticks. The hook sees the text before the shell expands it,
# so a word holding one of these is not the value git will get (HOME=~/x is not "~/x").
_SHELL_EXPANDS = re.compile(r"[$`~]")
# Wrappers that run the command as typed: same user, directory and environment.
_CONTEXT_NEUTRAL_WRAPPERS = {"nice", "nohup", "time", "timeout", "stdbuf", "command", "builtin",
                             "exec", "xargs"}


def _git_alias_value(name: str, cwd: str | None, global_options: list[str] | None = None,
                     assignments: list[str] | None = None,
                     executable: str = "git") -> str | None:
    """The alias git would expand `git <name>` to, or None when git reports there is none.

    The lookup reproduces the typed command exactly or not at all: the same git executable,
    the same global options (-C, --git-dir, -c ...) and the same config assignments, so it reads
    the config the command itself will read. Raises _AliasUnknown when that cannot be learned:
    a timeout, git failing to start, any exit code other than 1 (git's "no such key"), a typed
    git that is not the hook's git, an assignment outside _GIT_CONFIG_ENV, or a word the shell
    expands. Returning None in those cases let `git shipit` (alias shipit = push) through on a
    loaded CI runner, run 46565761427: the 5 s lookup timed out and "unknown" became "no alias".
    """
    if not name or name.startswith("-") or "/" in name:
        return None
    global_options = global_options or []
    env = dict(os.environ)
    for assignment in assignments or []:
        key, value = assignment.split("=", 1)
        if key not in _GIT_CONFIG_ENV:
            raise _AliasUnknown(f"{key} on the command may change which git runs or what it reads")
        if _SHELL_EXPANDS.search(value):
            raise _AliasUnknown(f"the shell expands the value of {key}")
        env[key] = value
    if any(_SHELL_EXPANDS.search(option) for option in global_options):
        raise _AliasUnknown("the shell expands a git option")
    git = shutil.which("git")
    if not git:
        raise _AliasUnknown("git is not on the hook's PATH")
    if executable != "git":
        typed = executable if os.path.isabs(executable) else os.path.join(cwd or os.getcwd(),
                                                                         executable)
        if _SHELL_EXPANDS.search(executable) or os.path.realpath(typed) != os.path.realpath(git):
            raise _AliasUnknown(f"{executable} is not the git the gate can ask")
    try:
        result = subprocess.run([git, *global_options, "config", "--get", f"alias.{name}"],
                                cwd=cwd or None, capture_output=True, text=True, timeout=5,
                                env=env)
    except subprocess.TimeoutExpired:
        raise _AliasUnknown("the alias lookup timed out") from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise _AliasUnknown(f"the alias lookup could not run ({type(exc).__name__})") from None
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        raise _AliasUnknown(f"the alias lookup exited {result.returncode}")
    return result.stdout.strip() or None


def _git_config_is_read(rest: list[str]) -> bool:
    """True only for `git config [modifiers] <read-mode> [name [pattern]]` with nothing else.

    Any other flag (a value-taking one such as --file or --type, or an unknown one) and any
    second read mode or extra word fails closed, so the alias.* refusal still applies.
    """
    after = rest[rest.index("config") + 1:] if "config" in rest else []
    modes = [t for t in after if t in _GIT_CONFIG_READS]
    if len(modes) != 1:
        return False
    position = after.index(modes[0])
    before, words = after[:position], after[position + 1:]
    if any(t not in _GIT_CONFIG_READ_MODIFIERS for t in before):
        return False
    if any(t.startswith("-") and t not in _GIT_CONFIG_READ_MODIFIERS for t in words):
        return False
    positional = [t for t in words if not t.startswith("-")]
    return len(positional) <= (0 if modes[0] in ("-l", "--list") else 2)


def _alias_releases(value: str, cwd: str | None, depth: int,
                    context: tuple[list[str], list[str]] | None = None) -> bool:
    """True when an alias value, followed as git would, can push or run a PR release.

    `context` is the assignments and git global options the alias was read under; a plain
    alias is expanded under the same ones. A `!` alias runs a shell at the repository top
    level, which the gate does not model, so an alias it names there counts as unknown.
    """
    if value.startswith("!"):
        text = value[1:]
        return (is_push_invocation(text) or bool(literal_gh_pr_actions(text))
                or hidden_release_reason(text, cwd, depth + 1, context_known=False) is not None)
    try:
        words = shlex.split(value)
    except ValueError:
        return True
    assignments, options = context or ([], [])
    return bool(words) and (words[0] == "push" or hidden_release_reason(
        shlex.join(assignments + ["git"] + options + words), cwd, depth + 1) is not None)


def _wrapper_keeps_context(prefix: list[str]) -> bool:
    """True when a stripped wrapper prefix runs its command as the same user, in the same
    directory, with the same environment apart from plain NAME=value assignments."""
    if all(_ASSIGNMENT.match(t) for t in prefix):
        return True
    name = os.path.basename(prefix[0])
    if name == "env":
        return all(_ASSIGNMENT.match(t) or t == "--" for t in prefix[1:])
    return name in _CONTEXT_NEUTRAL_WRAPPERS


def hidden_release_reason(command: str, cwd: str | None = None, depth: int = 0,
                          context_known: bool = True) -> str | None:
    """Why a command that is not literally `git push` / `gh pr ...` must still be refused.

    Refuses on possibility, not proof: an inline git alias definition, a gh command alias, or a
    gh api write against pull requests may be a release the classifier cannot see into.

    A git subcommand that is not one of git's own commands may be an alias. It is allowed only
    when the alias was read, in the config git itself will read, and does not release. If that
    config cannot be known (a lookup that failed or timed out; an earlier segment, wrapper or
    `!` alias that can change the directory, user or environment), it is refused.
    """
    if depth > _MAX_ALIAS_DEPTH:
        return "alias chain too deep to classify"
    for tokens in shell_segments(command):
        env_assignments: list[str] = []
        segment_context_known = context_known
        while True:
            stripped, did, _ = _strip_wrapper(tokens)
            if not did:
                break
            prefix = tokens[:len(tokens) - len(stripped)]
            env_assignments += [t for t in prefix if _ASSIGNMENT.match(t)]
            segment_context_known = segment_context_known and _wrapper_keeps_context(prefix)
            tokens = stripped
        if not tokens:
            if env_assignments:
                context_known = False  # `HOME=/x; git y`: HOME is exported, so this changes it
            continue
        # A later segment runs wherever this one leaves the shell (`cd other && git x`), so
        # only segments known to leave directory and environment alone keep the context.
        first = os.path.basename(tokens[0])
        if first not in ("git", "gh") and first not in _DATA_ONLY:
            context_known = False
        name = os.path.basename(tokens[0])
        rest = tokens[1:]
        if _VARIABLE_WORD.search(tokens[0]) and _RELEASE_WORDS.intersection(rest):
            return "a variable as the command word can hide git or gh"
        if name == "git":
            if any(a.startswith("GIT_CONFIG") for a in env_assignments):
                return "git configuration injected through the environment"
            # Section names are case-insensitive: ALIAS.x and Alias.x define aliases too.
            if any(t.lower().startswith(("-calias.", "--config-env=alias.")) for t in rest):
                return "git alias definitions can hide a push"
            # Read from the word after whatever names git: `/path/to/git x` has no literal
            # `git` token, so git_subcommand(tokens) found no subcommand and nothing was asked.
            sub = git_subcommand(["git"] + rest)
            if sub and _VARIABLE_WORD.search(sub):
                return "a variable as the git subcommand can hide push"
            reading = sub == "config" and _git_config_is_read(rest)
            if not reading and any(t.lower().startswith("alias.") for t in rest):
                return "git alias definitions can hide a push"
            if not sub:
                continue
            sub_index = _git_subcommand_index(["git"] + rest)
            options = rest[:sub_index - 1] if sub_index is not None else []
            try:
                if not segment_context_known:
                    raise _AliasUnknown("an earlier command, wrapper or shell alias can change "
                                        "the directory, user or environment it runs in")
                alias = _git_alias_value(sub, cwd, options, env_assignments, tokens[0])
            except _AliasUnknown as exc:
                if sub in _GIT_BUILTINS:
                    alias = None  # git runs its own command and ignores an alias of that name
                else:
                    return (f"could not read what `git {sub}` runs ({exc}); refusing because "
                            f"it may be an alias that pushes")
            if alias is not None and _alias_releases(alias, cwd, depth,
                                                     (env_assignments, options)):
                return f"git alias `{sub}` expands to a release"
        elif name == "gh":
            if rest[:1] == ["alias"] and rest[1:2] and rest[1] in ("set", "import"):
                return "gh command shortcuts can hide a PR release"
            if rest[:1] == ["api"]:
                method, has_fields, endpoint, position = None, False, None, 1
                while position < len(rest):
                    token = rest[position]
                    flag = token.split("=", 1)[0]
                    if flag in ("-X", "--method"):
                        method = token.split("=", 1)[1] if "=" in token else (
                            rest[position + 1] if position + 1 < len(rest) else "")
                    elif token.startswith("-X") and len(token) > 2:
                        method = token[2:]
                    if flag in _GH_API_FIELD_FLAGS:
                        has_fields = True
                    if token.startswith("-"):
                        position += 2 if flag in _GH_API_VALUE_FLAGS and "=" not in token else 1
                        continue
                    if endpoint is None:
                        endpoint = token
                    position += 1
                method = (method or ("POST" if has_fields else "GET")).upper()
                # A query or #fragment is never part of the path the request is sent to.
                path = re.split(r"[?#]", endpoint or "", maxsplit=1)[0].rstrip("/")
                if _PR_MUTATIONS.search(" ".join(rest)):
                    return "gh api PR mutation"
                if path.endswith("/merge") or (
                        re.search(r"/pulls(?:/|$)", path)
                        and (not _PR_COMMENT_PATH.search(path)
                             or any(s in (".", "..") for s in path.split("/")))
                        and method in ("POST", "PUT", "PATCH", "DELETE")):
                    return "gh api writes to a pull request"
    return None


def is_branch_deletion_only(command: str) -> bool:
    """True only for `git push <remote> --delete <branch>...` forms that cannot publish.

    Deleting an already-merged branch releases no code, so demanding a release receipt for it
    is a false positive -- and the receipt binds to the CURRENT head, so cleanup after a merge
    can never satisfy it. On 2026-08-09 that blocked routine tidy-up and the deletes went
    through `gh api` instead; a guard that pushes ordinary work onto a side channel has stopped
    measuring anything.

    Recognised by POSITIVE SHAPE, not by parsing git's option grammar. Only two spellings are
    admissible -- `git push ...` and `git -C <path> push ...` -- and everything else, including
    `/usr/bin/git` and any alias, simply is not exempt. That asymmetry is deliberate: this
    function's `True` waives a receipt, so an unrecognised shape must fall through to the gate
    rather than be reasoned about. Two bypasses were demonstrated against a real remote by an
    independent review on 2026-08-09, and both came from reading tokens rather than shapes:

      `git push -o --delete origin feature/x` PUBLISHED a commit at rc=0, because git consumed
      `--delete` as the value of `--push-option` while a membership test still saw the word.

      `git push origin --delete tag v1.0` REMOVED a release tag at rc=0, because nothing here
      distinguished the tag namespace from a plain branch name.

    Force and `--no-verify` are refused earlier and unconditionally; this never sees them.
    """
    if SHELL_SUBSTITUTION.search(command):
        return False
    segments = shell_segments(command)
    if len(segments) != 1:
        return False
    tokens = segments[0]
    if not tokens or tokens[0] != "git":
        return False
    rest = tokens[1:]
    if rest[:1] == ["-C"]:
        if len(rest) < 3:
            return False
        rest = rest[2:]
    if rest[:1] != ["push"]:
        return False
    args = rest[1:]
    for token in args:
        # A value-taking flag first: while one is present, no later token's meaning can be read
        # by membership or by position, because git may be consuming it as an argument.
        if token in DELETION_VALUE_FLAGS or any(
            token.startswith(flag + "=") for flag in DELETION_VALUE_FLAGS
        ):
            return False
        # A refspec can publish (`HEAD:main`) or force (`+ref`), and these flags act on refs
        # this function never named.
        if ":" in token or token.startswith("+"):
            return False
        if token in DELETION_DISQUALIFYING_FLAGS:
            return False
        # `tag` selects the tag namespace and `refs/tags/...` names it outright. Deleting a
        # release marker is not the post-merge cleanup this exemption describes, and unlike a
        # merged branch it is not reconstructible from the remote.
        if token == "tag" or token.startswith("refs/tags/"):
            return False
        if token.rstrip("/").rsplit("/", 1)[-1] in DELETION_PROTECTED_REFS:
            return False
    if not any(token in {"--delete", "-d"} for token in args):
        return False
    # `git push --delete` with no ref names deletes nothing; the exemption describes
    # `git push <remote> --delete <branch>` and nothing shorter.
    operands = [token for token in args if not token.startswith("-")]
    return len(operands) >= 2


# --- what a push actually publishes (RA-7253) -----------------------------------------------
# The receipt binds a COMMIT. It used to be compared only to `rev-parse HEAD`, a fact about the
# local working tree, so a valid receipt at reviewed head Y also released `git push origin
# HEAD~1:refs/heads/main` or another branch, each at rc=0 printing a PASS naming Y.
# Two owners, one rule (every commit published must be the receipted head):
#   * git's pre-push hook is handed the commit each ref will publish, already resolved by git
#     (`pre_push_commits`); that is authoritative and covers --all, --mirror and any spelling.
#   * the PreToolUse hook sees only text, so it reads a push by POSITIVE SHAPE (like
#     is_branch_deletion_only) and refuses every form it cannot resolve to commits.
PUSH_HARMLESS_FLAGS = {
    "-u", "--set-upstream", "-q", "--quiet", "-v", "--verbose", "-n", "--dry-run",
    "--porcelain", "--progress",
}
# `push.default` values under which a bare `git push` publishes the current branch only.
PUSH_DEFAULT_CURRENT_ONLY = {"", "simple", "current", "upstream", "tracking"}


def push_refspec_sources(tokens: list[str]) -> list[str] | None:
    """Source commit-ish of every ref a `git push` publishes; [] when no refspec is named;
    None when the form is not recognised (the caller refuses)."""
    if not tokens or tokens[0] != "git":
        return None
    rest = tokens[1:]
    if rest[:1] == ["-C"]:
        if len(rest) < 3:
            return None
        rest = rest[2:]
    if rest[:1] != ["push"]:
        return None
    operands: list[str] = []
    for token in rest[1:]:
        if token in DELETION_VALUE_FLAGS or any(
            token.startswith(flag + "=") for flag in DELETION_VALUE_FLAGS
        ):
            return None  # git may be consuming the next token as this flag's value
        if token.startswith("-"):
            # Allow-list: git accepts any unambiguous prefix of a long option (`--al` is
            # `--all`), so no deny-list of spellings can be complete. Unknown flags refuse.
            if token in PUSH_HARMLESS_FLAGS:
                continue
            return None
        operands.append(token)
    if "tag" in operands[1:]:
        return None  # `tag <name>` is a refspec spelling; a REMOTE named tag is operands[0]
    sources = []
    for refspec in operands[1:]:
        if refspec.startswith("+"):
            return None  # a forced refspec rewrites a ref; never receipt-bound
        source = refspec.split(":", 1)[0]
        if not source:
            return None  # `:refs/heads/x` deletes; no commit to bind
        sources.append(source)
    return sources


def push_default(root: Path) -> str:
    """`push.default` in lower case; "" when it is not set."""
    setting = subprocess.run(["git", "config", "--get", "push.default"], cwd=root,
                             text=True, capture_output=True, check=False)
    return setting.stdout.strip().lower() if setting.returncode == 0 else ""


def typed_push_refs(command: str, root: Path) -> list[str] | None:
    """The full ref a typed `git push` publishes to, or None when the text does not settle it.

    Only one spelling is read: `origin`, then nothing, HEAD or the checked-out branch, with no
    destination. It publishes to the branch of the same name, unless push.default is
    `upstream`, which sends it to whatever the branch tracks (it can be main). Every other
    form is None, and the caller then treats the destination as unknown (UNI-3566)."""
    segments = shell_segments(command)
    sources = push_refspec_sources(segments[0]) if len(segments) == 1 else None
    if sources is None:
        return None
    operands = push_operands(segments[0])
    branch = run_git("symbolic-ref", "--short", "HEAD", cwd=root)
    if (push_default(root) not in ("", "simple", "current")
            or any(operand not in ("HEAD", branch) for operand in operands[1:])):
        return None
    return [f"refs/heads/{branch}"] if pushes_to_origin(root, operands[:1]) else None


# The settings a remote may carry without changing where, or how, a push to it is delivered
# (its addresses are checked by value). Any other one, such as `vcs` or `receivepack`, is unknown.
ORIGIN_SETTINGS = {"url", "pushurl", "fetch", "prune", "tagopt", "gh-resolved"}


def pushes_to_origin(root: Path, remote: list[str]) -> bool:
    """Does a push to `remote` reach the GitHub repository whose checks test it?

    Asked of git, never inferred from one setting: the addresses it would really push to, after
    pushurl, insteadOf and pushInsteadOf from every scope and the environment. Yes only when
    there is exactly one and it is the same github.com repository as this clone's own
    remote.origin.url, the one whose checks `publish` and the PR actions read. Everything else
    is no, which runs the commands again. Not read: what carries the bytes to that address (ssh
    config, core.sshCommand, a proxy, DNS)."""
    if remote != ["origin"]:
        return False

    def read(*args: str) -> list[str]:
        return subprocess.run(["git", *args], cwd=root, text=True, capture_output=True,
                              check=False).stdout.splitlines()
    keys = {line.rsplit(".", 1)[-1].lower()
            for line in read("config", "--name-only", "--get-regexp", r"^remote\.origin\.")}
    named = read("config", "--local", "--get", "remote.origin.url")
    sent = read("remote", "get-url", "--push", "--all", "origin")
    try:
        return ({"url"} <= keys <= ORIGIN_SETTINGS and len(sent) == 1
                and origin_github_repo(named[0]) == origin_github_repo(sent[0]))
    except (IndexError, ValueError):
        return False


def push_operands(tokens: list[str]) -> list[str]:
    """The words of a push that are not flags: the remote, then the refspecs. Only for a form
    push_refspec_sources reads (it refuses every flag that could take the next word)."""
    rest = tokens[1:]
    if rest[:1] == ["-C"]:
        rest = rest[2:]
    return [token for token in rest[1:] if not token.startswith("-")]


# --- which pushes GitHub proves, so the Mac does not prove them again (UNI-3566) ---------------
# `issue` runs every recorded command on the clean HEAD it signs. The push hook, git's pre-push
# and `gh pr create` then each ran all of them again on the same commit: 4959ccef had a review
# in 5 minutes on 29/11/2026 and reached GitHub about two hours later. For a work branch that
# repeat proves nothing more, because GitHub runs the declared full suite on the same commit and
# no PR opens, and no receipt status is published, before it succeeds. For any other push it can
# be the only execution between a signed claim and a deploy, so it stays.
# Allow-list, not a list of protected names: a branch it does not recognise is re-run, which
# costs time, never a check.
WORK_BRANCH = re.compile(
    r"refs/heads/(?:(?:[A-Za-z0-9._-]+/)?(?:uni|ra|gp|syn)-[0-9]+(?:-[A-Za-z0-9._-]+)?"
    r"|(?:fix|feat|docs|chore|test|claude|codex|phillmcgurk)/[A-Za-z0-9._/-]+)")


def is_work_branch(ref: str) -> bool:
    return (WORK_BRANCH.fullmatch(ref) is not None
            and ref.rsplit("/", 1)[-1] not in DELETION_PROTECTED_REFS)


def rerun_needed(root: Path, base: str, head: str, receipt: dict,
                 published: list[str] | None) -> bool:
    """Must the recorded commands run again before this release action? Yes, unless ALL hold:
      - the receipt was issued on this exact commit, not carried to it (`issue` never ran the
        commands on a carried receipt's commit);
      - every ref published is a work branch (`published` is None when that is not known; []
        is a PR action, which publishes no commit);
      - the repository declares the GitHub check that runs the full suite, and the commit on
        main this branch started from declares the same: a branch cannot declare its own proof."""
    if "carried" in receipt or published is None:
        return True
    if not all(is_work_branch(ref) for ref in published):
        return True
    declared = _affected_module().declared_full_suite_checks
    return not declared(root, head) or declared(root, head) != declared(root, base)


def push_remote_operand(tokens: list[str]) -> str | None:
    """The remote a typed `git push` names, or None when it names none or the form is not
    one push_refspec_sources reads. Same grammar, so the two never disagree on a command."""
    if push_refspec_sources(tokens) is None:
        return None
    operands = push_operands(tokens)
    return operands[0] if operands else None


# --- the first push to a new, empty, private repository (UNI-3613) -----------------------------
# Backing up a local project means creating a private GitHub repository and pushing to it. The
# new repository has no refs, so there is no `origin/main`, and `repo_state` raised before any
# check ran: the push had no path at all, for an agent or for a handed-over command. There is
# nothing on the remote to review a change against and nothing to merge into, so the receipt
# has nothing to bind. The waiver holds only while every one of these is true, read live:
# the push names a configured remote with exactly one PUSH url; that url lists no refs;
# GitHub reports the repository at that url as PRIVATE and empty; and every commit published
# is the checked-out HEAD. Any failure to establish one of them falls through to the normal
# receipt check, which fails closed. It announces on stderr, like every other waiver here.
REMOTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def github_repo_facts(url: str) -> dict:
    """GitHub's own visibility and emptiness for the repository at `url`."""
    result = subprocess.run(["gh", "repo", "view", url, "--json", "visibility,isEmpty"],
                            text=True, capture_output=True, check=False, timeout=60)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "gh repo view failed")
    facts = json.loads(result.stdout)
    if not isinstance(facts, dict):
        raise RuntimeError("gh repo view returned no object")
    return facts


def remote_is_empty_private_github_repo(root: Path, remote: str | None) -> bool:
    if not remote or not REMOTE_NAME.fullmatch(remote):
        return False
    try:
        if remote not in run_git("remote", cwd=root).splitlines():
            return False
        # git pushes to every push url a remote has, so exactly one is allowed: a second
        # destination would receive the commit unchecked (Codex review of e4e90f1d, P1).
        urls = run_git("remote", "get-url", "--push", "--all", remote, cwd=root).splitlines()
        if len(urls) != 1 or not urls[0].strip():
            return False
        url = urls[0].strip()
        listed = subprocess.run(["git", "ls-remote", "--", url], cwd=root, text=True,
                                capture_output=True, check=False, timeout=120)
        if listed.returncode or listed.stdout.strip():
            return False
        facts = github_repo_facts(url)
    except Exception:
        return False
    return facts.get("visibility") == "PRIVATE" and facts.get("isEmpty") is True


def first_push_waiver(root: Path, push_command: str | None, pre_push_remote: str | None,
                      pushed_commits: list[str] | tuple[str, ...]) -> bool:
    """True when this push is the first push to an empty private repository and publishes
    only HEAD. Raises when the remote qualifies but the push publishes anything else."""
    if push_command is not None:
        segments = shell_segments(push_command)
        if len(segments) != 1:
            return False
        remote = push_remote_operand(segments[0])
    else:
        remote = pre_push_remote
        if not pushed_commits:
            return False
    if not remote_is_empty_private_github_repo(root, remote):
        return False
    head = run_git("rev-parse", "HEAD", cwd=root)
    if push_command is not None:
        assert_push_publishes_head(push_command, root, head)
    for sha in pushed_commits:
        _require_commit_is_head(root, sha[:12], sha, head)
    sys.stderr.write(
        f"PR release gate: first push to an empty private repository ({remote}), receipt "
        f"waived for HEAD {head[:12]} only; no other check was skipped (UNI-3613)\n")
    return True


def _require_commit_is_head(root: Path, name: str, rev: str, head: str) -> None:
    try:
        resolved = run_git("rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}", cwd=root)
    except Exception as exc:
        raise ValueError(f"push source {name!r} does not resolve to a commit") from exc
    if resolved != head:
        raise ValueError(
            f"this push publishes {name!r} = {resolved[:12]}, but the receipt reviewed "
            f"{head[:12]}. The receipt binds a COMMIT, not the working tree.")


def assert_push_publishes_head(command: str, root: Path, head: str) -> None:
    """Every commit the typed `git push` publishes must be the receipted head."""
    segments = shell_segments(command)
    if len(segments) != 1:
        raise ValueError("a release push must be a single unchained command")
    sources = push_refspec_sources(segments[0])
    if sources is None:
        raise ValueError(
            "cannot read which commit this push publishes, so nothing binds it to the reviewed "
            "head; run it as `git push <remote> <branch>`")
    # Refs git adds from CONFIGURATION, which the typed command never shows: a configured push
    # refspec, a mirror remote, or followTags (any scope, any value that is not plainly off).
    # One allow-list read of the config, applied to every push, empty refspec or not.
    configured = subprocess.run(
        ["git", "config", "--get-regexp", r"^(remote\..*\.(push|mirror)|push\.followtags)$"],
        cwd=root, text=True, capture_output=True, check=False)
    for line in configured.stdout.splitlines():
        name, _, value = line.partition(" ")
        if name.endswith(".push") or value.strip().lower() not in {"false", "no", "off", "0"}:
            raise ValueError(f"git config `{name}` makes this push publish refs the command "
                             "does not name, so nothing binds them to the reviewed head")
    if not sources:
        default = push_default(root)
        if default not in PUSH_DEFAULT_CURRENT_ONLY:
            raise ValueError(
                f"`push.default={default}` publishes refs this command does not name")
        sources = ["HEAD"]
    for source in sources:
        _require_commit_is_head(root, source, source, head)


# --- which worktree a `gh pr create` releases (UNI-3545) ----------------------------------------
# `gh pr create --head X` opens the PR for branch X whatever the shell's directory is. The hook
# used the shell's directory, so a builder whose shell had reset to another worktree was checked
# against THAT worktree's receipt and HEAD: refused as "stale" when it was right, and, worse,
# passed on that worktree's receipt when X was never reviewed. The receipt lives in the git dir of
# the worktree that has X checked out, so that worktree is the target. No --head keeps the shell's
# directory (gh then uses the current branch). gh pr create's value-taking flags, so a cluster or
# a value is never misread as --head. Taken from `gh pr create --help` (gh on the Mini, 24/11/2026).
# Allow-list: a flag in neither set may take a value gh reads and this does not, so when a head
# flag is present beside an unknown flag the branch cannot be read and the create is refused.
_GH_CREATE_VALUE_LONG = {"--assignee", "--attach", "--base", "--body", "--body-file", "--head",
                         "--label", "--milestone", "--project", "--reviewer", "--template",
                         "--title", "--repo", "--hostname", "--recover"}
_GH_CREATE_BOOL_LONG = {"--draft", "--dry-run", "--editor", "--fill", "--fill-first",
                        "--fill-verbose", "--no-maintainer-edit", "--web", "--help"}
_GH_CREATE_VALUE_SHORT = set("aBbFHlmprTtR")
_GH_CREATE_BOOL_SHORT = set("dfewh")
_GH_HEAD_LIKE = re.compile(r"--head|-[A-Za-z]*H")
# gh reads a boolean flag value with Go's strconv.ParseBool, so `--draft=false` is NOT a draft.
_GH_BOOL_TRUE = {"1", "t", "T", "TRUE", "true", "True"}


def _gh_create_flags(tokens: list[str]):
    """The one reader of the flags after `create` in a `gh pr create` segment, used by the head
    rule and the draft rule. None when the segment is not `gh pr create`; otherwise
    (words before `create`, heads, unknown flags, draft, words after `create`). `draft` is the
    value gh would give --draft: the last --draft / -d wins and `=false` turns it off."""
    try:
        gh_index = tokens.index("gh")
        index = tokens.index("create", tokens.index("pr", gh_index + 1) + 1) + 1
    except ValueError:
        return None
    before = tokens[gh_index + 1:index - 1]
    heads: list[str] = []
    unknown: list[str] = []
    draft = False
    tail = tokens[index:]
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "--":
            break
        if token.startswith("--"):
            flag, eq, value = token.partition("=")
            if flag not in _GH_CREATE_VALUE_LONG | _GH_CREATE_BOOL_LONG:
                unknown.append(token)
                continue
            if flag in _GH_CREATE_VALUE_LONG and not eq:
                if index >= len(tokens):
                    raise ValueError(f"`gh pr create {flag}` has no value")
                value = tokens[index]
                index += 1
            if flag == "--head":
                heads.append(value)
            elif flag == "--draft":
                draft = not eq or value in _GH_BOOL_TRUE
            continue
        if not token.startswith("-") or token == "-":
            continue
        for position, letter in enumerate(token[1:], start=1):
            if letter == "d" and token[position + 1:position + 2] == "=":
                draft = token[position + 2:] in _GH_BOOL_TRUE
                break
            if letter == "d":
                draft = True
            if letter in _GH_CREATE_VALUE_SHORT:
                value = token[position + 1:]
                if not value:
                    if index >= len(tokens):
                        raise ValueError(f"`gh pr create -{letter}` has no value")
                    value = tokens[index]
                    index += 1
                if letter == "H":
                    heads.append(value[1:] if value.startswith("=") else value)
                break
            if letter not in _GH_CREATE_BOOL_SHORT:
                unknown.append(token)
                break
    return before, heads, unknown, draft, tail


def gh_create_head(tokens: list[str]) -> str | None:
    """The branch named by `--head` / `-H` in a `gh pr create` segment; None when none is named.
    Raises when the value cannot be read as one plain local branch name."""
    flags = _gh_create_flags(tokens)
    if flags is None:
        return None
    before, heads, unknown, _draft, tail = flags
    # gh's flag parser also reads a flag placed before `create` (`gh pr --head=b create`), which
    # this reader does not model; a head flag there is refused rather than skipped.
    if any(_GH_HEAD_LIKE.match(token) for token in before):
        raise ValueError("put --head after `gh pr create`; a head flag before `create` cannot be "
                         "read, so no receipt can be bound to it")
    if unknown and any(_GH_HEAD_LIKE.match(token) for token in tail):
        raise ValueError(f"cannot read which branch `gh pr create` names: {unknown[0]!r} is not a "
                         "flag this gate knows, and it may take the next word as its value")
    if not heads:
        return None
    if len(set(heads)) != 1:
        raise ValueError(f"`gh pr create` names more than one --head ({', '.join(heads)})")
    head = heads[0]
    if not head or ":" in head or head.startswith("-"):
        raise ValueError(f"--head {head!r} is not a local branch of this repository; the receipt "
                         "is checked only for a branch checked out in one of its worktrees")
    return head


def head_branch_worktree(branch: str, current: str) -> str:
    """The worktree of `current`'s repository that has `branch` checked out, else refuse."""
    listing = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=current,
                             text=True, capture_output=True, check=False)
    if listing.returncode:
        raise ValueError(f"cannot list the worktrees of {current} to find --head {branch!r}: "
                         f"{(listing.stderr or '').strip()[:200]}")
    path = None
    for line in listing.stdout.splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line == f"branch refs/heads/{branch}" and path:
            return str(Path(path).resolve())
    raise ValueError(
        f"--head {branch!r} is not checked out in any worktree of this repository, so no receipt "
        f"can be bound to it; check it out in a worktree and run `gh pr create` from there")


def release_targets(command: str, default: str | None = None) -> list[str | None]:
    current = str(Path(default or os.getcwd()).expanduser().resolve())
    segments = shell_segments(command)
    if len(segments) != 1:
        return []
    tokens = segments[0]
    if any(token in {"cd", "pushd", "popd"} or token.startswith("(") for token in tokens):
        return []
    action = gh_pr_action(tokens)
    if action == "create":
        head = gh_create_head(tokens)
        return [current if head is None else head_branch_worktree(head, current)]
    if action in RELEASE_ACTIONS | UPDATE_ACTIONS:
        return [current]
    if "git" in tokens and "push" in tokens:
        try:
            index = tokens.index("-C", tokens.index("git") + 1)
            candidate = Path(tokens[index + 1]).expanduser()
            return [str((candidate if candidate.is_absolute() else Path(current) / candidate).resolve())]
        except (ValueError, IndexError):
            return [current]
    return []


PR_HISTORY_LIMIT = 200
PR_STATES = ("OPEN", "CLOSED", "MERGED")


def pre_push_branches(path: str | Path) -> list[str]:
    """The destination branches named in the ref lines git hands its pre-push hook.

    `git push origin HEAD:other` publishes to `other`, which the checked-out branch name
    does not show (UNI-3381). A deletion (all-zero local sha) publishes nothing and is
    skipped; refs outside refs/heads/* are not branches. A line that is not four fields
    (two hex shas, a refs/ destination) is unreadable and refuses, never "nothing to check"."""
    names = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if (len(parts) != 4 or not parts[2].startswith("refs/")
                or not all(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha)
                           for sha in (parts[1], parts[3]))):
            raise ValueError(f"unreadable pre-push ref line: {line[:200]!r}")
        _local_ref, local_sha, remote_ref, _remote_sha = parts
        if remote_ref.startswith("refs/heads/") and set(local_sha) != {"0"}:
            names.append(remote_ref[len("refs/heads/"):])
    return names


def pre_push_refs(path: str | Path, remote: str) -> list[str] | None:
    """Every ref the push publishes, in full and tags included (deletions skipped); None when
    it goes anywhere but origin. Read after pre_push_branches, which refuses a line that is
    not four fields."""
    if not pushes_to_origin(Path.cwd(), [remote]):
        return None
    fields = [line.split() for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    return [parts[2] for parts in fields if set(parts[1]) != {"0"}]


def pre_push_commits(path: str | Path) -> list[str]:
    """The commit-ish of every ref git's pre-push hook says will be published (deletions
    skipped). Same line grammar as pre_push_branches; an unreadable line refuses."""
    shas = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if (len(parts) != 4 or not parts[2].startswith("refs/")
                or not all(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha)
                           for sha in (parts[1], parts[3]))):
            raise ValueError(f"unreadable pre-push ref line: {line[:200]!r}")
        if set(parts[1]) != {"0"}:
            shas.append(parts[1])
    return shas


def ensure_branch_not_reused(root: Path, destinations: list[str] | tuple[str, ...] = ()) -> None:
    """Refuse a branch whose name a CLOSED or MERGED pull request already used.

    The one owner of this rule. It runs when a receipt is issued, when a PR is created AND,
    since 13/11/2026, inside verify_receipt, which is what every push consults (the
    PreToolUse hook and git's pre-push hook). Before that a receipt issued while the PR was
    open still passed after the PR merged: skills-library PR 212's branch was re-created on
    GitHub on 12/11 by exactly that push (card 1PCT-PUSH-GATE-ALLOWS-PUSH-TO-A-MERGED-PULL-
    REQUEST-BRANCH). The question is asked of GitHub by head NAME, so a merged PR whose branch
    GitHub has already deleted still refuses. A read that fails or does not parse is UNKNOWN
    and refuses; it is never treated as "no prior PR".

    UNI-3381: `destinations` are the branches a push actually publishes to (from git's
    pre-push ref lines); each is checked as well as the checked-out branch. An entry that is
    not an object, or a state outside OPEN/CLOSED/MERGED, is UNKNOWN and refuses. A full
    page of PR_HISTORY_LIMIT results may hide older matches, so it refuses too."""
    for branch in dict.fromkeys([run_git("symbolic-ref", "--short", "HEAD", cwd=root),
                                 *destinations]):
        _ensure_one_branch_not_reused(root, branch)


def _ensure_one_branch_not_reused(root: Path, branch: str) -> None:
    used = retiring_prs(branch_pr_history(root, branch))
    if used:
        found = ", ".join(f"#{item.get('number')} {item.get('state')}" for item in used[:5])
        raise ValueError(f"branch {branch!r} was used by a closed, merged or superseded PR "
                         f"({found}); push from a new branch instead")


def retiring_prs(prior: list[dict]) -> list[dict]:
    """The pull requests in `prior` (from branch_pr_history) that retire their head branch:
    CLOSED, MERGED, or carrying a merge time. A non-empty answer is what makes
    ensure_branch_not_reused refuse; release_precheck asks the same question (UNI-3946)."""
    return [item for item in prior
            if item.get("state") in ("CLOSED", "MERGED") or item.get("mergedAt")]


def branch_pr_history(root: Path, branch: str) -> list[dict]:
    """Every pull request GitHub lists with head `branch`, each an object whose state is OPEN,
    CLOSED or MERGED. A read that fails, does not parse, or fills a whole page is UNKNOWN and
    raises ValueError; it is never returned as "no prior PR"."""
    result = subprocess.run(
        ["gh", "pr", "list", "--head", branch, "--state", "all",
         "--limit", str(PR_HISTORY_LIMIT), "--json", "number,state,mergedAt"],
        cwd=root, text=True, capture_output=True, check=False,
    )
    detail = (result.stderr or "").strip().splitlines()[-1:] or [f"exit {result.returncode}"]
    if result.returncode:
        raise ValueError(f"could not verify prior PR history for branch {branch!r} "
                         f"(UNKNOWN, refused): {detail[0][:200]}")
    try:
        prior = json.loads(result.stdout)
        if not isinstance(prior, list):
            raise ValueError("not a list")
        if any(not isinstance(item, dict) or item.get("state") not in PR_STATES
               for item in prior):
            raise ValueError("an entry is not a PR with state OPEN, CLOSED or MERGED")
        if len(prior) >= PR_HISTORY_LIMIT:
            raise ValueError(f"{len(prior)} results reached the limit of {PR_HISTORY_LIMIT}; "
                             "older PRs may be missing")
    except ValueError as exc:
        raise ValueError(f"could not verify prior PR history for branch {branch!r} "
                         f"(UNKNOWN, refused): gh output not usable ({exc})") from None
    return prior


def parse_time(value: str, label: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"invalid {label} timestamp") from exc
    if parsed.tzinfo is None or datetime.now(timezone.utc) - parsed > MAX_AGE:
        raise ValueError(f"{label} evidence is stale")
    return parsed


def _repo_paths():
    """Path identity has one owner (repo_paths.py, UNI-3950); loaded beside this file."""
    spec = importlib.util.spec_from_file_location(
        "repo_paths_for_gate", Path(__file__).resolve().parent / "repo_paths.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def changed_files(root: Path, base: str, head: str) -> set[str]:
    """The two-dot changed set, by the SAME definition has_content_delta uses.

    Computed here rather than read from the report: a ledger the report also
    supplies its own denominator for is the seven-dimensions bug again.

    NUL-delimited and exact (UNI-3950): the text listing was stripped as a whole and
    line by line, which turned ` one.py` into `one.py`, and C-quoted non-ASCII names.
    """
    merge_base = merge_base_of(root, base, head)
    command = ["git", *_repo_paths().git_diff("--name-only", "-z", merge_base, head)]
    proc = subprocess.run(command, cwd=root, capture_output=True, check=False)
    if proc.returncode:
        raise RuntimeError(f"{shlex.join(command)} failed (exit {proc.returncode}), stderr: "
                           + (proc.stderr.decode("utf-8", "replace").strip() or "<empty>"))
    return set(_repo_paths().nul_paths(proc.stdout))


def check_review_checklist(review: dict) -> None:
    """Every obligation answered, with the evidence that answered it."""
    items = review.get("checklist")
    if not isinstance(items, list):
        raise ValueError(
            "schema 2 review has no `checklist` list. PASS is an enumerable "
            f"checklist, not an absence of findings; required ids: "
            f"{sorted(REVIEW_CHECKLIST)}")
    seen = {}
    for entry in items:
        if not isinstance(entry, dict):
            raise ValueError(f"checklist entry is not an object: {entry!r}")
        seen[str(entry.get("id", "")).strip()] = entry

    missing = sorted(set(REVIEW_CHECKLIST) - set(seen))
    unknown = sorted(set(seen) - set(REVIEW_CHECKLIST))
    if missing:
        raise ValueError(f"checklist omits required items: {missing}")
    if unknown:
        raise ValueError(f"checklist carries unknown items: {unknown}")

    for item_id, entry in sorted(seen.items()):
        verdict = str(entry.get("verdict", "")).strip()
        if verdict not in CHECKLIST_VERDICTS:
            raise ValueError(
                f"checklist item {item_id!r} verdict {verdict!r} is not one of "
                f"{sorted(CHECKLIST_VERDICTS)} — a FAIL here is a blocking "
                "finding, and an unanswered item is not a PASS")
        if not str(entry.get("evidence", "")).strip():
            raise ValueError(
                f"checklist item {item_id!r} has no evidence. What discharges "
                f"it: {REVIEW_CHECKLIST[item_id]}")
        if verdict == "N/A" and not str(entry.get("reason", "")).strip():
            raise ValueError(
                f"checklist item {item_id!r} is N/A without a reason")

    if review.get("verdict") == "PASS":
        problem = unfinished_checklist_problem(
            {i: str(e.get("verdict", "")).strip() for i, e in seen.items()})
        if problem:
            raise ValueError(problem)

    mutation = seen["mutation-control"]
    if str(mutation.get("verdict", "")).strip() == "PASS":
        problem = mutant_record_problem(mutation, coverage_paths(review),
                                        str(review.get("reviewer_agent", "")))
        if problem:
            raise ValueError(problem)


def coverage_paths(review: dict) -> set[str]:
    """Every path the report's coverage ledger names. check_review_coverage separately
    proves that ledger equals the real changed set, so a mutant whose file is in it is a
    mutant of this diff."""
    coverage = review.get("coverage") if isinstance(review.get("coverage"), dict) else {}
    paths = {str(p) for p in (coverage.get("reviewed") or [])}
    for entry in coverage.get("not_reviewed") or []:
        if isinstance(entry, dict):
            paths.add(str(entry.get("path", "")))
    return paths


def mutant_record_problem(entry: dict, changed: set[str], reviewer: str) -> str | None:
    """Why a mutation-control PASS's `mutants` record cannot discharge it, or None."""
    mutants = entry.get("mutants")
    if not isinstance(mutants, list) or not mutants:
        return ("mutation-control PASS carries no `mutants` record. Since RA-7876 prose "
                "alone does not discharge it; a report written before that rule needs a "
                "fresh review. Each mutant: file, planted, test_command, exit_under_mutant "
                "(non-zero int), exit_restored (0). If no mutant was run, answer N/A with "
                "a reason.")
    if reviewer.strip().lower().startswith(REASONING_ONLY_LANES):
        return (f"mutation-control PASS with a `mutants` record from reasoning-only lane "
                f"{reviewer!r}: that lane has no shell and cannot run a mutant, so the "
                "record cannot describe a real run. It must answer N/A with a reason.")
    for i, mutant in enumerate(mutants):
        if not isinstance(mutant, dict):
            return f"mutants[{i}] is not an object"
        for field in MUTANT_TEXT_FIELDS:
            value = mutant.get(field)
            if not isinstance(value, str) or not value.strip():
                return (f"mutants[{i}].{field} must be a non-empty string "
                        f"(got {type(value).__name__} {json.dumps(value)})")
        for field in ("exit_under_mutant", "exit_restored"):
            value = mutant.get(field)
            # `type is int`, not isinstance: JSON true/false are Python bools, and bool is
            # an int subclass, so `true`/`false` would pass as 1 and 0.
            if type(value) is not int:
                return (f"mutants[{i}].{field} must be an integer exit code "
                        f"(got {type(value).__name__} {json.dumps(value)})")
        if mutant["exit_under_mutant"] == 0:
            return (f"mutants[{i}].exit_under_mutant must be non-zero: a test that passes "
                    "under the mutant did not catch it")
        if mutant["exit_restored"] != 0:
            return (f"mutants[{i}].exit_restored must be 0: the suite did not pass once the "
                    f"source was restored (got {mutant['exit_restored']})")
        if mutant["file"].strip() not in changed:
            return (f"mutants[{i}].file {mutant['file']!r} is not a file in this diff's "
                    "coverage ledger")
    return None


def name_tokens(name: object) -> list[str]:
    """An agent name as lower-case alphanumeric tokens: "Claude-Code" and "claude code" alike."""
    return re.findall(r"[a-z0-9]+", str(name).lower())


def reviewer_independence_problem(primary: str, reviewer: object) -> str | None:
    """Why `reviewer` is not an independent reviewer of work released by `primary`, else None.

    ONE OWNER of the rule (RA-7255). It was `reviewer == primary`, so against primary "claude"
    the names "claude-code", "Claude Code" and "claude (subagent of claude)" all passed, and
    SKILL.md step 4 forbids the implementing agent or its subagents. A name is compared by
    token, not by string: the reviewer is the same agent when any token of the primary's name
    is a token of the reviewer's, and a reviewer that calls itself a subagent is refused
    whatever else it says. Lane names (codex, cursor, minimax, deepseek, and each
    REASONING_ONLY_LANES entry as <lane>/<model>) share no token with "claude" or "codex",
    so they are unaffected.
    Named limit: this reads the NAME a report gives. A reviewer that lies about it is the
    report-authorship control's business (the runner, not the model, writes reviewer_agent)."""
    reviewer_tokens, primary_tokens = name_tokens(reviewer), name_tokens(primary)
    if not reviewer_tokens:
        return "reviewer must be a different independent agent"
    if not primary_tokens:
        return "primary agent has no name, so the reviewer's independence cannot be shown"
    if "subagent" in "".join(reviewer_tokens):
        return (f"reviewer {str(reviewer).strip()!r} is a subagent: a subagent of the "
                "implementing agent is not independent")
    shared = sorted(set(primary_tokens) & set(reviewer_tokens))
    if shared:
        return (f"reviewer {str(reviewer).strip()!r} shares the name {shared} with the "
                f"primary agent {primary!r}: not a different independent agent")
    # RA-9097: name_tokens splits on non-alphanumerics only, so a joined spelling
    # ("ClaudeCode") shares no whole token with "claude" yet is the same agent. A reviewer
    # token that starts with or contains a primary token of 4+ characters is refused too.
    joined = sorted({p for p in primary_tokens if len(p) >= 4
                     for r in reviewer_tokens if p in r})
    if joined:
        return (f"reviewer {str(reviewer).strip()!r} contains the name {joined} of the "
                f"primary agent {primary!r}: not a different independent agent")
    return None


# A line that signs a commit, and Cursor as a whole name in it ("Precursor" is not Cursor).
BUILDER_LINE_RE = re.compile(r"^(?:co-authored-by|made-with)\s*:(.*)$", re.I | re.M)
CURSOR_NAME_RE = re.compile(r"(?<![a-z0-9])cursor", re.I)


def cursor_built_problem(reviewer: object, root: Path, base: str, head: str) -> str | None:
    """Why a Cursor review cannot clear base..head because Cursor built part of it, else None.

    Cursor is the backup reviewer (founder, 26/12/2026), and --primary-agent can only name claude
    or codex, so reviewer_independence_problem never sees Cursor as the builder. The commits say
    so: Cursor signs them as author, committer, co-author or "Made-with". Folded lines are joined
    first, as git does, but every paragraph is read: git's own trailer parser reads only the last
    one, so a Claude signature below a Cursor one would hide it. Other text is not read, because a
    message that mentions the Cursor lane is not a Cursor build.
    Named limit: a Cursor commit with none of those four signatures is not recognised."""
    if "cursor" not in name_tokens(reviewer):
        return None
    log = run_git("log", "--format=%H%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%B%x1e", f"{base}..{head}", cwd=root)
    for row in filter(None, (r.strip() for r in log.split("\x1e"))):
        sha, *names, message = row.split("\x1f", 5)
        names += BUILDER_LINE_RE.findall(re.sub(r"\r?\n[ \t]+", " ", message))
        if any(CURSOR_NAME_RE.search(name) for name in names):
            return (f"commit {sha[:12]} was built by Cursor, so a Cursor review of it is not "
                    "independent: review this change with --lane codex")
    return None


def check_review_coverage(review: dict, changed: set[str]) -> list[str]:
    """The ledger must account for the real changed set. Returns not-reviewed paths."""
    coverage = review.get("coverage")
    if not isinstance(coverage, dict):
        raise ValueError("schema 2 review has no `coverage` object")
    paths = _repo_paths()
    reviewed = [paths.path_key(p) for p in (coverage.get("reviewed") or [])]
    skipped = coverage.get("not_reviewed") or []
    if not isinstance(skipped, list):
        raise ValueError("`coverage.not_reviewed` must be a list")

    skipped_paths = []
    for entry in skipped:
        if not isinstance(entry, dict):
            raise ValueError(f"not_reviewed entry is not an object: {entry!r}")
        path = paths.path_key(entry.get("path", ""))
        if not path:
            raise ValueError("a not_reviewed entry has no path")
        if not str(entry.get("reason", "")).strip():
            raise ValueError(f"not_reviewed {path!r} carries no reason")
        skipped_paths.append(path)

    # Exact keys (repo_paths): a name with stray whitespace is another path, not this one.
    reviewed_set = {p for p in reviewed if p}
    if changed and not reviewed_set:
        # RA-7255: every changed file in `not_reviewed` is a report that read nothing. A
        # count of zero is the one ratio that needs no threshold: a lockfile-heavy diff
        # legitimately skips most lines, but a reviewer that read no file cannot PASS one.
        raise ValueError(
            f"coverage.reviewed is empty for a diff of {len(changed)} changed file(s): a "
            "PASS that read no file is not a review. List the files actually read.")
    both = sorted(reviewed_set & set(skipped_paths))
    if both:
        # RA-9097: one file cannot be both read and not read; the ledger would claim a read
        # of a file the reviewer also declared it skipped.
        raise ValueError(
            f"coverage ledger lists {len(both)} path(s) as both reviewed and not_reviewed: "
            f"{both[:10]}{' ...' if len(both) > 10 else ''}. A file was either read or not.")
    accounted = reviewed_set | set(skipped_paths)
    unaccounted = sorted(changed - accounted)
    if unaccounted:
        raise ValueError(
            f"coverage ledger omits {len(unaccounted)} changed file(s): "
            f"{unaccounted[:10]}{' ...' if len(unaccounted) > 10 else ''}. "
            "A PASS must account for every file it released.")
    foreign = sorted(accounted - changed)
    if foreign:
        raise ValueError(
            f"coverage ledger names {len(foreign)} path(s) not in this diff: "
            f"{foreign[:10]}{' ...' if len(foreign) > 10 else ''}. "
            "A ledger from another head is not evidence for this one.")
    return sorted(skipped_paths)


def _not_blocking(review: dict) -> list:
    """Every finding a report files as not blocking, under either name a reviewer is taught:
    "warnings" (verdict) or "other_findings" (discover)."""
    found = []
    for name in ("warnings", "other_findings"):
        value = review.get(name) or []
        found += value if isinstance(value, list) else [value]
    return found


def misfiled_blocker(review: dict) -> str | None:
    """Why this PASS cannot stand: a finding filed as not blocking is not graded P2 or P3. None when
    all are. An allow-list, as in b2_review: a blocker with no grade, or written as plain text, must
    not pass either. The runner and the receipt both ask here (UNI-4315)."""
    for w in _not_blocking(review):
        grade = str(w.get("severity", "")).strip().upper() if isinstance(w, dict) else ""
        if grade not in ("P2", "P3"):
            return (f"verdict=PASS files a finding graded {grade or 'nothing'} as a warning: "
                    f"{(w.get('title') if isinstance(w, dict) else None) or w}. A warning says severity P2; "
                    "a P0 or P1 belongs in blocking_findings and makes the verdict FAIL")
    return None


# The title words what-blocks.md gives a fault the base already has. It goes on the owner's
# private list and never in the ticket, so it is told apart here, in one place. Found anywhere in
# the title: a reviewer may write "[P2] ALREADY ON MAIN", and a wrong match only keeps a fault private.
_ALREADY_ON_MAIN = re.compile(r"(?<![a-z0-9])already[\W_]+on[\W_]+main(?![a-z0-9])", re.I)


def already_on_main(finding) -> bool:
    title = finding.get("title") if isinstance(finding, dict) else finding
    return bool(_ALREADY_ON_MAIN.search(str(title or "")))


def without_main_label(title) -> str:
    return _ALREADY_ON_MAIN.sub(" ", str(title or ""))


def private_list_line(count: int) -> str:
    return f"{count} already on main: put on the owner's private list, never on GitHub"


def open_warnings(review: dict) -> list[str]:
    """The P2s of a report as lines for the builder, [] when it has none. They never block, so
    printing them is what stops a PASS from burying them (UNI-4315). The first line carries both
    counts, because bot_receipt sends only that line."""
    warnings = _not_blocking(review)
    if not warnings:
        return []
    private = sum(map(already_on_main, warnings))
    ticket = len(warnings) - private
    counts = [f"{ticket} non-blocking finding(s) need ONE ticket, linked in the PR body"] if ticket else []
    counts += [private_list_line(private)] if private else []
    return ["[P2] " + "; ".join(counts)] + [
        f"[P2]   {w.get('file', '?')}: {w.get('title') or w}" if isinstance(w, dict) else f"[P2]   {w}"
        for w in warnings]


def load_review(path: Path, primary: str, base: str, head: str, root: Path) -> dict:
    # utf-8-sig: codex on Windows writes the report with a BOM, and the runner moves those
    # bytes here unchanged. A BOM-less file reads the same (LIB-REVIEW-BOM-REGRESSED).
    review = json.loads(path.read_text(encoding="utf-8-sig"))
    # Discovery-first review (20/11/2026): a discover-mode report lists defects to fix; it
    # is never a release verdict. Allow-list, not deny-list: only an absent mode (reports
    # written before modes existed) or "verdict" is release evidence.
    mode = review.get("mode", "verdict")
    if mode != "verdict":
        raise ValueError(
            f"review report mode is {mode!r}, not 'verdict': a discovery sweep report is a "
            "defect list for the builder, never release evidence. Fix the list, then run ONE "
            "verdict round (independent_review.py --mode verdict) and issue on that report.")
    if review.get("schema") != REVIEW_SCHEMA:
        raise ValueError(
            f"review schema must be {REVIEW_SCHEMA} for a PASS (got "
            f"{review.get('schema')!r}). Schema 1 defined PASS as an absence of "
            "findings and could not distinguish a full read from a narrow one; "
            "a releasing verdict now carries `checklist` and `coverage`. Schema "
            "1 remains readable for a FAIL. Shape: "
            "references/reviewer-report-schema.md")
    if review.get("implementation_agent", "").lower() != primary.lower():
        raise ValueError("review implementation_agent does not match primary")
    problem = reviewer_independence_problem(primary, review.get("reviewer_agent", ""))
    if problem:
        raise ValueError(problem)
    if not str(review.get("reviewer_session_id", "")).strip():
        raise ValueError("reviewer_session_id is required")
    if review.get("base_sha") != base or review.get("head_sha") != head:
        raise ValueError("review is stale: base/head SHA mismatch")
    problem = cursor_built_problem(review.get("reviewer_agent", ""), root, base, head)
    if problem:
        raise ValueError(problem)
    if review.get("verdict") != "PASS" or review.get("blocking_findings") != []:
        raise ValueError(
            "independent review did not PASS cleanly: need verdict == \"PASS\" and "
            f"blocking_findings == [] (got verdict={review.get('verdict')!r}, "
            f"blocking_findings={'missing' if 'blocking_findings' not in review else review['blocking_findings']!r}). "
            "P2s belong in `warnings`, outside blocking_findings."
        )
    problem = misfiled_blocker(review)
    if problem:
        raise ValueError(problem)
    check_review_checklist(review)
    not_reviewed = check_review_coverage(review, changed_files(root, base, head))
    if not_reviewed:
        # Not a refusal — a PASS may legitimately skip a lockfile or a generated
        # artefact. But it is said out loud, every time, rather than living
        # silently inside a report nobody re-opens.
        print(f"PR release gate: this PASS declares {len(not_reviewed)} changed "
              f"file(s) NOT reviewed: {not_reviewed}", flush=True)
    for line in open_warnings(review):
        print(line, flush=True)
    parse_time(review.get("reviewed_at"), "review")
    return review


def load_engineering_gate():
    if not ENGINEERING_GATE.exists():
        raise ValueError(
            "repo has a tracked spec.md but the engineering gate validator is not installed"
        )
    loader = importlib.util.spec_from_file_location("engineering_gate", ENGINEERING_GATE)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    return module


def check_engineering_requirements(root: Path, base: str, head: str) -> None:
    """A spec this branch wrote or edited must carry an engineering.md the Senior Engineer signed.

    Scoped to the branch diff on purpose: new specs only, no retro-fit of the existing estate.
    Inert on repos with no spec, and on branches that did not touch one.
    """
    specs = [path for path in sorted(changed_files(root, base, head)) if Path(path).name == "spec.md" and (root / path).exists()]
    if not specs:
        return
    gate = load_engineering_gate()
    for spec in specs:
        artifact = (root / spec).parent / "engineering.md"
        try:
            gate.validate(artifact)
        except gate.Blocked as blocked:
            raise ValueError(f"engineering requirements not satisfied for {spec}: {blocked}") from blocked


def key() -> bytes:
    if not KEY_PATH.exists():
        raise ValueError("attestation key is not installed")
    return KEY_PATH.read_bytes()


def canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def sign(receipt: dict) -> str:
    return hmac.new(key(), canonical(receipt), hashlib.sha256).hexdigest()


# Variables git exports to its own hooks, every one of which redirects a `git` child at
# some OTHER repository. `git push` sets GIT_DIR, so re-running a suite from inside the
# push hook handed every git call in those tests the pushing repository instead of their
# own fixtures: two suites that had just passed came back 6/18 and 1 failure with 11
# errors, and the gate blocked a release that was in fact green. Reproduced directly —
# `GIT_DIR=... python3 <suite>` fails identically, and unset it passes.
# attest refuses every other GIT_* variable (see attest()).
# GIT_ASKPASS only names a credential-prompt program; it cannot choose the repository,
# config or objects git reads, and Claude Code shells always set it (RA-7791).
ATTEST_ALLOWED_GIT_VARS = frozenset({"GIT_EDITOR", "GIT_PAGER", "GIT_ASKPASS"})
_GIT_CONFIG_ENTRY = re.compile(r"GIT_CONFIG_(KEY|VALUE)_(0|[1-9][0-9]*)")


def _safe_config_key(key: str) -> bool:
    """True for a config key that cannot move the publication target.

    hook.* runs only Cloudroom's own hooks. core.quotepath only changes how paths print
    (Claude Code exports it on every shell, RA-8145). No other core.* key is safe:
    core.hooksPath, core.fsmonitor, core.worktree and similar run or redirect git."""
    k = key.lower()
    return k.startswith("hook.") or k == "core.quotepath"


def redirecting_env_names() -> list[str]:
    """Names of environment variables that could move the publication target.

    Every GIT_* is refused except the editor/pager/askpass trio and one narrow shape:
    the GIT_CONFIG_COUNT/KEY_n/VALUE_n triple that Cloudroom shells export for their
    own hooks. That triple passes only when COUNT is a canonical integer, the KEY_n and
    VALUE_n indices are exactly 0..COUNT-1, and every KEY_n is a safe key (see
    _safe_config_key: hook.* or core.quotepath; remote.*, url.*.insteadOf and other
    core.* keys can redirect git). Values are never read, except KEY_n, which holds a
    config key name, not a secret."""
    cfg = {n for n in os.environ if n == "GIT_CONFIG_COUNT" or _GIT_CONFIG_ENTRY.fullmatch(n)}
    allowed: set[str] = set()
    count = os.environ.get("GIT_CONFIG_COUNT")
    if count is not None and re.fullmatch(r"(0|[1-9][0-9]{0,3})", count):
        n = int(count)
        expected = {f"GIT_CONFIG_{kind}_{i}" for i in range(n) for kind in ("KEY", "VALUE")}
        if cfg - {"GIT_CONFIG_COUNT"} == expected and all(
                _safe_config_key(os.environ[f"GIT_CONFIG_KEY_{i}"]) for i in range(n)):
            allowed = cfg
    return sorted(
        name for name in os.environ
        if (name.startswith("GIT_") and name not in ATTEST_ALLOWED_GIT_VARS and name not in allowed)
        or name in ("GH_HOST", "GH_REPO")
    )

GIT_REDIRECT_VARS = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
    "GIT_PREFIX", "GIT_QUARANTINE_PATH", "GIT_CONFIG", "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM", "GIT_INDEX_VERSION",
)


def clean_test_env() -> dict:
    """The ambient environment minus anything that would redirect a `git` child.

    GIT_CONFIG_COUNT / GIT_CONFIG_KEY_n / GIT_CONFIG_VALUE_n inject config (for example
    url.*.insteadOf) into every git child, so they are stripped with the redirect list."""
    return {k: v for k, v in os.environ.items()
            if k not in GIT_REDIRECT_VARS and not k.startswith("GIT_CONFIG_")}


# Variables that change WHAT an install installs. CI's install step carries none of them, so a
# shell that exports one (NODE_ENV=production made `npm ci` skip every devDependency on the PC,
# 14/12/2026, UNI-4000) would provision an environment the checks then fail against. Every
# provisioning command takes this environment (the install, prisma generate, linked builds, and
# the review copy's install in independent_review). --test commands keep the ambient one, as before.
INSTALL_ENV_DROP = ("NODE_ENV",)


def provision_env() -> dict:
    """clean_test_env() minus the variables in INSTALL_ENV_DROP: the environment for provisioning."""
    return {k: v for k, v in clean_test_env().items() if k not in INSTALL_ENV_DROP}


def default_sigint() -> None:
    """preexec_fn: start the child with SIGINT at its default, as a GitHub runner does.

    A gate started with `nohup ... &` inherits SIGINT as SIG_IGN, and an ignored signal
    survives exec. Nine Pi-Dev-Ops tests that send a real Ctrl-C then failed on the Mac
    mini while the same head passed in the foreground (22/10/2026): the gate measured its
    launcher, not the candidate."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGQUIT, signal.SIG_DFL)  # `&` leaves it ignored too


def sigint_kwargs() -> dict:
    """The `preexec_fn` keyword for Popen, on the platforms that actually have it.

    `preexec_fn` exists only in CPython's POSIX branch. On Windows `Popen.__init__` raises
    `ValueError("preexec_fn is not supported on Windows platforms")` before it starts
    anything, so `provision()`, `issue()` and `verify_receipt()` each died on their first
    subprocess call and no receipt could be issued on a Windows host at all (observed
    02/11/2026 on the founder's PC: `provision` exited 2 having installed nothing).

    Nothing is weakened. What `default_sigint` defends against -- an ignored SIGINT
    inherited across fork/exec -- is POSIX behaviour that Windows does not have, so there is
    nothing to defend there. On POSIX the call is byte-for-byte what it was."""
    if os.name != "posix":
        return {}
    return {"preexec_fn": default_sigint}


def _host_bash():
    """scripts/host_bash.py, the one owner of how a bash command runs on Windows. Loaded by its
    absolute sibling path under a private name, for the reason given in _stdin_bytes."""
    path = Path(__file__).resolve().parent / "host_bash.py"
    spec = importlib.util.spec_from_file_location("host_bash_for_gate", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def pipefail_argv(command: str) -> list[str]:
    """The argv that runs one --test command with `pipefail`.

    RA-7254: `shell=True` is `/bin/sh -c`, and a pipeline's exit status there is the LAST
    stage's, so `false | cat` passed and a receipt could bind an exit code 0 to a check that
    had failed. `bash -o pipefail` makes any failing stage fail the command. bash is named,
    not assumed: a host without it refuses rather than quietly running the old way.

    UNI-4022: Windows used to keep `shell=True`, which is cmd.exe. It cannot read the POSIX
    quoting of the command `--affected-tests` records, so no receipt could be issued there,
    and with no pipefail it passed `false | cat`. It now runs the same bash line through Git
    Bash, so a --test command means the same thing on every host."""
    if os.name == "nt":
        helper = _host_bash()
        bash = helper.windows_bash()
        if not bash:
            raise ValueError("Git Bash is required to run a --test command on Windows (UNI-4022); "
                             "none was found, so the command was not run. Install Git for Windows")
        return [bash, "-o", "pipefail", "-c", helper.windows_command_word(command)]
    bash = shutil.which("bash") or ("/bin/bash" if os.access("/bin/bash", os.X_OK) else "")
    if not bash:
        raise ValueError("bash is required to run a --test command with pipefail (RA-7254); "
                         "none was found, so the command was not run")
    return [bash, "-o", "pipefail", "-c", command]


NO_OP_TESTS = frozenset({"true", ":", "exit 0", "exit"})


def _is_no_op_command(command: str) -> bool:
    """True when every part of `command` cannot fail (RA-9097). A trailing ` #` comment is
    dropped, then the command is split on `&&`, `||` and `;`; `true && true` and
    `true # placeholder` are no-ops, `pytest -q; true` has a real part and is not.
    Named limit: the ` #` and operator splits are textual and ignore quoting, so a quoted
    `&&` or ` #` is split too; that can only make a no-op look chained, never hide a real part."""
    text = re.split(r"(?:^|\s)#", command, maxsplit=1)[0]
    parts = [" ".join(part.split()).lower() for part in re.split(r"&&|\|\||;", text)]
    parts = [part for part in parts if part]
    return not parts or all(part in NO_OP_TESTS for part in parts)


def check_recorded_tests(tests: object) -> None:
    """The receipt's recorded results, read on EVERY verify, whether or not anything is run
    again (UNI-3566). A verify that runs nothing rests on these records alone, so they are an
    allow-list: at least one, each a real command with the integer exit code 0.

    RA-7254/RA-7255: "real" excludes a command that cannot fail by construction (NO_OP_TESTS),
    since a recorded exit code 0 from `true` verifies nothing. ONE owner: `issue` and
    `preflight` call this before any wait, `run_tests` before any run, `verify` on every read.
    Named limit: this is a list of the no-ops that need no analysis, not proof that every
    other command can fail; that judgement is the reviewer's (checklist: weakened-checks)."""
    if not isinstance(tests, list) or not tests or not all(
            isinstance(test, dict)
            and isinstance(test.get("command"), str) and test["command"].strip()
            and type(test.get("exit_code")) is int and test["exit_code"] == 0
            for test in tests):
        raise ValueError("receipt contains missing or failed tests")
    for test in tests:
        if _is_no_op_command(test["command"]):
            raise ValueError(
                f"verification command {test['command'].strip()!r} cannot fail, so its exit "
                "code 0 verifies nothing; pass the repository's real type-check, lint or "
                "test command")


def run_tests(root: Path, tests: list[dict], heavy_lock: dict | None = None) -> None:
    """Run each recorded command. `heavy_lock` ({path, timeout}, from a receipt issued under
    --heavy-lock) makes the pre-push re-run hold the same per-repo lock (UNI-3541): before,
    the re-run of the full suite raced every other holder and timed out."""
    check_recorded_tests(tests)
    for test in tests:
        command = test["command"].strip()
        print(f"PR release gate: running {command}", flush=True)
        argv = pipefail_argv(command)
        if heavy_lock:
            argv = [*heavy_lock_prefix(str(heavy_lock["path"]), float(heavy_lock["timeout"])),
                    *argv]
        env = clean_test_env()
        if heavy_lock:
            env[_affected_module().HELD_ENV] = str(Path(str(heavy_lock["path"])).expanduser())
        result = subprocess.run(argv, cwd=root, env=env, **sigint_kwargs())
        if heavy_lock and result.returncode == HEAVY_LOCK_BUSY_EXIT:
            raise ValueError(f"timed out waiting for the heavy lock {heavy_lock['path']}; "
                             f"no test ran: {command}")
        if result.returncode:
            raise ValueError(f"verification failed ({result.returncode}): {command}")


# --- provisioning --------------------------------------------------------------------------
# WHY THIS EXISTS. Step 3 used to run the repository's checks against whatever environment the
# shell happened to inherit, and an inherited environment is not the one CI measures. Observed
# 2026-08-16 in Synthex: `npm run type-check` on origin/main @ f6795c99 exited 1 with 90 errors
# on this host while the SAME commit was green in GitHub CI. Nothing was wrong with the commit.
# Two GENERATED artefacts were stale, from two different generators:
#
#   89 of the 90 errors  ->  node_modules/.prisma/client, absent until `prisma generate`.
#    the last 1 error    ->  packages/brand-config/dist, absent until that package is built.
#
# The second is the instructive one. `dist/` is gitignored, the package is pulled in with a
# `file:` spec and reparse-pointed into node_modules, and the root package.json declares no
# `workspaces` -- so `npm ci` alone does NOT rebuild it and no amount of reinstalling would
# have. A gate that reads a stale artefact reports the ENVIRONMENT, not the candidate.
#
# So this is a rule, not a pair of remembered commands: install the way the repo's own CI
# installs, run the declared generators, then build every locally-linked package whose built
# output a compiler would resolve -- all discovered by parsing the repo, none of it named here.
#
# It fails CLOSED in both directions. A provisioning step that fails raises, so a red gate can
# never be dressed up as green; and the Node assert refuses rather than repairing, because
# installing or switching a runtime is not a gate's job.
NODE_VERSION_FILE = ".node-version"
NODE_MAJOR = re.compile(r"(\d+)")
DEPENDENCY_FIELDS = ("dependencies", "devDependencies", "optionalDependencies")
FILE_SPEC = "file:"
# Fields through which a package publishes something a compiler resolves. A package with a
# build script but no declared entrypoint emits nothing the checks read, so building it would
# be busywork inside a release gate.
ENTRYPOINT_FIELDS = ("main", "module", "types", "typings", "exports")
# The package manager is DECLARED by the repository, never guessed at from what happens to be on
# PATH. `(invocation, flags this gate adds to make it reproducible)`. Estate reality checked
# 2026-08-16: Synthex and CARSI are npm, RestoreAssist and Authority-Site declare
# `packageManager: pnpm@9`, so a hardcoded `npm ci` would have blocked half of it on an install
# failure that says nothing whatever about the candidate.
#
# pnpm `--config.confirm-modules-purge=false`: when node_modules was made with a different store
# or layout, pnpm 9 asks "The modules directories will be removed and reinstalled from scratch.
# Proceed?". With no TTY it prints the question, installs NOTHING and exits 0, so provisioning
# reported success over a node_modules built for another lockfile (DR-NRPG deps-1016e,
# 2026-10-16). The flag makes it purge and reinstall instead.
FROZEN_INSTALLS = {
    "npm": ("npm ci", ()),
    "pnpm": ("pnpm install", ("--frozen-lockfile", "--config.confirm-modules-purge=false")),
}
LOCKFILE_MANAGERS = (
    ("package-lock.json", "npm"),
    ("npm-shrinkwrap.json", "npm"),
    ("pnpm-lock.yaml", "pnpm"),
    ("yarn.lock", "yarn"),
    ("bun.lockb", "bun"),
)


def read_manifest(path: Path) -> dict:
    """A `package.json` as a dict. Absent is empty; present-but-unreadable BLOCKS.

    Returning `{}` for a manifest that exists was a silent skip of exactly the kind this
    provisioning step was built to remove: a manifest that failed to parse declared no `file:`
    dependencies and no `engines`, so the gate provisioned nothing and said so cheerfully. Found
    here 2026-08-16 by a fixture whose `package.json` carried a UTF-8 BOM -- `utf-8` rejects the
    BOM, `utf-8-sig` accepts both, and either way an unreadable manifest is now a refusal.
    """
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {path}, so its declarations cannot be provisioned: {exc}")
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


def running_node_version() -> tuple[int, ...] | None:
    """`(major, minor, patch)` of the `node` on PATH, or None when there is no `node` to ask."""
    try:
        result = subprocess.run(["node", "--version"], text=True, capture_output=True, check=False)
    except OSError:
        return None
    if result.returncode:
        return None
    parts = tuple(int(x) for x in re.findall(r"\d+", result.stdout)[:3])
    return parts or None


def running_node_major() -> int | None:
    """The major of the `node` on PATH, or None when there is no `node` to ask."""
    version = running_node_version()
    return version[0] if version else None


# `.nvmrc` holds the version `nvm use` picks; most repos pin Node there, not in `.node-version`
# (UNI-3880). An alias such as `lts/iron` or `node` names no version this gate can match, so it
# is reported and not read: reading it as "any version" would be a silent pass.
NVMRC_FILE = ".nvmrc"


def declared_node_requirements(root: Path) -> list[tuple[str, str]]:
    """`[(source, spec)]` the repository itself declares. Nothing is inferred."""
    declared: list[tuple[str, str]] = []
    for name in (NODE_VERSION_FILE, NVMRC_FILE):
        pinned = root / name
        if not pinned.is_file():
            continue
        # utf-8-sig: a BOM otherwise survives into the refusal message as a stray glyph.
        value = pinned.read_text(encoding="utf-8-sig", errors="replace").strip()
        if value and NODE_MAJOR.search(value):
            declared.append((name, value))
        elif value:
            print(f"PR release gate: {name} names {value!r}, not a version; it is not "
                  "used to choose Node", flush=True)
    engines = read_manifest(root / "package.json").get("engines")
    if isinstance(engines, dict) and str(engines.get("node", "")).strip():
        declared.append(("package.json engines.node", str(engines["node"]).strip()))
    return declared


COMPARATOR = re.compile(r"^(>=|<=|>|<|=|\^|~)?v?(\d+(?:\.(?:\d+|[xX*]))*)")


def node_requirement_met(spec: str, version: int | tuple[int, ...]) -> bool:
    """Whether `version` satisfies `spec`: `||` separates alternatives, and inside one
    alternative every comparator must hold (UNI-3880).

    Reading `>=24.14.1 <25` as the floor alone admitted Node 26, so the push hook kept the
    wrong Node and 36 Unite-Group tests failed. Deliberately not full semver: a bare or `~`
    version still pins its major, `x` parts are wildcards, and a host version known only to
    its major compares on that prefix. `||` stays because RestoreAssist declares
    `"20.x || 22.x"`; reading only the first alternative refused a valid Node 22 host.
    """
    have = (version,) if isinstance(version, int) else tuple(version)
    return any(_alternative_met(part, have) for part in spec.split("||"))


def _alternative_met(spec: str, have: tuple[int, ...]) -> bool:
    tokens = re.sub(r"(>=|<=|>|<|=)\s+", r"\1", spec.strip()).split()
    return all(_comparator_met(token, have) for token in tokens)


def _comparator_met(token: str, have: tuple[int, ...]) -> bool:
    match = COMPARATOR.match(token)
    if not match:
        return True  # `*`, `latest`, words: no version is stated, so none is required
    op = match.group(1) or ""
    want = tuple(int(x) for x in re.findall(r"\d+", re.split(r"[xX*]", match.group(2))[0]))
    if op in ("", "=", "~"):
        return have[0] == want[0]
    cmp = _compare(have, want)
    if op == "^":
        return have[0] == want[0] and (cmp is None or cmp >= 0)
    if cmp is None:
        return True  # the host is known only to a shorter prefix and that prefix ties
    return {">=": cmp >= 0, ">": cmp > 0, "<=": cmp <= 0, "<": cmp < 0}[op]


def _compare(have: tuple[int, ...], want: tuple[int, ...]) -> int | None:
    """-1, 0 or 1 on the parts both state; None when the host's shorter prefix ties."""
    n = min(len(have), len(want))
    a, b = have[:n], want[:n]
    if a != b:
        return -1 if a < b else 1
    return None if len(have) < len(want) else 0


def node_version_problems(root: Path, version: int | tuple[int, ...] | None) -> list[str]:
    declared = declared_node_requirements(root)
    if not declared:
        return []
    if version is None:
        return [f"{source} requires Node {spec}, but no usable `node` is on PATH"
                for source, spec in declared]
    shown = ".".join(map(str, version)) if isinstance(version, tuple) else f"{version}.x"
    return [f"{source} requires Node {spec}, but this host is running Node {shown}"
            for source, spec in declared if not node_requirement_met(spec, version)]


def assert_node_version(root: Path) -> None:
    problems = node_version_problems(root, running_node_version())
    if not problems:
        return
    raise ValueError(
        "NODE VERSION MISMATCH -- refused before any lock or check: NO check has run, nothing "
        "was queued and NOTHING was skipped.\n  " + "\n  ".join(problems)
        + "\nNo installed Node matches either (looked in nvm and Homebrew). This gate picks an "
        "installed Node that matches but never installs one: install the declared version "
        "(e.g. `nvm install 22`), then run again."
    )


# Where an installed Node is looked for when the one on PATH does not match (UNI-3544). On
# 24/11/2026 RA-8592 waited about two hours for ra-heavy.lock and was then refused for running
# Node 24 against `engines.node: 20.x || 22.x`, while nvm held v22 on the same Mac. Builders
# had to remember to put it first on PATH, and kept forgetting.
NODE_SEARCH_GLOBS = (
    "~/.nvm/versions/node/*/bin/node",
    "/opt/homebrew/opt/node@*/bin/node",
    "/opt/homebrew/opt/node/bin/node",
    "/usr/local/opt/node@*/bin/node",
    # nvm-windows (11/12/2026, UNI-3867): Node 22 sat at C:\nvm\nvm\v22.23.3 on the PC and the
    # gate refused "NODE VERSION MISMATCH" because none of the globs above reach it. NVM_HOME
    # is the nvm-windows install folder; the second entry covers the default install path.
    "$NVM_HOME/v*/node.exe",
    "~/AppData/Roaming/nvm/v*/node.exe",
)


def installed_nodes() -> list[tuple[tuple[int, ...], Path]]:
    """`[(version, bin dir)]` for every Node found under NODE_SEARCH_GLOBS, newest first."""
    import glob
    found: dict[Path, tuple[int, ...]] = {}
    for pattern in NODE_SEARCH_GLOBS:
        if pattern.startswith("$"):
            # "$NAME/rest": search only when NAME is set. Only that variable is substituted, so a
            # set value that itself holds "$" (C:\tools\$nodes) is still searched, and an unset
            # one is never globbed as the literal text "$NAME" (review of f45a6510).
            name, _, rest = pattern[1:].partition("/")
            value = os.environ.get(name)
            if not value:
                continue
            # The folder is data: escape it so a name such as "[node]" is not read as glob
            # syntax; `rest` keeps its v* wildcard (PR 390 review).
            expanded = os.path.join(glob.escape(value), rest)
        else:
            expanded = os.path.expanduser(pattern)
        for binary in glob.glob(expanded):
            try:
                out = subprocess.run([binary, "--version"], text=True, capture_output=True,
                                     timeout=10).stdout
            except (OSError, subprocess.TimeoutExpired):
                continue
            version = tuple(int(x) for x in re.findall(r"\d+", out)[:3])
            if version:
                found.setdefault(Path(binary).resolve().parent, version)
    return sorted(((v, d) for d, v in found.items()), reverse=True)


def ensure_node(root: Path) -> Path | None:
    """Make every child of this process run on a Node the repository declares (UNI-3544).

    Runs in the cheap checks, before any lock, so a host with no matching Node is refused in
    seconds instead of after a queue wait. When the Node on PATH does not match and an
    installed one does, its bin directory goes first on this process's PATH, which
    provisioning, every --test command, the mirror and the child that runs under the heavy
    lock all inherit. It never installs anything. Returns the directory chosen, or None when
    PATH already matched."""
    if not node_version_problems(root, running_node_version()):
        return None
    for version, bin_dir in installed_nodes():
        if not node_version_problems(root, version):
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
            print(f"PR release gate: using Node {'.'.join(map(str, version))} from {bin_dir} "
                  "(the declared version; the Node on PATH did not match)", flush=True)
            return bin_dir
    assert_node_version(root)  # raises: no installed Node matches
    return None


def declared_package_manager(root: Path) -> tuple[str, str]:
    """`(manager, where it said so)`. The corepack field first, then the committed lockfile."""
    declared = str(read_manifest(root / "package.json").get("packageManager", "")).strip()
    if declared:
        return declared.split("@", 1)[0].lower(), "package.json packageManager"
    for lockfile, manager in LOCKFILE_MANAGERS:
        if (root / lockfile).is_file():
            return manager, lockfile
    return "", "no packageManager field and no lockfile at the repository root"


def workflow_flags(root: Path, invocation: str) -> tuple[str, ...]:
    """Flags this repository's OWN workflows pass to `invocation`.

    Read from `.github/workflows/` rather than hardcoded, because they are a property of the
    repo -- Synthex cannot install without `--legacy-peer-deps`, most repos need nothing. Most
    frequent spelling wins, ties broken lexicographically, so the answer is deterministic.
    """
    pattern = re.compile(r"\b" + r"\s+".join(map(re.escape, invocation.split())) + r"\b([^\n\r#]*)")
    counts: Counter[tuple[str, ...]] = Counter()
    for suffix in ("*.yml", "*.yaml"):
        for workflow in sorted((root / ".github" / "workflows").glob(suffix)):
            try:
                text = workflow.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for tail in pattern.findall(text):
                head = re.split(r"[;&|]", tail)[0]
                counts[tuple(token for token in head.split() if token.startswith("-"))] += 1
    if not counts:
        return ()
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[0][0]


def install_command(root: Path) -> str:
    manager, source = declared_package_manager(root)
    if not manager:
        raise ValueError(
            f"cannot provision {root}: {source}. This step will not guess one -- declare it "
            "with `packageManager`, or commit the lockfile, so the install is reproducible."
        )
    if manager not in FROZEN_INSTALLS:
        raise ValueError(
            f"cannot provision {root}: {source} declares {manager}, and this step installs "
            f"only {sorted(FROZEN_INSTALLS)} reproducibly. Teach it {manager} rather than "
            "letting checks run against an environment nobody established."
        )
    invocation, frozen = FROZEN_INSTALLS[manager]
    flags = list(frozen)
    for flag in workflow_flags(root, invocation):
        if flag not in flags:
            flags.append(flag)
    return " ".join((invocation, *flags))


def linked_package_dirs(root: Path) -> list[Path]:
    """Directories the root manifest pulls in with a `file:` spec, in declaration order."""
    manifest = read_manifest(root / "package.json")
    dirs: list[Path] = []
    for field in DEPENDENCY_FIELDS:
        section = manifest.get(field)
        if not isinstance(section, dict):
            continue
        for spec in section.values():
            if not isinstance(spec, str) or not spec.startswith(FILE_SPEC):
                continue
            target = (root / spec[len(FILE_SPEC):]).resolve()
            if target.is_dir() and target not in dirs:
                dirs.append(target)
    return dirs


def declares_entrypoint(value) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(declares_entrypoint(item) for item in value.values())
    if isinstance(value, list):
        return any(declares_entrypoint(item) for item in value)
    return False


def provision_steps(root: Path) -> list[tuple[Path, str]]:
    """Every command that must run before any check, in order. Pure -- nothing executes."""
    if not (root / "package.json").is_file():
        return []
    steps = [(root, install_command(root))]
    # One path literal, never the tool's name quoted on its own: the database write gate
    # refuses any script holding a migration tool's bare name, since it cannot follow a
    # value to where it runs (UNI-3860).
    if (root / "prisma/schema.prisma").is_file():
        steps.append((root, "npx prisma generate"))
    for package in linked_package_dirs(root):
        manifest = read_manifest(package / "package.json")
        scripts = manifest.get("scripts")
        if not isinstance(scripts, dict) or not str(scripts.get("build", "")).strip():
            continue
        if not any(declares_entrypoint(manifest.get(field)) for field in ENTRYPOINT_FIELDS):
            continue
        steps.append((package, "npm run build"))
    return steps


def provision(root: Path) -> None:
    """Establish every generated artefact the checks read, before any check runs."""
    ensure_node(root)
    steps = provision_steps(root)
    for cwd, command in steps:
        print(f"PR release gate: provisioning `{command}` in {cwd}", flush=True)
        result = subprocess.run(command, cwd=cwd, shell=True, env=provision_env(),
                                **sigint_kwargs())
        if result.returncode:
            raise ValueError(f"provisioning failed ({result.returncode}): `{command}` in {cwd}")
    print(f"PR release gate: provisioned {len(steps)} step(s) in {root}", flush=True)


def provision_root(path: str | None) -> Path:
    start = Path(path).expanduser().resolve() if path else Path(os.getcwd()).resolve()
    try:
        return Path(run_git("rev-parse", "--show-toplevel", cwd=start)).resolve()
    except Exception:
        return start


# --- review-start static precheck (UNI-3540) -----------------------------------------------
# WHY. On 23/11/2026 the CARSI GP-759 builder spent three Codex review rounds on commits that
# `issue` then refused in seconds, because `npm run lint` failed on two unused test helpers
# present since the first commit. The fix moved the head, so a fourth round only re-bound the
# verdict. A review round is the expensive step; lint and type-check are cheap and decide the
# receipt anyway. So independent_review.py and discovery_sweep.py call `static_precheck`
# before any lane runs. It is `issue`'s own path -- provision(), then run_tests() -- not a
# copy of it. `issue` takes its commands from --test; a review start takes the same strings
# from --static-check, or derives them from the scripts the root package.json declares, run
# with the package manager the repo declares (the same detection provision() uses).
STATIC_CHECK_SCRIPTS = (("type-check", "typecheck"), ("lint",))
STATIC_CHECK_RUNNERS = {"npm": "npm run", "pnpm": "pnpm run"}


def static_check_commands(root: Path) -> list[str] | None:
    """The type-check and lint commands the root package.json declares, in that order.

    None when there is no package.json (nothing to derive from); [] when it declares neither
    script (Unite-Group keeps them in apps/web, so the caller must name them). A manager this
    gate cannot run is refused rather than guessed, as install_command() does."""
    manifest = root / "package.json"
    if not manifest.is_file():
        return None
    scripts = read_manifest(manifest).get("scripts")
    scripts = scripts if isinstance(scripts, dict) else {}
    names = [next((n for n in spellings if str(scripts.get(n, "")).strip()), None)
             for spellings in STATIC_CHECK_SCRIPTS]
    names = [n for n in names if n]
    if not names:
        return []
    manager, source = declared_package_manager(root)
    if manager not in STATIC_CHECK_RUNNERS:
        raise ValueError(f"{source} declares {manager or 'no package manager'}, and the review "
                         f"precheck runs scripts only with {sorted(STATIC_CHECK_RUNNERS)}; pass "
                         "the commands with --static-check")
    return [f"{STATIC_CHECK_RUNNERS[manager]} {name}" for name in names]


def static_precheck(root: Path, head: str, commands: list[str]) -> None:
    """Run `commands` the way `issue` runs --test, on the exact head under review.

    Raises ValueError naming the failing command. The worktree must BE the head: lint reads
    files on disk, so a dirty tree or another commit would measure something else."""
    current = run_git("rev-parse", "HEAD", cwd=root)
    if current != head:
        raise ValueError(f"{root} is at {current}, not the head under review {head}; check "
                         "that commit out in the worktree and run again")
    if not clean(root):
        raise ValueError(f"{root} is not clean, so lint and type-check would read files that "
                         f"are not in {head}; commit or stash them and run again")
    provision(root)
    run_tests(root, [{"command": command, "exit_code": 0} for command in commands])


def persist_review_report(review_path: Path, head: str) -> Path:
    """Copy the reviewer's report to a stable location outside any worktree.

    The skill has the reviewer work in a disposable review worktree (step 4). Binding
    the receipt to that path directly meant routine cleanup of the worktree after
    `issue`/push silently deleted the only evidence a later `verify`/`gh pr ready` for
    that same head needed — the receipt could not tell "cleaned up" from "never
    reviewed" (RA-7534). Stored by store_evidence, so a later review of the same head is
    kept beside this one and never replaces it (RA-8698).
    """
    return store_evidence("reviews", head, review_path.read_bytes())


def store_evidence(kind: str, stem: str, data: bytes) -> Path:
    """Keep one piece of receipt evidence at STATE_DIR/<kind>/<stem>-<its sha256>.json.

    The one owner of how evidence a receipt points at is named on disk (RA-8698). A receipt
    names its review report and its ci-mirror report by absolute path and sha256, and
    verify re-reads both. While the name was the head alone, a second review or mirror run
    of the same head replaced the file an earlier receipt pointed at: on 28/11/2026 a
    builder session and the receipt runner both issued for one RestoreAssist head, and the
    first receipt then failed as "changed after receipt issue" though nobody had edited
    anything. The name now carries the content's own sha256, so different content cannot
    land on a name a receipt already holds, and the same content lands on the same name.

    A stored file is never written a second time. The copy is made under a temporary name
    and then LINKED to its final name, which fails when that name is taken instead of
    replacing it. A name that is taken must already hold these bytes; if it holds anything
    else the file was changed after it was stored, and the store refuses and leaves it
    alone. Replacing it would put the evidence back and let a receipt that verify is
    rightly refusing start to pass again.

    Nothing here loosens verify: a stored file that is edited afterwards no longer matches
    the sha256 inside the signed receipt and is refused exactly as before. A reader never
    sees half a file, because the name appears only once the copy is complete.
    """
    digest = hashlib.sha256(data).hexdigest()
    directory = STATE_DIR / kind
    directory.mkdir(parents=True, exist_ok=True)
    final = directory / f"{stem}-{digest}.json"
    tmp = _temp_copy(directory, data)
    try:
        os.link(tmp, final)
    except FileExistsError:
        if final.read_bytes() != data:
            raise ValueError(
                f"stored evidence {final} no longer matches the sha256 in its name: it was "
                f"changed after it was stored. It is left as it is, so any receipt that "
                f"points at it keeps failing verify. Run a new review or mirror, which "
                f"writes a new report, before issuing again.") from None
    finally:
        Path(tmp).unlink(missing_ok=True)
    return final


def _temp_copy(directory: Path, data: bytes) -> str:
    """`data` in a new file of its own in `directory`, mode 0600; the caller moves or
    links it into place and removes this name."""
    fd, tmp = tempfile.mkstemp(prefix=".evidence-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return tmp


def free_gb(paths: list[Path]) -> float:
    """Lowest free space across `paths`, each measured at its nearest existing ancestor.
    The run fills more than one place: $HOME, the repository and the state directory can
    sit on different volumes (the Mini keeps worktrees on external storage)."""
    lowest = math.inf
    for path in paths:
        probe = Path(path).expanduser().resolve()
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        lowest = min(lowest, shutil.disk_usage(probe).free / 1e9)
    return lowest


def disk_floor_problem(paths: list[Path]) -> tuple[float, str | None]:
    """(free GB, why this run must not start or None). ci_mirror.py carries the same rule."""
    raw = os.environ.get(MIN_FREE_ENV)
    try:
        floor = DEFAULT_MIN_FREE_GB if raw is None else float(raw)
    except ValueError:
        floor = math.nan
    free = free_gb(paths)
    # nan compares False with everything, so an unrefused nan would switch the floor off
    # without saying so. 0 is the explicit off switch.
    if not math.isfinite(floor) or floor < 0:
        return free, (f"{MIN_FREE_ENV}={raw!r} is not a usable floor (a finite number of "
                      "GB >= 0; 0 disables it). Refusing rather than guessing.")
    if free < floor:
        return free, (f"only {free:.1f} GB free, below the {floor:g} GB floor "
                      f"({MIN_FREE_ENV}). A run that starts this low dies mid-way, as on "
                      "02/10/2026; free space first.")
    return free, None


def _last_byte(fd: int, path: Path, size: int) -> bytes:
    """The ledger's final byte. Python on Windows has no os.pread, and every receipt failed
    there with "module 'os' has no attribute 'pread'" (UNI-3895). There the byte is read
    through a separate read-only handle, so the append descriptor's position never moves."""
    if hasattr(os, "pread"):
        return os.pread(fd, 1, size - 1)
    with open(path, "rb") as handle:
        handle.seek(size - 1)
        return handle.read(1)


LEDGER_LOCK_TIMEOUT = 60.0


@contextlib.contextmanager
def _ledger_lock(path: Path, timeout: float = LEDGER_LOCK_TIMEOUT):
    """Hold the ledger's append lock. On POSIX an O_APPEND write is atomic, so this does
    nothing. On Windows the C runtime emulates O_APPEND by seeking to the end and then
    writing, so two issuers could seek to one offset and the second record overwrote the
    first. There an exclusive byte lock on a sibling .lock file serialises the size check,
    the newline check and the write (PR 394 review)."""
    try:
        import msvcrt
    except ImportError:
        msvcrt = None
    if msvcrt is None:
        yield
        return
    lock_path = path.with_name(path.name + ".lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise OSError(f"ledger lock {lock_path} still held after {timeout:g}s")
                time.sleep(0.05)
        try:
            yield
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


def append_ledger(line: dict) -> Path:
    """Append one line to STATE_DIR/ledger.jsonl and never rewrite an earlier one.

    One os.write on an O_APPEND descriptor, under _ledger_lock on Windows, so concurrent
    issuers never interleave inside a line or overwrite one; a short write (ENOSPC) raises
    instead of leaving half a record for the next append to glue onto; a torn tail left by
    a killed run gets its newline first.
    """
    path = STATE_DIR / "ledger.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(line, sort_keys=True) + "\n").encode()
    with _ledger_lock(path):
        _append_locked(path, data)
    return path


def _append_locked(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        # The open mode only applies when the file is created; an existing ledger keeps
        # whatever it had, and the line carries the receipt signature. Windows has no
        # os.fchmod before Python 3.13, and a Unix mode means little there (UNI-3895).
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        size = os.fstat(fd).st_size
        if size and _last_byte(fd, path, size) != b"\n":
            data = b"\n" + data
        written = os.write(fd, data)
        if written != len(data):
            raise OSError(f"short write to {path}: {written} of {len(data)} bytes")
    finally:
        os.close(fd)


ADVISORY_MARKER = re.compile(r"[ \t]*#[ \t]*pr-release-gate:[ \t]*advisory[ \t]*")
ADVISORY_PASS = "PASS-ADVISORY-WARN"
# Raised whenever the rule gets stricter, so `verify` refuses a result judged under an older one.
ADVISORY_RULE = 2
# Every status a row may hold in a report that passes as advisory: FAIL (judged job by job) and
# what a plain mirror PASS may hold. An allow-list: UNAVAILABLE-host, CRASH, REFUSED-DISK, the
# retired SKIP-trigger and any status added later mean something was not proven, and refuse.
ADVISORY_ROW_STATUSES = frozenset({"FAIL", "PASS", "SKIP-filter", "SKIP-setup", "SKIP-exempt",
                                   "SKIP-test-gap", "WARN-runtime"})


def marked_advisory(workflow_text: str) -> bool:
    """Whether a workflow carries the marker in the comment and blank lines at its TOP.

    Nothing precedes that block, so no line in it can be text inside a YAML value (a
    `run: |` script, a quoted string); the rest of the file is never searched. splitlines
    breaks at every line break YAML knows, so none can hide content inside a "comment".
    Only space and tab are white space here, as in YAML: str.strip() drops more."""
    for line in workflow_text.splitlines():
        text = line.strip(" \t")
        if text and not text.startswith("#"):
            return False
        if ADVISORY_MARKER.fullmatch(line):
            return True
    return False


def mirror_failing_jobs(data: dict) -> set[tuple[str, str]]:
    """The (workflow file, job id) of every FAIL row in a mirror report."""
    return {(str(r.get("workflow")), str(r.get("job"))) for r in data.get("results", [])
            if r.get("status") == "FAIL"}


def advisory_report_failures(data: dict) -> set[tuple[str, str]]:
    """The failing jobs of a mirror report an advisory pass may rest on, else ValueError.

    The one owner of what the REPORT must show; `issue` and `verify` both call it."""
    rows = data.get("results")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("the report's rows cannot be read")
    unproven = sorted({str(r.get("status")) for r in rows
                       if str(r.get("status")) not in ADVISORY_ROW_STATUSES})
    if unproven:
        raise ValueError(f"the report holds work that was not proven: {', '.join(map(repr, unproven))}")
    failing = mirror_failing_jobs(data)
    if not failing or any(wf in ("-", "*") or job in ("-", "*") for wf, job in failing):
        raise ValueError("no job-level failure to judge")
    if not any(r.get("status") == "PASS" and (str(r.get("workflow")), str(r.get("job"))) not in failing
               for r in rows):
        raise ValueError("no other job passed, so nothing else was proven")
    return failing


def jobs_needing(workflow: dict, job_id: str) -> set[str]:
    """Every job that `needs:` this one, directly or through another job."""
    found: set[str] = set()
    while True:
        more = set()
        for other, job in (workflow.get("jobs") or {}).items():
            needs = job.get("needs") if isinstance(job, dict) else None
            needs = [needs] if isinstance(needs, str) else needs or []
            if str(other) not in found and {str(n) for n in needs} & (found | {job_id}):
                more.add(str(other))
        if not more:
            return found
        found |= more


def job_check_names(workflow: dict, job_id: str) -> set[str]:
    """Every GitHub check-run name this job can have, matrix-aware; ValueError if unknowable.

    A job's check name is its `name:` (else its id); a matrix job gets one run per combination,
    named from `name:` with `${{ matrix.k }}` filled in, or `<id> (v1, v2)` when it has none.
    `include`/`exclude` matrices, reusable-workflow jobs and any other expression in a name
    cannot be expanded here, so they are refused, never guessed."""
    job = (workflow.get("jobs") or {}).get(job_id)
    if not isinstance(job, dict) or "uses" in job:
        raise ValueError(f"job {job_id} is not a plain job in the workflow")
    name = job.get("name", job_id)
    if not isinstance(name, str) or not name:
        raise ValueError(f"job {job_id} has no usable name")
    strategy = job.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
    if matrix is None:
        if "${{" in name:
            raise ValueError(f"job {job_id} name {name!r} holds an expression")
        return {name}
    if not isinstance(matrix, dict) or not matrix or any(k in matrix for k in ("include", "exclude")):
        raise ValueError(f"job {job_id} matrix cannot be expanded")
    keys = list(matrix)
    if any(not isinstance(matrix[k], list) or not matrix[k] for k in keys):
        raise ValueError(f"job {job_id} matrix has a non-list axis")
    combos: list[list] = [[]]
    for k in keys:
        combos = [c + [v] for c in combos for v in matrix[k]]
    names = set()
    for combo in combos:
        values = dict(zip(keys, combo))
        if "name" not in job:
            names.add(f"{job_id} ({', '.join(str(v) for v in combo)})")
            continue
        filled = re.sub(r"\$\{\{\s*matrix\.([A-Za-z0-9_-]+)\s*\}\}",
                        lambda m: str(values[m.group(1)]) if m.group(1) in values else "\0", name)
        if "${{" in filled or "\0" in filled:
            raise ValueError(f"job {job_id} name {name!r} holds an expression other than matrix.*")
        names.add(filled)
    return names


def advisory_mirror_failures(root: Path, data: dict) -> list[list[str]]:
    """The failing mirror jobs, when ALL of them are advisory and some other job really passed.

    Founder ruling 02/12/2026: GitHub's own rule decides. A failing job is advisory only when
    (1) none of its check names is in publication_policy (the one owner of the required set,
    called here, never copied) and (2) its workflow's copy on the BASE branch carries
    `# pr-release-gate: advisory` in its top comment block (marked_advisory). The base copy is
    read from a freshly fetched origin/main, so a PR cannot exempt itself by editing its own
    workflow. Any doubt (a report row outside the allow-list, policy unreadable, name not
    mappable, workflow missing on base, a failure outside a job, an unmarked failing job, a job
    that needs a failing one and was not run, no other job that passed) raises ValueError and
    the caller keeps the block."""
    import yaml  # PyYAML, which `issue` already needs for the mirror itself

    failing = advisory_report_failures(data)
    repo = origin_github_repo(run_git("config", "--local", "--get", "remote.origin.url", cwd=root))
    required = {context for context, _ in publication_policy(root, repo)[0]}
    base = fetch_origin_main(root)
    for wf, job_id in sorted(failing):
        if "/" in wf or not wf.endswith((".yml", ".yaml")):
            raise ValueError(f"unexpected workflow name {wf!r}")
        path = f".github/workflows/{wf}"
        # The file's own bytes: run_git strips the text, and Python strips more than YAML does.
        base_text = subprocess.run(["git", "show", f"{base}:{path}"], cwd=root, check=True,
                                   capture_output=True).stdout.decode("utf-8")
        if not marked_advisory(base_text):
            raise ValueError(f"{wf} on the base branch is not marked advisory")
        # The job itself must exist on the base branch with the same check names, so a PR
        # cannot move a blocking job into a marked workflow or rename one to escape the policy.
        base_wf, head_wf = yaml.safe_load(base_text), yaml.safe_load((root / path).read_text(encoding="utf-8"))
        base_names = job_check_names(base_wf if isinstance(base_wf, dict) else {}, job_id)
        head_names = job_check_names(head_wf if isinstance(head_wf, dict) else {}, job_id)
        if base_names != head_names:
            raise ValueError(f"{wf} :: {job_id} has different check names on the base branch")
        if (base_names | head_names) & required:
            raise ValueError(f"{wf} :: {job_id} is a required check")
        # Once its needed job has failed, a dependent's `if:` can leave it unrun here, and one
        # that asks for `failure()` is a job GitHub WOULD run. Either way nothing is proven.
        dependents = jobs_needing(head_wf, job_id)
        unrun = sorted({str(r.get("job")) for r in data["results"] if r.get("status") == "SKIP-filter"
                        and str(r.get("workflow")) == wf and str(r.get("job")) in dependents})
        if unrun:
            raise ValueError(f"{wf} :: {', '.join(unrun)} needs the failing job {job_id} and was not run")
    return [list(item) for item in sorted(failing)]


def run_ci_mirror(root: Path, head: str, full_suite_gaps: list[str] | tuple = (),
                  stem: str | None = None, mirror_args: tuple[str, ...] = ()) -> dict:
    """Run every pull_request workflow's steps locally (ci_mirror.py) and bind the result.

    Founder, 19/09/2026: PR #782 passed this gate's recorded tests and reached him red,
    because the recorded tests were a subset of what GitHub runs. The subset was chosen by
    the session; the mirror is derived from the workflows, so it cannot be chosen smaller.

    `stem` and `mirror_args` are for the run on HEAD merged with main
    (verify_merged_with_main); the branch's own run keeps the defaults.

    The mirror writes its report into a folder made for this one run, so a report found
    there was written by this run: an earlier run's PASS for the same head cannot stand in
    for a run that wrote nothing, and two runs at once cannot read each other's report.
    The bytes are read once. A PASS is kept by store_evidence under a name that carries its
    own sha256, and that copy is what the receipt binds (RA-8698). A copy for a person to
    read is left at ci-mirror/<stem>.latest.json, which the messages below point at; the
    gate never reads it back and no receipt points at it. The pre-RA-8698 name,
    ci-mirror/<head>.json, is no longer written by this gate, so a receipt issued before
    the change keeps its evidence too.
    """
    stem = stem or head
    store = STATE_DIR / "ci-mirror"
    store.mkdir(parents=True, exist_ok=True)
    report = store / f"{stem}.latest.json"
    run_dir = Path(tempfile.mkdtemp(prefix=".run-", dir=store))
    working = run_dir / "report.json"
    # stderr is passed through as it arrives and kept for the messages below. Captured
    # whole, the mirror's queue position and overlong-holder warnings reached the session
    # only after the wait was over, which on 22/10/2026 was over an hour of silence.
    err_lines: list[str] = []
    gap_words = [w for name in full_suite_gaps for w in ("--full-suite-gap", name)]
    try:
        with subprocess.Popen([sys.executable, str(CI_MIRROR), "--repo", str(root), "--json", str(working),
                               *gap_words, *mirror_args],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as mirror:

            def pump() -> None:
                for line in mirror.stderr:
                    err_lines.append(line)
                    sys.stderr.write(line)
                    sys.stderr.flush()

            pumping = threading.Thread(target=pump, daemon=True)
            pumping.start()
            try:
                stdout = mirror.stdout.read()
                mirror.wait()
            except BaseException:
                # Stopped (SIGTERM as Ctrl-C, see mirror_in_clean_checkout): the mirror must
                # have ended before the caller removes the checkout it is running in.
                # Popen's own exit waits a quarter second on Ctrl-C and then leaves it running.
                _stop_mirror(mirror)
                raise
            pumping.join()
        raw = working.read_bytes() if working.exists() else None
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)
    proc = subprocess.CompletedProcess(mirror.args, mirror.returncode, stdout, "".join(err_lines))
    sys.stdout.write(proc.stdout[-4000:])
    # "A step failed" and "the mirror crashed" are different facts. Until 2026-09-23 one
    # sentence fused them and asserted the first, naming a report file that a crash never
    # wrote -- evidence pointed at, not produced. Meanwhile stderr was captured here and
    # thrown away, so the traceback that explained it was discarded. Check for the artefact
    # FIRST, so "see <path>" is only ever printed once the path is known to exist.
    if raw is None:
        raise ValueError(
            f"ci-mirror produced NO report for {head} (exit {proc.returncode}). It did not "
            f"reach a verdict, so nothing is known about whether a GitHub check would "
            f"fail. It crashed before writing its report:\n{proc.stderr.strip()[-1500:]}")
    tmp = _temp_copy(store, raw)
    try:
        os.replace(tmp, report)
    finally:
        Path(tmp).unlink(missing_ok=True)
    data = json.loads(raw)
    if data.get("verdict") == "REFUSED-DISK":
        # Checked before the exit code: a refusal exits 2 like a failing step, and the
        # sentence for that ("a GitHub PR check would fail") would be false here (RA-7876).
        detail = "".join(r.get("detail", "") for r in data.get("results", []))
        raise ValueError(f"ci-mirror refused to start for lack of disk, so nothing is known "
                         f"about {head}: {detail.strip()}")
    if data.get("verdict") == "CRASH":
        # The mirror wrote a report saying it DIED, not that a check failed. Those are
        # different facts and only one of them is about this head. Saying "a GitHub PR
        # check would fail" here is the gate asserting a verdict the mirror never reached.
        detail = "".join(r.get("detail", "") for r in data.get("results", []))
        raise ValueError(
            f"ci-mirror CRASHED before reaching a verdict on {head}. Nothing is known "
            f"about whether a GitHub check would fail. Fix the mirror, then re-run:\n"
            f"{detail.strip()[-1500:]}")
    if data.get("verdict") == "UNPROVEN-HOST":
        # Also checked before the exit code, and for the same reason as the two above:
        # the mirror exits non-zero here, but no step FAILED. Steps this machine cannot
        # attempt were declared unavailable on it, so their outcome is UNKNOWN and the
        # sentence below ("a GitHub PR check would fail") would assert something the
        # mirror never found. Either way no receipt is issued.
        detail = "; ".join(
            f'{r.get("workflow")} :: {r.get("job")} :: {r.get("step")} ({r.get("detail", "").splitlines()[0] if r.get("detail") else ""})'
            for r in data.get("results", []) if r.get("status") == "UNAVAILABLE-host")
        raise ValueError(
            f'ci-mirror could not attempt {data.get("host_unavailable")} step(s) on this '
            f'host ({(data.get("host") or {}).get("hostname")}, '
            f'{(data.get("host") or {}).get("platform")}), so whether a GitHub check would '
            f'fail on {head} is UNKNOWN, not failing. Nothing else FAILED. Run the mirror '
            f'on a host that can attempt them, or have the founder decide the gap: {detail}')
    advisory: list[list[str]] = []
    if proc.returncode != 0 and data.get("verdict") == "FAIL" and data.get("head_sha") == head:
        try:
            advisory = advisory_mirror_failures(root, data)
        except Exception as exc:  # noqa: BLE001 - any doubt keeps the block
            advisory = []
            sys.stderr.write(f"ci-mirror: failure kept as a block (not judged advisory): {exc}\n")
    if advisory:
        for r in data.get("results", []):
            if r.get("status") == "FAIL":
                sys.stderr.write(f"ci-mirror WARN (advisory check, not blocking): {r.get('workflow')} :: "
                                 f"{r.get('job')} :: {r.get('step')}: {r.get('detail')}\n")
        stored = store_evidence("ci-mirror", stem, raw)
        return {"report_path": str(stored), "report_sha256": hashlib.sha256(raw).hexdigest(),
                "verdict": ADVISORY_PASS, "advisory_rule": ADVISORY_RULE, "advisory_failures": advisory,
                "steps": len(data.get("results", [])),
                "full_suite": data.get("full_suite", True) is not False}
    if proc.returncode != 0:
        raise ValueError(f"ci-mirror FAILED: a GitHub PR check would fail on this head; see {report}")
    if data.get("head_sha") != head or data.get("verdict") != "PASS":
        raise ValueError(f"ci-mirror report does not show PASS for {head}")
    stored = store_evidence("ci-mirror", stem, raw)
    return {"report_path": str(stored), "report_sha256": hashlib.sha256(raw).hexdigest(),
            "verdict": "PASS", "steps": len(data.get("results", [])),
            "full_suite": data.get("full_suite", True) is not False}


FETCH_TIMEOUT_SECONDS = 300
MERGE_TREE_TIMEOUT_SECONDS = 300
MERGE_IDENTITY = {"GIT_AUTHOR_NAME": "pr-release-gate", "GIT_AUTHOR_EMAIL": "pr-release-gate@localhost",
                  "GIT_COMMITTER_NAME": "pr-release-gate", "GIT_COMMITTER_EMAIL": "pr-release-gate@localhost"}


def fetch_origin_main(root: Path) -> str:
    """Fetch origin's main and return the SHA fetched. The one place `issue` reads main.

    FETCH_HEAD is read rather than refs/remotes/origin/main because the git directory is
    shared by every worktree of the clone and another one may fetch in between; FETCH_HEAD
    is this worktree's own. A failed or timed-out fetch refuses: "could not look" is never
    read as "main has not moved"."""
    try:
        proc = subprocess.run(
            ["git", "fetch", "--quiet", "--no-tags", "origin", "+refs/heads/main:refs/remotes/origin/main"],
            cwd=root, capture_output=True, text=True, timeout=FETCH_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise ValueError(f"could not fetch origin main within {FETCH_TIMEOUT_SECONDS}s, so this "
                         "branch cannot be tested merged with current main (what GitHub's "
                         "pull_request run tests); nothing was queued and no --test command ran") from None
    if proc.returncode != 0:
        raise ValueError("could not fetch origin main, so this branch cannot be tested merged with "
                         "current main (what GitHub's pull_request run tests): "
                         f"{proc.stderr.strip()[-300:]}; nothing was queued and no --test command ran")
    return run_git("rev-parse", "--verify", "FETCH_HEAD^{commit}", cwd=root)


def merge_with_main(root: Path, head: str) -> dict:
    """HEAD merged with freshly fetched main, computed without touching any ref or file.

    Ledger kind 2, 24/11/2026 07:08Z: skills-library #289 passed `issue` (tests and mirror on
    the branch alone) and failed GitHub's required check, because GitHub's pull_request run
    tests the branch MERGED with main and main had added a test after the branch's base.
    `git merge-tree --write-tree` writes the merged tree as an object only: exit 0 clean,
    1 with conflicts (a tree OID on the first line, conflicted paths after it). Anything
    else, including an exit 1 with no tree (a bad revision), is an error and refuses."""
    main = fetch_origin_main(root)
    try:
        proc = subprocess.run(
            ["git", "merge-tree", "--write-tree", "--name-only", "--no-messages", main, head],
            cwd=root, capture_output=True, text=True, timeout=MERGE_TREE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise ValueError(f"git merge-tree did not finish within {MERGE_TREE_TIMEOUT_SECONDS}s merging "
                         f"this branch with main {main[:12]}; nothing was queued") from None
    lines = proc.stdout.splitlines()
    tree = lines[0].strip() if lines else ""
    if proc.returncode not in (0, 1) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree):
        raise ValueError(f"could not merge this branch with main {main[:12]} to test it as GitHub "
                         f"will (git merge-tree exit {proc.returncode}): {proc.stderr.strip()[-300:]}")
    if proc.returncode == 1:
        files = sorted({line.strip() for line in lines[1:] if line.strip()})
        raise ValueError(f"this branch conflicts with current main ({main[:12]}) in "
                         f"{', '.join(files) or 'unnamed paths'}. GitHub cannot run CI on a "
                         "conflicting PR. Rebuild the branch from current main or update it, then "
                         "run again; nothing was queued and no --test command ran")
    same = tree == run_git("rev-parse", f"{head}^{{tree}}", cwd=root)
    return {"main_sha": main, "merged_tree": tree, "same_as_head": same}


MIRROR_STOP_GRACE_SECONDS = 60


def _stop_mirror(mirror) -> None:
    """SIGTERM the mirror (it removes its own scratch on that), then SIGKILL after the grace."""
    if mirror.poll() is not None:
        return
    mirror.terminate()
    try:
        mirror.wait(timeout=MIRROR_STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        mirror.kill()
        mirror.wait()


def remove_temporary_worktree(root: Path, worktree: Path) -> None:
    """Remove a worktree this gate added, whatever state it is in; never raises."""
    subprocess.run(["git", "worktree", "remove", "--force", "--force", str(worktree)],
                   cwd=root, capture_output=True, text=True)
    if worktree.exists():
        shutil.rmtree(worktree, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=root, capture_output=True, text=True)


def mirror_in_clean_checkout(root: Path, commit: str, label: str, run) -> dict:
    """Check `commit` out detached in a temporary worktree, provision it, call `run(worktree)`
    and remove the worktree, on a crash as on a pass.

    The one owner of that rule for both mirror runs. GitHub's runner gets a fresh checkout of
    the commit; the installed checkout here carries gitignored files GitHub never has. On
    29/11/2026 (skills-library fix/config-audit-20261128, fifth receipt red) the branch's own
    mirror ran in `~/.claude` and `check-skill-fork.py` failed on four arkcli-* skills that
    were gitignored and installed there by other tooling: not in the tree at the head, not on
    main. The mirror removed only gitignored files a mirrored job WROTE; a file on disk before
    it started stayed. A clean checkout has neither. Nothing in the installed tree is touched.

    A killed run (queue job 62, 20/12/2026): about 9 GB of pr-gate-head-*/pr-gate-merged-*
    checkouts sat in the Mini's temp folder, because a queue time limit ends the gate with
    SIGTERM, whose default action skips every `finally`. While the checkout exists SIGTERM and
    SIGHUP now end the run as Ctrl-C does (ci_mirror's handler, the one owner of that rule),
    so the removal below runs and the run still fails. SIGKILL cannot be caught: the name
    carries this pid, and ci_mirror's stale sweep (SCRATCH_NAME) reclaims a dead run's
    checkout and never a live one's or one any process has open.
    """
    signals = _ci_mirror_module()
    main_thread = threading.current_thread() is threading.main_thread()
    held = signals._block_cleanup_signals() if main_thread else None
    try:
        scratch = Path(tempfile.mkdtemp(prefix=f"pr-gate-{label}-{os.getpid()}-"))
        (scratch / signals.GATE_OWNER_FILE).write_text(f"{os.getpid()}\n", encoding="ascii")
        replaced = signals.install_signal_handlers() if main_thread else {}
    except BaseException:
        signals._restore_signals(held)
        raise
    worktree = scratch / label
    stopped = False
    try:
        # Unblocked inside the try: a stop that arrived while blocked lands here, where the
        # cleanup below is already armed (review of e162def6).
        signals._restore_signals(held)
        added = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "worktree", "add", "--detach", "--quiet",
             str(worktree), commit], cwd=root, capture_output=True, text=True)
        if added.returncode != 0:
            raise ValueError(f"could not check out {commit[:12]} in a temporary worktree for the "
                             f"CI mirror: {added.stderr.strip()[-300:]}")
        provision(worktree)
        return run(worktree)
    except BaseException as exc:
        stopped = not isinstance(exc, Exception)  # a signal or Ctrl-C, not a failed step
        raise
    finally:
        try:
            if stopped and _still_in_use(signals, scratch):
                # Stopped while something (an orphaned step) may still use the checkout: leave
                # it. ci_mirror's sweep removes it once this pid is dead and nothing has it open.
                sys.stderr.write(f"PR release gate: stopped; {scratch} is still open in another "
                                 "process (or lsof could not say), so it was left for "
                                 "ci_mirror's stale sweep\n")
            else:
                remove_temporary_worktree(root, worktree)
                shutil.rmtree(scratch, ignore_errors=True)
                if scratch.exists():
                    sys.stderr.write(f"PR release gate: could not remove the temporary checkout "
                                     f"{scratch}; ci_mirror's stale sweep reclaims it once this "
                                     "run has ended\n")
        finally:
            signals.restore_signal_handlers(replaced)


def _still_in_use(signals, scratch: Path) -> bool:
    """True unless lsof positively shows nothing open, or as a cwd, under `scratch`."""
    held = signals.open_paths()
    if held is None:
        return True
    real = os.path.realpath(scratch)
    return any(h == real or h.startswith(real + os.sep) for h in held)


def _ci_mirror_module():
    """ci_mirror.py loaded beside this file, for its signal and scratch rules (one owner)."""
    spec = importlib.util.spec_from_file_location("ci_mirror_for_gate", CI_MIRROR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stated_parent(root: Path, head: str, branch: str, number: int) -> dict:
    """The open pull request this branch is built on, proven, or a refusal (UNI-4133).

    The one owner of the rule: `issue` asks before anything slow, and verify_receipt asks again
    for a receipt that names a parent, because the count stops describing this pull request once
    the parent moves, closes or merges. What it decides is ONE number the mirror hands the
    repository's own checks, github.event.pull_request.changed_files. The review range, the
    tests, the path filters and the merge with main never read it.

    The parent's receipt is the published status on its exact head, judged by the shared reader
    (pr_merge_ready.codex_blockers), so a repository that publishes none cannot use this."""
    def refusal(why: str) -> ValueError:
        return ValueError(f"parent pull request #{number} refused: {why}. No receipt can count "
                          "this branch's files against it")

    owner_repo = origin_github_repo(run_git("config", "--local", "--get", "remote.origin.url", cwd=root))
    published = origin_upstream_branch(root, branch)
    pull = _publication_api(f"repos/{owner_repo}/pulls/{number}", root)
    pull = pull if isinstance(pull, dict) else {}
    sides = {side: pull.get(side) if isinstance(pull.get(side), dict) else {} for side in ("head", "base")}
    sha, ref = sides["head"].get("sha"), sides["head"].get("ref")
    if (pull.get("number") != number or not isinstance(sha, str) or not SHA40.fullmatch(sha)
            or not isinstance(ref, str) or not ref):
        raise refusal("GitHub's answer does not name this pull request, its head and its branch")
    if pull.get("state") != "open" or pull.get("merged"):
        raise refusal("it is not open; once a parent has merged or closed, GitHub counts this "
                      "branch against main, so issue without --parent-pr")
    for side in sides.values():
        name = side["repo"].get("full_name") if isinstance(side.get("repo"), dict) else None
        if not isinstance(name, str) or name.casefold() != owner_repo.casefold():
            raise refusal(f"its head and base must both be in the same repository, {owner_repo}")
    if ref in (branch, published):
        raise refusal("it is this branch's own pull request, not one this branch is built on")
    if sha == head:
        raise refusal(f"its head {sha[:12]} is this branch's own head")
    if subprocess.run(["git", "merge-base", "--is-ancestor", sha, head], cwd=root,
                      capture_output=True).returncode:
        raise refusal(f"its head {sha[:12]} is not an ancestor of {head[:12]}, or is not in this "
                      "clone (git fetch origin); bring the parent's current head in first")
    statuses = _publication_api(f"repos/{owner_repo}/commits/{sha}/statuses?per_page=100", root)
    actor = _publication_api("user", root)
    if (not isinstance(statuses, list) or any(not isinstance(s, dict) for s in statuses)
            or not isinstance(actor, dict) or type(actor.get("id")) is not int):
        raise refusal("could not read its release receipt")
    hard, pending = _merge_ready_module().codex_blockers(
        {"headRefOid": sha, "publisherId": actor["id"],
         "receiptStatuses": [s for s in statuses if s.get("context") == RECEIPT_STATUS_CONTEXT]}, None)
    if hard or pending:
        raise refusal("its release receipt does not hold: " + "; ".join([*hard, *pending]))
    # GitHub's count follows the pull request's base, so one already open elsewhere has another.
    owner = owner_repo.split("/", 1)[0]
    mine = _publication_api(f"repos/{owner_repo}/pulls?state=open&per_page=100&head="
                            f"{owner}:{quote(published, safe='')}", root)
    if not isinstance(mine, list) or any(
            not isinstance(p, dict) or not isinstance(p.get("base"), dict) for p in mine):
        raise refusal("could not read this branch's own open pull requests")
    for other in mine:
        if other["base"].get("ref") != ref:
            raise refusal(f"this branch's pull request #{other.get('number')} is open against "
                          f"{other['base'].get('ref')!r}, not the parent's branch {ref!r}")
    return {"number": number, "head_sha": sha, "head_ref": ref}


def stacked_mirror_args(stacked_on: dict | None, head: str) -> tuple[str, ...]:
    """What both mirror runs are told about a stated parent: two commits, never a number."""
    return ("--stacked-parent", stacked_on["head_sha"], "--stacked-head", head) if stacked_on else ()


STACKED_NOT_CARRIED = ("a stacked receipt (--parent-pr) cannot follow an update-branch merge: the file "
                       "count was taken for the reviewed head; review and issue the new head")


def check_stacked_receipt(root: Path, head: str, receipt: dict) -> None:
    """The parent a receipt was counted against must still be exactly what it was at issue."""
    stacked = receipt.get("stacked_on")
    if stacked is None:
        return
    branch = run_git("symbolic-ref", "--short", "HEAD", cwd=root)
    if stated_parent(root, head, branch, stacked["number"]) != stacked:
        raise ValueError(f"parent pull request #{stacked['number']} changed since this receipt was "
                         "issued; re-issue it")


def check_create_base(receipt: dict, base: str | None) -> None:
    """A receipt that names a parent opens a pull request against that parent's branch only:
    against any other, GitHub's count is not the one the mirror checked. `base` None is a
    typed creation command, whose base this gate does not read."""
    stacked = receipt.get("stacked_on")
    if stacked and base != stacked["head_ref"]:
        raise ValueError(f"this receipt was issued on parent pull request #{stacked['number']}; open "
                         f"the pull request with pr_release_gate.py pr-create --base "
                         f"{shlex.quote(stacked['head_ref'])}")


def run_branch_mirror(root: Path, head: str, branch: str,
                      full_suite_gaps: list[str] | tuple = (),
                      stacked_on: dict | None = None) -> dict:
    """The branch's own CI mirror run, on a clean checkout of HEAD (see mirror_in_clean_checkout).

    HEAD is detached there, so the branch name GitHub's `github.head_ref` would carry is
    passed in; the report keeps its default name, the head, which the receipt binds."""
    print(f"PR release gate: running the CI mirror on a clean checkout of {head[:12]} (as "
          "GitHub's runner will; the installed tree may hold gitignored files it never has)",
          flush=True)
    return mirror_in_clean_checkout(
        root, head, "head",
        lambda worktree: run_ci_mirror(worktree, head, full_suite_gaps,
                                       mirror_args=("--head-ref", branch,
                                                    *stacked_mirror_args(stacked_on, head))))


def verify_merged_with_main(root: Path, head: str, branch: str, merge: dict,
                            full_suite_gaps: list[str] | tuple = (),
                            stacked_on: dict | None = None) -> dict:
    """Run the CI mirror on HEAD merged with main, as GitHub's pull_request run will.

    The cheaper sound case first: when the merged tree IS HEAD's tree (main already in the
    branch), the branch's own mirror run tested exactly these files, so nothing runs again.

    Otherwise the merge becomes a commit object (`git commit-tree`, parents main and HEAD,
    like GitHub's refs/pull/N/merge) checked out detached in a temporary worktree. No ref is
    created or moved and nothing is merged locally. The worktree is removed in `finally`,
    on a crash as on a pass. Only pull_request workflows run there: push workflows test the
    branch alone on GitHub too, and the branch run already mirrored them. The session's
    --test commands are not re-run: they may name the original worktree by absolute path or
    bind --base/--head, so in the merged tree they would silently test the branch again;
    the mirror is derived from the workflows GitHub will run."""
    main, tree = merge["main_sha"], merge["merged_tree"]
    if merge["same_as_head"]:
        print(f"PR release gate: HEAD merged with main {main[:12]} is HEAD's own tree; the "
              "mirror run above already tested it", flush=True)
        return {"main_sha": main, "merged_tree": tree, "verdict": "SAME-TREE"}
    commit = subprocess.run(
        ["git", "commit-tree", tree, "-p", main, "-p", head,
         "-m", f"pr-release-gate: {head[:12]} merged with main {main[:12]} (never referenced)"],
        cwd=root, capture_output=True, text=True, env={**os.environ, **MERGE_IDENTITY})
    if commit.returncode != 0:
        raise ValueError(f"could not build the merge of this branch with main {main[:12]}: "
                         f"{commit.stderr.strip()[-300:]}")
    merged = commit.stdout.strip()
    print(f"PR release gate: running the CI mirror on HEAD merged with main {main[:12]} "
          "(as GitHub's pull_request run will) in a temporary worktree", flush=True)

    def run(worktree: Path) -> dict:
        try:
            return run_ci_mirror(worktree, merged, full_suite_gaps,
                                 stem=f"{head}-merged-{main[:12]}",
                                 mirror_args=("--base", main, "--pull-request-only", "--head-ref", branch,
                                              *stacked_mirror_args(stacked_on, head)))
        except ValueError as exc:
            raise ValueError(f"this branch passes alone but NOT merged with current main "
                             f"({main[:12]}), which is what GitHub's pull_request run tests. "
                             f"Update the branch from main and fix it: {exc}") from None
    mirror = mirror_in_clean_checkout(root, merged, "merged", run)
    return {"main_sha": main, "merged_tree": tree, "merged_commit": merged, **mirror}


def check_ci_mirror(receipt: dict, head: str) -> None:
    stacked = receipt.get("stacked_on")
    mirrors = [(receipt.get("ci_mirror") or {}, head)]
    merged = receipt.get("merged_with_main") or {}
    # An advisory result is judged again wherever the receipt holds one; so is a merged run whose
    # file count was taken from a stated parent.
    if merged.get("verdict") == ADVISORY_PASS or (stacked and merged.get("verdict") != "SAME-TREE"):
        mirrors.append((merged, str(merged.get("merged_commit"))))
    # A receipt and its stored reports name the same parent, or none (UNI-4133).
    parent = (stacked["head_sha"], head) if stacked else (None, None)
    for mirror, commit in mirrors:
        check_mirror_result(mirror, commit)
        report = json.loads(Path(mirror["report_path"]).read_text(encoding="utf-8"))
        if (report.get("stacked_parent"), report.get("stacked_head")) != parent:
            raise ValueError("the receipt and its ci-mirror report do not name the same stacked "
                             "parent and head; re-issue it")


def check_mirror_result(mirror: dict, head: str) -> None:
    """One mirror result a receipt holds, checked against its stored report for `head`."""
    path = Path(str(mirror.get("report_path", "")))
    if not mirror or not path.is_file():
        raise ValueError("receipt has no ci-mirror PASS (every GitHub PR check run locally); re-issue it")
    if hashlib.sha256(path.read_bytes()).hexdigest() != mirror.get("report_sha256"):
        raise ValueError("ci-mirror report changed after the receipt was issued")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("head_sha") == head and data.get("verdict") == "FAIL" and mirror.get("verdict") == ADVISORY_PASS:
        # GitHub's policy, the base branch's marker and the workflow's jobs were judged at issue
        # time under ADVISORY_RULE. Here the report is judged again by the same owner, and the
        # receipt must list exactly its failing jobs, no more and no fewer.
        if mirror.get("advisory_rule") != ADVISORY_RULE:
            raise ValueError("this advisory result was judged under an older rule; re-issue the receipt")
        failing = advisory_report_failures(data)
        if {tuple(item) for item in mirror.get("advisory_failures") or []} == failing:
            return
    if data.get("head_sha") != head or data.get("verdict") != "PASS":
        raise ValueError("ci-mirror report is not a PASS for this head")


def remote_checks_problems(command: str, cwd: str) -> list[str]:
    """For a ready action: GitHub's own checks on the PR head must all be finished and green."""
    tokens = next((t for t in shell_segments(command) if gh_pr_action(t) == "ready"), [])
    after = tokens[tokens.index("ready") + 1:] if "ready" in tokens else []
    target = next((t for t in after if not t.startswith("-")), "")
    args = ["gh", "pr", "view", *([target] if target else []), "--json", "headRefOid,statusCheckRollup"]
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        return [f"could not read the PR's GitHub checks: {proc.stderr.strip()[:200]}"]
    try:
        data = _merge_ready_module().strict_json(proc.stdout)
    except ValueError:
        return ["GitHub's answer for the PR's checks is not single-meaning JSON; refusing"]
    local_head = run_git("rev-parse", "HEAD", cwd=Path(cwd))
    problems = [] if data.get("headRefOid") == local_head else [
        f"PR head {str(data.get('headRefOid', ''))[:12]} is not local HEAD {local_head[:12]}"]
    rollup = data.get("statusCheckRollup") or []
    if not rollup:
        problems.append("GitHub reports no checks yet for this head; wait for them")
    for check in rollup:
        state = (check.get("conclusion") or check.get("state") or check.get("status") or "").upper()
        if state not in REMOTE_OK:
            problems.append(f"{check.get('name') or check.get('context')}: {state or 'PENDING'}")
    return problems


def _gh_api(path: str, cwd: str) -> object:
    """`gh api` from the repository, so `{owner}/{repo}` resolve to it."""
    proc = subprocess.run(["gh", "api", path], cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise ValueError(f"could not read GitHub ({path}): {proc.stderr.strip()[:200]}")
    return _merge_ready_module().strict_json(proc.stdout)


DISPATCH_DECLARATION = Path(".github") / "pr-release-gate-dispatch"


def started_workflows(read, head: str) -> set | None:
    """The workflow files with a run on this head, in any state, or None when GitHub's list
    could not be read in full. `read` takes a path below `repos/<this repository>/`. Unread is
    not empty: the hint then names no workflow (UNI-3640)."""
    try:
        body = read(f"actions/runs?head_sha={head}&per_page=100")
        runs = body["workflow_runs"]
        if type(runs) is not list or body["total_count"] != len(runs) or any(
                run["head_sha"] != head for run in runs):
            return None
        return {run["path"].split("@")[0].removeprefix(".github/workflows/") for run in runs}
    except Exception:  # noqa: BLE001 - a refused or malformed read is unread
        return None


def dispatch_hint(root: Path, started: set | None) -> str:
    """When a head has no checks, say how to give GitHub a run to read.

    `started` is the answer of started_workflows. A workflow with a run on the head is never
    named, because starting it again cancels or doubles that run, and an unread list names
    none. Which check a workflow makes is never inferred: only GitHub's own list of runs says
    which file each came from (UNI-3640).

    Some repositories run their workflows only on `pull_request` and pushes to main, to stop
    every branch push billing twice (Pi-Dev-Ops, RA-7222). There a push alone never gives this
    gate a run to read, and "push and wait" waits forever. A `workflow_dispatch` run on the
    branch IS a GitHub Actions run on the exact head, judged by the same rules as any other,
    so the hint says how to start one instead of lowering the bar (RA-7903).

    Which workflows are safe to start by hand is DECLARED by the repository, one file name per
    line in `.github/pr-release-gate-dispatch`, never inferred from workflow YAML. Four review
    rounds each found a workflow the inference wrongly named (a quoted schedule, a step that
    echoed "pull_request", a dispatch-only deploy job inside a PR workflow); pasting the hint
    would have run it. The exemption classifier went the same way and was replaced by a
    committed marker (AGENTS.md, 2026-08-09). Undeclared, the hint names nothing."""
    try:
        branch = run_git("symbolic-ref", "--short", "HEAD", cwd=root)
    except RuntimeError:
        branch = "<branch>"
    workflows = root / ".github" / "workflows"
    try:
        declared = (root / DISPATCH_DECLARATION).read_text(encoding="utf-8")
    except (OSError, UnicodeError):  # unreadable is undeclared, never a crash of the refusal
        declared = ""
    names = dispatch_names(declared, lambda name: (workflows / name).is_file())
    if not names:
        return (". If this repo's workflows do not run on a branch push, start its PR checks on "
                f"this branch by hand (gh workflow run <file> --ref {shlex.quote(branch)}) and wait "
                f"for them to finish green; list the safe ones in {DISPATCH_DECLARATION} and this "
                "message will name them. If they are already running on this head, only wait")
    if started is None:
        return (". The workflow runs on this head could not be read in full, so no workflow to "
                "start is named: look at the runs on GitHub first")
    names = [n for n in names if n not in started]
    if not names:
        return (". Every workflow this repository declares already has a run on this head: look "
                "at it on GitHub, and wait if it is running")
    # Both quoted: the hint is meant to be pasted, and a file name is as untrusted as a branch.
    commands = "; ".join(f"gh workflow run {shlex.quote(n)} --ref {shlex.quote(branch)}"
                         for n in names)
    return (". If this repo's workflows do not run on a branch push, run its declared PR checks "
            f"on this branch and wait for them to finish green: {commands}. If they are already "
            "running on this head, only wait. `pr_release_gate.py publish --repo-path <repo>` "
            "(or `pr-create`) starts them once and waits for you (RA-8653)")


def dispatch_names(text: str, is_workflow) -> list[str]:
    """The workflow file names a dispatch declaration lists: one bare file name per line (`#`
    starts a comment), each a workflow `is_workflow` confirms exists. No paths, nothing outside
    .github/workflows, no repeats. The one reader for the hint and for starting (RA-8653)."""
    names = []
    for line in text.splitlines():
        name = line.split("#", 1)[0].strip()
        if name and name == Path(name).name and is_workflow(name) and name not in names:
            names.append(name)
    return names


def startable_workflows(root: Path, base: str, head: str) -> list[str]:
    """The workflows `publish` may start on `head` (RA-8653): listed in DISPATCH_DECLARATION on
    `base`, the main commit the branch started from, and present on `head`. Read from commits,
    never the working tree, and never from the branch: a branch cannot add a workflow to start
    (the same rule as its full-suite declaration, UNI-3566)."""
    shown = subprocess.run(["git", "show", f"{base}:{DISPATCH_DECLARATION.as_posix()}"],
                           cwd=root, text=True, capture_output=True)
    if shown.returncode:
        return []

    def on_head(name: str) -> bool:
        return subprocess.run(["git", "cat-file", "-e", f"{head}:.github/workflows/{name}"],
                              cwd=root, capture_output=True).returncode == 0
    return dispatch_names(shown.stdout, on_head)


# RA-8653: how long `publish` and `pr-create` wait, by default, for a declared full-suite check
# that is absent or still running. RestoreAssist's suite took about 20 minutes on GitHub
# (25/11/2026); an hour leaves room for a queue. The PreToolUse hook never waits.
FULL_SUITE_WAIT = 3600.0
FULL_SUITE_POLL = 30.0
_sleep = time.sleep
_clock = time.monotonic


def _dispatch_workflow(repo: str, workflow: str, ref: str, root: Path) -> None:
    """Start one workflow_dispatch run of `workflow` on branch `ref` of github.com/`repo`."""
    cp = subprocess.run(["gh", "api", "--method", "POST",
                         f"repos/{repo}/actions/workflows/{quote(workflow, safe='')}/dispatches",
                         "-f", f"ref={ref}", "--hostname", "github.com"],
                        cwd=root, text=True, capture_output=True)
    if cp.returncode:
        raise ValueError(f"could not start {workflow} on {ref}: {cp.stderr.strip()[:200]}")


def full_suite_settled(root: Path, head: str, runs: list) -> bool:
    """Every declared full-suite check has a GitHub Actions run on `head`, and every run of
    that name has finished. Whether it passed is full_suite_problems' question, not this one."""
    declared = _affected_module().declared_full_suite_checks(root, head)
    for name in declared:
        matching = [r for r in runs if r.get("name") == name]
        if not any((r.get("app") or {}).get("slug") == "github-actions" for r in matching):
            return False
        if any(r.get("status") != "completed" for r in matching):
            return False
    return True


def start_full_suite(root: Path, repo: str, branch: str, head: str, base: str, runs: list,
                     statuses: list, wait: float) -> tuple[list, list]:
    """RA-8653: give GitHub a full-suite run on the exact pushed head, then wait for it.

    RestoreAssist runs "Unit Tests" only on pull_request, so a new branch has none and
    `publish` refused it, while no PR could open without `publish`: someone had to start
    pr-checks.yml by hand (25/11/2026). Here, when a declared full-suite check is absent, the
    workflows `startable_workflows` names that have no run on the head are started once each
    on `branch` (whose remote tip publication_identity has just confirmed is `head`); then this
    waits up to `wait` seconds until every declared check has finished. It decides nothing:
    the caller judges the runs it returns exactly as before, so red, cancelled, skipped or
    still running is refused as it always was.

    Never started: an unreadable run list (a run may already exist), a workflow with a run on
    the head (a second start cancels the first through its concurrency group, RA-8630), or
    one this machine already started for this head (GitHub lists a new run seconds late)."""
    if full_suite_settled(root, head, runs):
        return runs, statuses
    started = started_workflows(publication_reader(root, repo), head)
    if started is None:
        return runs, statuses
    names = startable_workflows(root, base, head)
    memory = STATE_DIR / "full-suite-starts"
    marks = {n: memory / f"{repo.replace('/', '__')}@{head}@{n}" for n in names}
    to_start = [n for n in names if n not in started and not marks[n].exists()]
    if not to_start and not any(n in started or marks[n].exists() for n in names):
        return runs, statuses  # nothing declared to start or to wait for: refuse as before
    for name in to_start:
        _dispatch_workflow(repo, name, branch, root)
        memory.mkdir(parents=True, exist_ok=True)
        marks[name].write_text(datetime.now(timezone.utc).isoformat() + "\n", encoding="utf-8")
        print(f"PR release gate: started {name} on {branch} ({head[:12]}) so GitHub runs the "
              "declared full suite on this head", flush=True)
    deadline = _clock() + max(0.0, wait)
    while True:
        runs, statuses = publication_checks(root, repo, head)
        left = deadline - _clock()
        if full_suite_settled(root, head, runs) or left <= 0:
            return runs, statuses
        print(f"PR release gate: waiting for the declared full-suite check on {head[:12]} "
              f"({left:.0f}s left)", flush=True)
        _sleep(min(FULL_SUITE_POLL, left))


MERGE_READY = Path(__file__).resolve().parent / "pr_merge_ready.py"


def _stdin_bytes():
    """The one owner of feeding a child's stdin (scripts/stdin_bytes.py: bytes, never text
    mode, which on Windows turned each line end into CR LF and broke git). Imported on
    first use: this file is also loaded by path, and copied alone by tests that never
    feed stdin. Loaded by its absolute sibling path under a private name, never by an
    import search: a foreign stdin_bytes earlier on sys.path or already in sys.modules
    must not stand in for it and forge a passing WSL gate result. A missing sibling raises
    FileNotFoundError, which the caller treats as a failed gate."""
    path = MERGE_READY.parent / "stdin_bytes.py"
    spec = importlib.util.spec_from_file_location("stdin_bytes_for_gate", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def _merge_ready_module():
    # pr_merge_ready imports its sibling receipt_autopublish by bare name, which resolves only
    # when this folder is on sys.path (true when the gate runs as a script, not when imported).
    scripts = str(MERGE_READY.parent)
    if scripts not in sys.path:
        sys.path.append(scripts)
    spec = importlib.util.spec_from_file_location("pr_merge_ready_for_gate", MERGE_READY)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def without_superseded_runs(runs: list, workflows, head: str) -> list:
    """Drop the finished non-green check runs a later-triggered green run of the same check and
    workflow replaced, on this head. The rule is pr_merge_ready.superseded (the one owner, also
    used by ci_wait); the workflow facts come from pr_merge_ready.workflow_of, the one join
    owner, so a suite that two workflow runs carry joins nothing here either.

    Why: 28/11/2026. A duplicate dispatch left a cancelled run beside its green replacement.
    GitHub and pr_merge_ready read the head as green; this gate judged every run and refused,
    so the two tools disagreed about one commit. An unreadable workflow list attaches nothing,
    and a run with no known workflow is never superseded: unknown keeps the refusal."""
    module = _merge_ready_module()
    try:  # only valid check runs and a complete, valid workflow page join anything; otherwise every run is judged as it is
        module.checked_check_runs(runs, head)  # one check-run id described twice has no single reading
        listed = module.checked_workflow_runs(module.page(workflows, "workflow_runs", head), head)
    except module.UNREADABLE:
        return list(runs)  # nothing is superseded: every run is judged as it is
    owners = module.suite_owners(listed)
    annotated = [dict(r, workflow=module.workflow_of(r, owners)) for r in runs]
    return [original for original, run in zip(runs, annotated)
            if not (run.get("status") == "completed"
                    and str(run.get("conclusion") or "").lower() not in module.GREEN
                    and module.superseded(run, annotated))]


def full_suite_problems(root: Path, head: str, runs: list) -> list[str]:
    """R1: GitHub's own result for the declared full-suite check on this exact head.

    Under R1 (founder, 24/11/2026) the Mac runs only the affected tests, so the full suite is
    proven by GitHub or by nobody. The repository declares which check that is, in
    `.github/pr-release-gate-full-suite` (affected_tests.py owns the reader). Each declared
    name must have a check run on the head, and every run of that name must be completed with
    conclusion success: pending, failed, cancelled, skipped or absent is not proof. Matched by
    the check's own name, so a matrix aggregate (RA-8625) counts and shard names do not
    matter. A repository that declares none ran its full suite locally (affected_tests.py
    refuses the affected path without a declaration), so there is nothing to read here."""
    problems = []
    for name in _affected_module().declared_full_suite_checks(root, head):
        matching = [r for r in runs if r.get("name") == name]
        if not matching:
            problems.append(f"full-suite check {name!r}: absent on {head[:12]}; GitHub has not "
                            "run the full suite on this head, and nothing else proves it")
        for run in matching:
            if run.get("status") != "completed" or str(run.get("conclusion") or "").lower() != "success":
                state = run.get("conclusion") or run.get("status") or "pending"
                problems.append(f"full-suite check {name!r}: {state} on {head[:12]}; only "
                                "success proves the full suite (skipped, cancelled and pending "
                                "do not)")
    return problems


def hand_start_hint(root: Path, head: str, runs: list, read) -> str:
    """dispatch_hint when a run GitHub never made is what a refusal of `head` is about, else "".

    The one rule for WHEN the hint is shown; dispatch_hint owns what it says, and `read` is
    the caller's own reader of this repository (see started_workflows). Every refusal
    that judged the check runs of a head asks here, because which of them fires first depends
    on the repository: where `main` requires the receipt status, the publish step refuses
    before head_github_problems is reached, and RestoreAssist's declaration was never shown
    (UNI-3640, 29/11/2026). A suite that ran, or is running, is not absent: no hint, because
    a second start cancels or doubles the first. Only GitHub Actions runs count, because a
    hand start makes one: another app's check of the same name does not."""
    names = {r.get("name") for r in runs if (r.get("app") or {}).get("slug") == "github-actions"}
    if names and names.issuperset(_affected_module().declared_full_suite_checks(root, head)):
        return ""
    return dispatch_hint(root, started_workflows(read, head))


def head_github_problems(head: str, cwd: str, api=_gh_api) -> list[str]:
    """Before a PR is opened: GitHub itself must already have run this exact commit green.

    Founder, 25/09/2026, after big red X's on skills-library PRs: from 13/09 GitHub refused
    to START every job (billing), so every PR showed red while this gate had passed it
    locally, and seven were merged untested. A local PASS says nothing about whether GitHub
    can run the checks at all, so a PR may only open once GitHub has proven the head. The
    workflows run on `push` to any branch for exactly this reason.
    """
    def read(path: str) -> object:
        return api(f"repos/{{owner}}/{{repo}}/{path}", cwd)

    runs: list = []
    complete = False
    for page in range(1, 21):  # every page: a failure on page 2 must not vanish (round 24)
        body = api(f"repos/{{owner}}/{{repo}}/commits/{head}/check-runs?per_page=100&page={page}",
                   cwd) or {}
        batch = body.get("check_runs") or []
        runs += batch
        if len(runs) >= (body.get("total_count") or 0):
            complete = True
            break
        if not batch:  # GitHub stopped short of its own total: a partial list (round 25)
            break
    if not complete:
        return [f"could not read every check on {head[:12]} (GitHub stopped short of its total, "
                "or over 20 pages); refusing rather than judging a partial list"]
    if not runs:
        return [f"GitHub has run no checks on {head[:12]} yet; push the branch and wait for them"
                + hand_start_hint(Path(cwd), head, runs, read)]
    try:
        workflows = api(f"repos/{{owner}}/{{repo}}/actions/runs?head_sha={head}&per_page=100", cwd)
    except Exception:  # noqa: BLE001 - unread workflows supersede nothing; every run is judged
        workflows = None
    runs = without_superseded_runs(runs, workflows, head)
    # The diagnosis: at most two entries whatever the repository declares, and always first,
    # because the callers print only the first eight problems.
    diagnosis, problems = [], []
    # Only a GitHub Actions run proves GitHub ran this repo's workflows. A green from another
    # app (Cursor Bugbot, CodeRabbit) is not that proof (review round 23 on a7c30db), and
    # neither is a head where every Actions job was skipped (round 24): one must have succeeded.
    actions = [r for r in runs if (r.get("app") or {}).get("slug") == "github-actions"]
    if not actions:
        # Same advice as an empty head: on Pi-Dev-Ops, Vercel and Railway post a result on
        # every push, so a head is rarely empty and this is the refusal agents actually see.
        diagnosis.append(f"no GitHub Actions run on {head[:12]}; another app's result is not "
                         "proof that this repo's workflows ran")
    for run in runs:
        name = run.get("name") or "?"
        if run.get("status") != "completed":
            problems.append(f"{name}: still {run.get('status') or 'queued'}")
            continue
        conclusion = (run.get("conclusion") or "").upper()
        if conclusion in REMOTE_OK:
            continue
        job = api(f"repos/{{owner}}/{{repo}}/actions/jobs/{run.get('id')}", cwd) or {}
        if not job.get("steps") and not job.get("runner_name"):
            problems.append(f"{name}: GitHub never started it (no runner, 0 steps). GitHub is "
                            "not running jobs for this repo (runner offline or billing); a PR "
                            "opened now would show red")
        else:
            problems.append(f"{name}: {conclusion or 'UNKNOWN'}")
    if actions and not problems and not any(
            (r.get("conclusion") or "").upper() == "SUCCESS" for r in actions):
        problems.append(f"no GitHub Actions check succeeded on {head[:12]}; skipped or neutral "
                        "alone is not proof the checks ran")
    suites = full_suite_problems(Path(cwd), head, runs)
    if suites:
        diagnosis.append("; ".join(suites))
    problems = diagnosis + problems
    if problems:
        problems[0] += hand_start_hint(Path(cwd), head, runs, read)
    return problems


def issue_preflight(args: argparse.Namespace) -> dict:
    """Every check `issue` can make cheaply, in the seconds before anything slow starts.

    RA-8585. On 23/11/2026 RestoreAssist receipt runs queued one to two hours on the heavy
    lock and were then refused in two seconds for a reason that was knowable before they
    queued: HEAD detached in the release worktree, or a dirty tree. Each refusal cost the
    whole wait again. This is the one owner of those checks: `issue` runs it before it
    takes the heavy lock and again after (the worktree can change during a wait of hours),
    and `preflight` runs it alone for a wrapper that takes its own lock.

    What it checks, in this order (nothing here runs a --test command or waits on a lock):
      - disk floor (RA-7876);
      - HEAD is on a branch, and that branch is --expect-branch when one is given;
      - the tree is clean and there is a candidate change. `clean` is exact: any entry in
        `git status --porcelain` refuses, so there is no allowed-dirty list, and a dirty
        `.claude/done/ACTIVE.json` refuses like any other file;
      - the branch name was never used by a closed or merged PR;
      - the engineering requirements, when the branch writes a spec;
      - the review report exists, is a PASS for this exact base and head, and is under 24 h old;
      - the repository's declared Node, picking a matching installed one (UNI-3544);
      - with --affected-tests, the R1 command that runs the tests this change can affect;
      - with --parent-pr, that pull request is one this branch may be counted against
        (stated_parent);
      - origin main is fetched and HEAD merges with it without conflicts (merge_with_main);
        a conflicting PR gets no CI on GitHub, so it is refused here, before any wait.
    Returns what `issue` needs afterwards; persists nothing but the fetched origin/main."""
    disk_free_start, problem = disk_floor_problem([Path.home(), Path.cwd(), STATE_DIR])
    if problem:
        raise ValueError(problem)
    root, head, base = repo_state()
    try:
        branch = run_git("symbolic-ref", "--short", "HEAD", cwd=root)
    except RuntimeError:
        raise ValueError(
            f"HEAD is detached in {root}, so there is no branch to release. Check out the "
            "branch being released (git switch <branch>) and run again; nothing was queued "
            "and no --test command ran") from None
    expected = getattr(args, "expect_branch", None)
    if expected and branch != expected:
        raise ValueError(f"this worktree is on branch {branch!r} but --expect-branch is "
                         f"{expected!r}; switch to {expected!r} and run again")
    check_candidate(root, base, head)
    ensure_branch_not_reused(root)
    check_engineering_requirements(root, base, head)
    review_path = Path(args.review_report).expanduser().resolve()
    review = load_review(review_path, args.primary_agent, base, head, root)
    ensure_node(root)
    commands = list(args.test)
    if getattr(args, "affected_tests", False):
        commands.append(affected_tests_command(args, root, base, head))
    tests = [{"command": command, "exit_code": 0} for command in commands]
    if not tests:
        raise ValueError("at least one repository verification command is required")
    check_recorded_tests(tests)  # an empty or no-op command refuses here, before any queue
    parent = getattr(args, "parent_pr", None)
    stacked_on = stated_parent(root, head, branch, parent) if parent is not None else None
    merge = merge_with_main(root, head)
    return {"root": root, "head": head, "base": base, "branch": branch, "review": review,
            "review_path": review_path, "tests": tests, "disk_free_start": disk_free_start,
            "affected_plan": getattr(args, "_affected_plan", None), "merge": merge,
            "stacked_on": stacked_on}


AFFECTED_TESTS = Path(__file__).resolve().parent / "affected_tests.py"


def _affected_module():
    spec = importlib.util.spec_from_file_location("affected_tests_for_gate", AFFECTED_TESTS)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def affected_tests_command(args: argparse.Namespace, root: Path, base: str, head: str) -> str:
    """R1 (founder, 24/11/2026): the one --test command that runs only the tests this change
    can affect. What cannot be traced is left to the declared GitHub full-suite check, or, in
    a repo GitHub does not prove, runs as the full suite under the per-repo heavy lock (UNI-3681).
    affected_tests.py decides; the command is recorded in the receipt like any --test, so the
    pre-push re-run makes the same decision on the same two commits."""
    module = _affected_module()
    lock = getattr(args, "heavy_lock", None) or getattr(args, "held_heavy_lock", None)
    if not lock:
        raise ValueError("--affected-tests needs --heavy-lock (the command line derives it with "
                         "heavy_lock_for; a direct caller passes that path): an "
                         "affected run can fall back to the full suite, which must hold it "
                         "(UNI-3541). Nothing was queued and no test ran")
    words = [sys.executable, str(AFFECTED_TESTS), "run", "--base", base, "--head", head,
             "--heavy-lock", str(Path(lock).expanduser()),
             "--lock-timeout", f"{getattr(args, 'lock_timeout', 14400.0):g}"]
    if getattr(args, "full_command", None):
        words += ["--full-command", args.full_command]
    decided = module.plan(root, base, head, getattr(args, "full_command", None))
    print(f"PR release gate: affected tests: {decided['mode']} ({decided['reason']})",
          flush=True)
    args._affected_plan = decided
    return " ".join(shlex.quote(w) for w in words)


def preflight(args: argparse.Namespace) -> int:
    """`issue`'s cheap checks on their own: exit 0 and a line, or a refusal naming the cause."""
    found = issue_preflight(args)
    print(f"PR release gate preflight OK: branch {found['branch']} head {found['head'][:12]}; "
          "no --test command was run and no lock was taken", flush=True)
    return 0


HEAVY_LOCK_BUSY_EXIT = 75  # EX_TEMPFAIL: what lockf (and `flock -E 75` below) exit when the lock is not won


# L27 (21/12/2026): ONE owner for the per-repo heavy-lock path. On 20/12 CARSI receipts ran on
# three spellings of "the CARSI lock" (release_precheck advised <state>/CARSI-heavy.lock,
# bot_receipt built <pr-shepherd>/bot-receipt/heavy/CARSI.lock, queue jobs typed
# <state>/heavy/CARSI.lock), so the lock serialised nothing. The path is derived from the origin
# slug, never the worktree folder (carsi-1480-p1 must not get a lock of its own), and every
# caller asks this function; nobody types it. The spelling kept is the one queue jobs already
# hold, so receipts issued before this change still queue on the same file.
def heavy_lock_path(name: str) -> Path:
    """THE heavy-lock file for the repository whose origin slug ends in `name`."""
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise ValueError(f"cannot name a heavy lock for repository {name!r}")
    folder = Path(os.path.abspath(Path(STATE_DIR).expanduser() / "heavy"))
    folder.mkdir(parents=True, exist_ok=True)  # lockf makes the file, not its folder
    return folder / f"{name}.lock"


def repo_slug_name(origin_url: str) -> str:
    """CARSI for https://github.com/CleanExpo/CARSI.git, git@github.com:CleanExpo/CARSI.git
    and their slash-ended or suffix-less forms."""
    tail = re.split(r"[/:]", origin_url.strip().rstrip("/"))[-1]
    return tail[:-4] if tail.endswith(".git") else tail


def heavy_lock_for(root: Path) -> Path:
    """The heavy-lock file for the repository checked out at `root`, from its origin."""
    try:
        url = run_git("remote", "get-url", "origin", cwd=Path(root))
    except RuntimeError as exc:
        raise ValueError(f"no heavy lock for {root}: it has no origin remote to name it by "
                         f"({exc}); the lock is never guessed from the folder name") from exc
    return heavy_lock_path(repo_slug_name(url))


def derive_heavy_lock(args: argparse.Namespace, root: Path) -> None:
    """`issue`/`preflight --affected-tests` with no typed --heavy-lock take the owner's path.
    A child already holding the lock (--held-heavy-lock) is left alone: deriving there would
    make it wait on its own parent. A typed path that differs is used (a lead may share a lock
    with other tools) but named on stderr, so a second spelling cannot hide."""
    if not getattr(args, "affected_tests", False) or getattr(args, "held_heavy_lock", None):
        return
    owner = heavy_lock_for(root)
    typed = getattr(args, "heavy_lock", None)
    if not typed:
        args.heavy_lock = str(owner)
        print(f"PR release gate: heavy lock {owner} (derived from origin)", file=sys.stderr,
              flush=True)
    elif Path(os.path.abspath(Path(typed).expanduser())) != owner:
        print(f"PR release gate: WARNING --heavy-lock {typed} is not this repository's heavy "
              f"lock {owner}; runs that use the other file are NOT serialised with this one. "
              "Drop --heavy-lock to use the derived path (L27).", file=sys.stderr, flush=True)


def heavy_lock_prefix(lock: str, timeout: float) -> list[str]:
    """The command words that run what follows them while holding `lock`, waiting at most
    `timeout` seconds for it.

    It is the SYSTEM tool, not a flock of our own, on purpose (RA-8585 review, 23/11/2026).
    Every other holder of these locks is `/usr/bin/lockf <file> <command>`, and BSD lockf
    deletes the lock file when its command ends. A process that opened the file earlier and
    polled it would then lock a file nobody else can see and run beside the next holder:
    measured, `lockf -t 0` succeeded while such a process held the lock. Using the same tool
    puts this wait in the same queue as everyone else's, on the same file."""
    seconds = max(0, math.ceil(float(timeout)))
    if sys.platform == "darwin" and os.access("/usr/bin/lockf", os.X_OK):
        return ["/usr/bin/lockf", "-t", str(seconds), lock]
    flock = shutil.which("flock") if os.name == "posix" else None
    if flock:
        return [flock, "-w", str(seconds), "-E", str(HEAVY_LOCK_BUSY_EXIT), lock]
    raise ValueError("--heavy-lock needs /usr/bin/lockf (macOS) or flock (Linux), and this "
                     "platform has neither; run the release step through a wrapper that locks")


def run_under_heavy_lock(lock: str, timeout: float, argv: list[str]) -> int:
    """Run `argv` holding `lock` and return its exit status; refuse if the lock is not won in
    `timeout` seconds (nothing in `argv` has run by then). Exit 75 is how the lock tools say
    "not won"; the gate itself never exits 75, so the two cannot be confused."""
    lock_path = str(Path(lock).expanduser())
    print(f"PR release gate: cheap checks passed; queueing on the heavy lock {lock_path} "
          f"(up to {timeout:g}s). They run again once it is won.", flush=True)
    status = subprocess.run([*heavy_lock_prefix(lock_path, timeout), *argv]).returncode
    if status == HEAVY_LOCK_BUSY_EXIT:
        raise ValueError(f"timed out after {timeout:g}s waiting for the heavy lock "
                         f"{lock_path}; no --test command ran")
    return status


def issue_command(args: argparse.Namespace) -> list[str]:
    """`issue` again, for the same arguments but without --heavy-lock: the process that runs
    under the lock. Its first act is the cheap checks, which is the re-check after the wait."""
    command = [sys.executable, str(Path(__file__).resolve()), "issue",
               "--primary-agent", args.primary_agent,
               "--review-report", str(Path(args.review_report).expanduser().resolve())]
    for test in args.test:
        command += ["--test", test]
    if getattr(args, "expect_branch", None):
        command += ["--expect-branch", args.expect_branch]
    if getattr(args, "affected_tests", False):
        command += ["--affected-tests"]
    if getattr(args, "full_command", None):
        command += ["--full-command", args.full_command]
    if getattr(args, "parent_pr", None) is not None:
        command += ["--parent-pr", str(args.parent_pr)]
    # The child records the lock it runs under, so the pre-push re-run takes it too (UNI-3541).
    command += ["--held-heavy-lock", str(Path(args.heavy_lock).expanduser()),
                "--lock-timeout", f"{getattr(args, 'lock_timeout', 14400.0):g}"]
    return command


def issue(args: argparse.Namespace) -> int:
    found = issue_preflight(args)
    # R1: with --affected-tests the heavy lock belongs to the recorded affected-tests command,
    # which takes it only for a full-suite run (and the pre-push re-run takes it the same way).
    # The issue as a whole, CI mirror included, is not queued: the mirror has its own slot
    # queue, and the RestoreAssist lead took it out from under ra-heavy (24/11/2026). Plain
    # --test commands keep the RA-8585 behaviour: the whole issue queues on --heavy-lock.
    if getattr(args, "heavy_lock", None) and found.get("affected_plan") is None:
        # The queue wait comes AFTER the cheap checks, and the checks run again inside it
        # (the worktree can change during a wait of hours). The lock is held by the system
        # tool for the whole child run, tests and mirror included.
        return run_under_heavy_lock(args.heavy_lock, getattr(args, "lock_timeout", 14400.0),
                                    issue_command(args))
    return issue_after_preflight(args, found)


def issue_after_preflight(args: argparse.Namespace, found: dict) -> int:
    root, head, base = found["root"], found["head"], found["base"]
    review, tests, disk_free_start = found["review"], found["tests"], found["disk_free_start"]
    if getattr(args, "held_heavy_lock", None):
        os.environ[_affected_module().HELD_ENV] = str(Path(args.held_heavy_lock).expanduser())
    review_path = persist_review_report(found["review_path"], head)
    # Before ANY exit code is bound to this head: the artefacts those commands read must be the
    # ones this commit generates, not whatever the shell inherited.
    provision(root)
    run_tests(root, tests)
    plan = found.get("affected_plan")
    declared = _affected_module().declared_full_suite_checks(root, head)
    # Any plan but a local full run ("affected", or "github" for nothing here, UNI-3681) leaves
    # the declared full-suite job to GitHub, so the mirror must not run it whole either.
    gaps = declared if plan and plan["mode"] != "full" else []
    mirror = run_branch_mirror(root, head, found["branch"], gaps, found["stacked_on"])
    if not mirror.get("full_suite", True) and not declared and not (plan and plan["mode"] == "full"):
        raise ValueError(
            "the mirror ran a sharded test job partially (one shard, never the full suite) and "
            "this repository declares no GitHub full-suite check in "
            ".github/pr-release-gate-full-suite, so nothing would prove the full suite. Declare "
            "the aggregate required check there (RA-8625), or run with --affected-tests so a "
            "full plan runs the whole suite here; no receipt was issued")
    merged = verify_merged_with_main(root, head, found["branch"], found["merge"], gaps,
                                     found["stacked_on"])
    current_root, current_head, current_base = repo_state()
    if current_root != root or current_head != head or current_base != base or not clean(root):
        raise ValueError("repo changed while verification was running; review is stale")

    receipt = {
        "schema": SCHEMA, "root": str(root), "head_sha": head, "base_sha": base,
        "primary_agent": args.primary_agent.lower(),
        "reviewer_agent": review["reviewer_agent"].lower(),
        "reviewer_session_id": review["reviewer_session_id"],
        "review_report_path": str(review_path),
        "review_report_sha256": hashlib.sha256(review_path.read_bytes()).hexdigest(),
        "tests": tests, "ci_mirror": mirror,
        # Recorded, not required by verify: receipts issued before 24/11/2026 lack it.
        "merged_with_main": merged,
        "issued_at": datetime.now(timezone.utc).isoformat(),
    }
    if found["stacked_on"]:
        receipt["stacked_on"] = found["stacked_on"]  # read again by check_stacked_receipt
    if getattr(args, "held_heavy_lock", None):
        receipt["heavy_lock"] = {"path": args.held_heavy_lock,
                                 "timeout": float(getattr(args, "lock_timeout", 14400.0))}
    receipt["signature"] = sign(receipt)
    target = receipt_path(root)
    target.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    target.chmod(0o600)
    # No receipt without a ledger line: a receipt that is pushable but absent from the
    # history is the silent gap the ledger exists to close (RA-7876). So ANY failure after
    # the write removes it, verify included (independent review round 1, P1). A hard kill
    # between the write and the append can still orphan one; push does not check the
    # ledger, by the bench's decision, so that window is accepted rather than closed.
    validated: dict = {}
    stage = "verification"
    try:
        result = verify_receipt(root, rerun_tests=False, validated=validated, announce=False)
        if "receipt" not in validated:
            return result  # a declared-exempt repository: nothing was verified, nothing is logged
        stage = "ledger append"
        unsigned = {k: v for k, v in receipt.items() if k != "signature"}
        if validated["receipt"] != unsigned:
            raise ValueError("the receipt verify_receipt read is not the one this run wrote "
                             "(another issue ran in this worktree)")
        mutation = next(e for e in review["checklist"] if e.get("id") == "mutation-control")
        path = append_ledger({
            "schema": 1, "head_sha": head, "base_sha": base, "root": str(root),
            "primary_agent": receipt["primary_agent"], "reviewer_agent": receipt["reviewer_agent"],
            "review_report_sha256": receipt["review_report_sha256"], "tests": tests,
            "ci_mirror_verdict": mirror["verdict"],
            "ci_mirror_report_sha256": mirror["report_sha256"],
            "merged_with_main_sha": merged["main_sha"],
            "merged_with_main_verdict": merged["verdict"],
            "mutation_control_verdict": str(mutation.get("verdict", "")).strip(),
            "mutation_control_reason": str(mutation.get("reason", "")).strip(),
            "mutants": len(mutation.get("mutants") or []),
            "disk_free_gb_start": round(disk_free_start, 1),
            "disk_free_gb_end": round(free_gb([Path.home(), root, STATE_DIR]), 1),
            "issued_at": receipt["issued_at"], "receipt_signature": receipt["signature"],
        })
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise ValueError(f"receipt NOT issued: {stage} failed: {exc}") from exc
    print(f"PR_RELEASE_GATE_LEDGER appended={path} head={head}")
    announce_pass(head, receipt)  # last, once nothing left can refuse the receipt (UNI-3922)
    return result


# WHICH REPOSITORIES ARE EXEMPT, and how we know.
#
# The exemption covers repositories that have no release flow for a receipt to bind to
# — in practice the Obsidian notes vault, which is direct-to-main prose with no tests.
#
# It used to name `skills-library`, which is THIS repository, the one that ships this
# gate: `verify` returned 0 without checking the receipt, its HMAC, the SHA binding, the
# review report, the worktree or the tests, and printed nothing while doing it (#30).
#
# What replaced that was a classifier over git remotes, and seven rounds of independent
# review took it apart without converging — blocker counts 2, 2, (refused), 3, 3, 1, 3.
# Each round found a form the previous one had not considered: substrings matching
# `brain-10`; a bare name matching that name under any owner; the fetch url standing in
# for the push destination; only the first pushurl of a remote; only the remote named
# `origin`; a repo with no remotes qualifying vacuously; query strings; hostname case;
# owner/repo case, which GitHub folds; a read-only mirror counted as writable; and push
# options parsed as the destination. That is not a rule with bugs in it, it is the wrong
# shape — detection of a thing, rather than proof of it (#31).
#
# So the repository DECLARES itself, and the declaration must be COMMITTED. Presence at
# HEAD, not merely on disk, so it cannot be conjured to slip one push through and cannot
# arrive without appearing in a diff someone can read. There is no URL to parse, no
# remote to enumerate, no case to fold; every finding in the list above stops existing
# rather than being handled.
EXEMPT_MARKER = ".pr-release-gate-exempt"


# A declaration is an ordinary file. Anything else committed under that name is not one.
REGULAR_FILE_MODES = ("100644", "100755")


def declares_exemption(root: Path) -> bool:
    """True when `root` has COMMITTED an exemption marker FILE at HEAD.

    The tree ENTRY is read, not just the object it resolves to, because three different
    things resolve under one path name and only one of them is a declaration:

    - `cat-file -e` succeeds for any object at all, so a committed DIRECTORY called
      `.pr-release-gate-exempt`, with anything inside it, exempted the repository.
    - checking the object TYPE then still accepted a committed SYMLINK, which is mode
      120000 but type `blob` — so a link pointing anywhere counted as a declaration.

    Both from review, 2026-08-09. The mode settles it: 100644 or 100755, and a blob.

    `--no-replace-objects` because the lookup otherwise honours `refs/replace`, and a
    replacement ref could substitute a tree that carries the marker for one that does
    not — the declaration would then not be in the actual HEAD commit at all.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "--no-replace-objects",
             "ls-tree", "HEAD", "--", EXEMPT_MARKER],
            capture_output=True, text=True,
        )
    except Exception:
        return False
    if result.returncode != 0:
        return False
    fields = result.stdout.split()
    return len(fields) >= 2 and fields[0] in REGULAR_FILE_MODES and fields[1] == "blob"


def vault_exemption(root: Path) -> bool:
    """True when `root` has declared itself exempt by committing the marker.

    ONE decision point, reached only from `verify_receipt`. An earlier form checked the
    exemption in the push hook AS WELL, and refusing it there fell through to
    `verify_receipt`, which asked again without the command and returned 0 — so the
    hook's extra check decided nothing at all (review 2026-08-09, P1). Two places
    deciding one thing is how #30 got its duplicate in the first place.

    It announces on stderr. A silent `return 0` is indistinguishable from a pass, which
    is how #30 survived: `verify` printed nothing and the empty output was read as one.

    SCOPE, stated rather than guessed at. This exempts pushes of a repository that has
    declared it has no release flow. It does NOT try to work out where a given push
    command points. A previous revision refused the exemption when the command contained
    a URL-shaped token, and review found the grammar wrong in both directions — it
    missed local paths and `file://`, and it misread an ordinary dotted refspec such as
    `release.candidate:refs/heads/x` as a repository. Growing that grammar is the same
    losing move as the remote classifier this replaced (#31), so it is gone. A declared
    repository is trusted for its own pushes; declaring one is a committed, reviewable
    act, and the repositories that matter here — this one included — declare nothing and
    are gated unconditionally.
    """
    if not declares_exemption(root):
        return False
    sys.stderr.write(
        f"PR release gate EXEMPT: {root} carries a committed {EXEMPT_MARKER}; "
        "NO receipt was verified and NO tests were re-run\n")
    return True


def verify_receipt(root: Path | None = None, rerun_tests: bool = True,
                   validated: dict | None = None,
                   destinations: list[str] | tuple[str, ...] = (),
                   push_command: str | None = None,
                   pushed_commits: list[str] | tuple[str, ...] = (),
                   pre_push_remote: str | None = None,
                   published: list[str] | None = None,
                   announce: bool = True) -> int:
    # `announce=False` (UNI-3922): a command that writes a receipt and then reads it back
    # here must not let this print the PASS line, because its own later steps (the ledger
    # append) can still refuse the receipt. That command prints PASS itself, last.
    # The exemption is decided BEFORE `repo_state`, which resolves `origin/main` and
    # raises without it. A declared repository that has no such ref — a fresh clone, a
    # vault tracking a differently named branch — would otherwise be blocked by a
    # lookup it is exempt from needing. Caught when the hook stopped short-circuiting
    # and started routing every push through here.
    try:
        resolved = Path(run_git("rev-parse", "--show-toplevel", cwd=root)).resolve()
    except Exception:
        # A bare repository has no worktree, so `--show-toplevel` fails. It can still
        # carry a committed marker, and refusing it here would block a declared
        # repository on a lookup it is exempt from needing (review 2026-08-09, P1).
        resolved = Path(root or os.getcwd()).resolve()
    if vault_exemption(resolved):
        return 0
    # Before `repo_state` too: an empty remote has no `origin/main` to resolve (UNI-3613).
    if (push_command is not None or pre_push_remote is not None) and first_push_waiver(
            resolved, push_command, pre_push_remote, pushed_commits):
        return 0
    root, head, base = repo_state(root)
    # Re-read the branch's PR history at push time, not only at receipt issue: a PR can merge
    # between the two, and a push then re-creates the branch GitHub deleted.
    ensure_branch_not_reused(root, destinations)
    target = receipt_path(root)
    if not target.exists():
        raise ValueError("missing exact-SHA PR release receipt")
    receipt = json.loads(target.read_text(encoding="utf-8"))
    signature = receipt.pop("signature", "")
    if not signature or not hmac.compare_digest(signature, sign(receipt)):
        raise ValueError("receipt signature is missing or invalid")
    if validated is not None:
        # The caller gets the receipt this call read, so it never has to read the file
        # again: a second read is a second receipt, verified by nobody (attest review).
        validated["receipt"] = dict(receipt)
    if receipt.get("schema") != SCHEMA or receipt.get("root") != str(root):
        raise ValueError("invalid receipt schema or repository")
    if receipt.get("head_sha") != head or receipt.get("base_sha") != base:
        raise ValueError("receipt is stale for current HEAD or origin/main")
    # RA-7253: `head` is now the receipted commit; hold what is actually published against it.
    # After the exemption above, so a declared repository's pushes are still not read.
    if push_command is not None:
        assert_push_publishes_head(push_command, root, head)
        published = typed_push_refs(push_command, root)
    for sha in pushed_commits:
        _require_commit_is_head(root, sha[:12], sha, head)
    # A receipt carried across GitHub's update-branch merge (resign-after-update) holds the
    # review and mirror of the head that was actually reviewed; the carry is re-derived here,
    # never trusted from the file alone.
    review_base, review_head = base, head
    if "carried" in receipt:
        review_base, review_head = check_carried(root, base, head, receipt["carried"])
    parse_time(receipt.get("issued_at"), "receipt")
    review_path = Path(str(receipt.get("review_report_path", "")))
    if not review_path.is_absolute() or not review_path.exists():
        raise ValueError("independent review report is missing")
    actual_hash = hashlib.sha256(review_path.read_bytes()).hexdigest()
    if actual_hash != receipt.get("review_report_sha256"):
        raise ValueError("independent review report changed after receipt issue")
    load_review(review_path, receipt["primary_agent"], review_base, review_head, root)
    check_ci_mirror(receipt, review_head)
    check_stacked_receipt(root, review_head, receipt)
    check_engineering_requirements(root, base, head)
    check_candidate(root, base, head)
    check_recorded_tests(receipt.get("tests"))
    if rerun_tests and rerun_needed(root, base, head, receipt, published):
        ensure_node(root)
        run_tests(root, receipt.get("tests", []), receipt.get("heavy_lock"))
        if not clean(root) or run_git("rev-parse", "HEAD", cwd=root) != head:
            raise ValueError("repo changed while verification reran")
    if announce:
        announce_pass(head, receipt)
    return 0


def announce_pass(head: str, receipt: dict) -> None:
    """The one place the PASS line is written. Readers and scripts take it as a pass."""
    print(f"PR_RELEASE_GATE_PASS head={head} reviewer={receipt['reviewer_agent']}")


def log_human_override(command: str) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with (STATE_DIR / "overrides.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "at": datetime.now(timezone.utc).isoformat(), "cwd": os.getcwd(),
            "command_sha256": hashlib.sha256(command.encode()).hexdigest(),
        }) + "\n")


# --- WSL hand-off (14/11/2026) -------------------------------------------------------------
# On a Windows PC, a repository whose CI needs Linux (Restoration-World's ci.yml downloads a
# Linux Godot binary) is released from a clone inside WSL: ci_mirror runs there and `issue`
# writes the receipt there. This hook runs on Windows. It read `git -C /home/u/repo` as a
# Windows path (C:\home\u\repo), failed, and refused every such push, receipt or not. It
# cannot verify a WSL receipt itself: the clone, the receipt and the ledger all live in WSL.
# So it hands the decision to the same gate installed inside WSL -- one owner of the rule,
# called, never copied -- after every refusal in hook() (force, --no-verify, target
# overrides, substitution, multiline) has already run on the whole command here.
# Whether a wsl.exe command releases is decided by the same normaliser as every other
# wrapper (_WRAPPER_VALUE_FLAGS["wsl"]), so `wsl.exe -- bash -lc "git push"` reaches here.
# Recognised by POSITIVE SHAPE only. Any other wsl.exe form that releases is refused: an
# unrecognised shape must not reach a pass by being reasoned about.
WSL_SHAPE = "wsl.exe [-d <distro>] [--cd /absolute/path] -- <command>"
WSL_GATE = 'exec python3 "$HOME/.claude/skills/pr-release-gate/scripts/pr_release_gate.py" hook'


def wsl_release_parts(command: str) -> tuple[str | None, str | None, list[str]] | None:
    """(distro, cd, inner tokens) for an admitted wsl.exe command; None when it is not wsl.exe
    or runs no command (`wsl -l -v`, `wsl --shutdown`).

    Raises ValueError for a wsl.exe command outside the admitted shape.
    """
    segments = shell_segments(command)
    if len(segments) != 1 or not segments[0]:
        return None
    tokens = segments[0]
    if not is_wsl_word(tokens[0]):
        return None
    if not _strip_wrapper(tokens)[0] and "--" not in tokens[1:]:
        return None
    distro = cd = None
    index = 1
    while index < len(tokens) and tokens[index] != "--":
        flag = tokens[index]
        value = tokens[index + 1] if index + 1 < len(tokens) else None
        if flag in ("-d", "--distribution") and value and distro is None \
                and re.fullmatch(r"[A-Za-z0-9._-]+", value):
            distro = value
        elif flag == "--cd" and value and cd is None and value.startswith("/"):
            cd = value
        else:
            raise ValueError(f"wsl.exe release command must be `{WSL_SHAPE}`; got {flag!r}")
        index += 2
    inner = tokens[index + 1:]
    if index >= len(tokens) or not inner:
        raise ValueError(f"wsl.exe release command must be `{WSL_SHAPE}`")
    return distro, cd, inner


def hook_payload(command: str, cwd: str | None = None) -> str:
    """The one place a hook payload is written for a gate this gate hands a command to
    (inside WSL, or on a registered ssh host). It reads no input."""
    tool_input: dict = {"command": command}
    payload: dict = {"tool_name": "Bash", "tool_input": tool_input}
    if cwd:
        tool_input["cwd"] = cwd
        payload["cwd"] = cwd
    return json.dumps(payload)


def wsl_delegated_hook(distro: str | None, cd: str | None, inner: list[str],
                       start_dir: str | None = None, runner=subprocess.run) -> int:
    """Ask the gate installed inside WSL about `inner`; refuse unless it allows.

    The gate starts where the user's command starts: in `cd` when one was given, otherwise in
    the caller's folder (`start_dir`), which wsl.exe translates exactly as it will for the
    command. Forcing `~` made the gate check a different repository (Codex P1, 14/11/2026).
    """
    payload = hook_payload(shlex.join(inner), cd)
    args = ["wsl.exe", *(["-d", distro] if distro else []), *(["--cd", cd] if cd else []),
            "--", "bash", "-lc", WSL_GATE]
    try:
        stdin_bytes = _stdin_bytes()
        proc = stdin_bytes.run(args, payload, runner=runner, capture_output=True,
                               timeout=1800, cwd=None if cd else start_dir)
    except (OSError, subprocess.SubprocessError, ImportError) as exc:  # no helper: fail closed
        return refuse("wsl-delegate-unrunnable", f"the release gate inside WSL could not run ({exc})")
    sys.stdout.write(proc.stdout or "")
    sys.stderr.write(proc.stderr or "")
    if proc.returncode != 0:
        return refuse("wsl-delegate-refused", f"the release gate inside WSL refused (exit {proc.returncode})")
    sys.stderr.write("PR release gate: allowed by the release gate inside WSL\n")
    return 0


# A RELEASE RUN ON A REGISTERED HOST OVER SSH is decided by the gate installed on that host
# (founder approval 06/12/2026, "approve 1-3", item 3: the agent pushes its own branch after the
# exact-commit gate passes). Mirror of the WSL hand-off above: this gate cannot read the remote
# repository, its receipt or its git aliases, so the same gate installed there is called, never
# copied, and its refusal is a refusal. The host's own pre-push hook runs the gate again when the
# push happens. Allow-list, not a model of ssh: exactly `ssh <host> '<one command>'`, no ssh
# options, a host listed in remote-gate-hosts.json, and an inner command made only of characters
# that bash and zsh read the same way, so the remote gate decides the exact text the remote shell
# runs. Any other ssh command that may release is refused.
SSH_SHAPE = "ssh <registered host> '<one plain command>'"
SSH_GATE = 'exec python3 "$HOME/.claude/skills/pr-release-gate/scripts/pr_release_gate.py" hook --attest'
# `hook --attest` prints this line, with the sha256 of the commands it allowed, after an allow
# and never after a refusal. Exit 0 alone is not an answer: a remote that exits 0 without
# deciding (an old gate, a wrapper, a broken install) must not read as approval.
HOOK_ALLOW_MARK = "PR_RELEASE_GATE_HOOK_ALLOW"


def hook_allow_line(commands: list[str]) -> str:
    digest = hashlib.sha256("\n".join(commands).encode("utf-8")).hexdigest()
    return f"{HOOK_ALLOW_MARK} sha256={digest}"
REMOTE_GATE_HOSTS_FILE = Path(__file__).resolve().parent.parent / "remote-gate-hosts.json"
_SSH_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SSH_PLAIN_INNER = re.compile(r"[A-Za-z0-9 \t\"'/._:@,=+-]+")


def remote_gate_hosts(path: Path | None = None) -> set[str]:
    """Hosts whose installed gate decides a release sent to them; empty when unreadable."""
    try:
        data = json.loads(Path(path or REMOTE_GATE_HOSTS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    hosts = data.get("hosts") if isinstance(data, dict) else None
    if not isinstance(hosts, list):
        return set()
    return {h for h in hosts if isinstance(h, str) and _SSH_HOST.fullmatch(h)}


def _is_ssh_word(word: str) -> bool:
    name = re.sub(r"['\"\\]", "", word).replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name in ("ssh", "ssh.exe")


def _text_may_release(text: str) -> bool:
    return bool(is_push_invocation(text) or literal_gh_pr_actions(text) or GH_PR_ANY.search(text)
                or PUSH_INTENT.search(text))


def ssh_release_parts(command: str, hosts: set[str] | None = None) -> tuple[str, str] | None:
    """(host, inner command text) for an admitted ssh release; None when the command is not
    ssh or sends nothing that may release.

    Raises ValueError for an ssh command that may release but is outside the admitted shape.
    """
    segments = shell_segments(command)
    if len(segments) != 1 or not segments[0] or not _is_ssh_word(segments[0][0]):
        return None
    tokens = segments[0]
    if not _text_may_release(" ".join(tokens[1:])):
        return None
    if len(tokens) != 3 or tokens[1].startswith("-") or not _SSH_HOST.fullmatch(tokens[1]):
        raise ValueError(f"an ssh release must be `{SSH_SHAPE}`, with no ssh options")
    host, inner = tokens[1], tokens[2]
    if host not in (remote_gate_hosts() if hosts is None else hosts):
        raise ValueError(f"ssh host {host!r} is not in remote-gate-hosts.json, so no installed "
                         "gate there can decide this release")
    if "\n" in inner or "\r" in inner or not _SSH_PLAIN_INNER.fullmatch(inner):
        raise ValueError("the command sent over ssh must be one plain command: letters, digits, "
                         "spaces, quotes and / . _ : @ , = + - only")
    inner_segments = shell_segments(inner)
    if len(inner_segments) != 1 or not inner_segments[0]:
        raise ValueError(f"an ssh release must be `{SSH_SHAPE}`: one unchained command")
    return host, inner


def ssh_delegated_hook(host: str, inner: str, runner=subprocess.run) -> int:
    """Ask the gate installed on `host` about `inner`; refuse unless it allows."""
    payload = hook_payload(inner)
    args = ["ssh", "-o", "BatchMode=yes", host, SSH_GATE]
    try:
        stdin_bytes = _stdin_bytes()
        proc = stdin_bytes.run(args, payload, runner=runner, capture_output=True,
                               timeout=1800, cwd=None)
    except (OSError, subprocess.SubprocessError, ImportError) as exc:  # no answer: fail closed
        return refuse("ssh-gate-unavailable", f"the release gate on {host} could not run ({exc})")
    stdout = proc.stdout or ""
    sys.stdout.write(stdout)
    sys.stderr.write(proc.stderr or "")
    if proc.returncode != 0:
        return refuse("ssh-gate-refused", f"the release gate on {host} refused (exit {proc.returncode})")
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines or lines[-1] != hook_allow_line([inner]):
        return refuse("ssh-gate-no-allow", f"the release gate on {host} gave no allow answer for this "
                      "command (expected its attested allow line as the last line of output)")
    sys.stderr.write(f"PR release gate: allowed by the release gate on {host}\n")
    return 0


def agent_forbidden_refusal(gh_actions: list) -> bool:
    """True (and the refusal written) when the command merges or readies a PR.

    No agent merges or marks a PR ready, receipt or not (founder ruling 24/11/2026, R2).
    Before, `merge` went through verify_receipt and `ready` through the green-check test, so
    an agent holding a receipt could do either. Tier 2 auto-merge is enabled only by the
    tier2-auto-merge workflow on GITHUB_TOKEN; Tier 1, and every CARSI PR, waits for Phill.
    `gh pr ready --undo` is decided before this and stays allowed."""
    forbidden = sorted({a for a in gh_actions if a in AGENT_FORBIDDEN_ACTIONS})
    if not forbidden:
        return False
    refuse("gh-pr-agent-forbidden", f"`gh pr {forbidden[0]}` is never run by an agent. Leave the "
           "PR as a draft with its receipt published; the tier2-auto-merge workflow enables "
           "auto-merge for Tier 2, and Phill readies or merges everything else.")
    return True


def non_draft_create_refusal(gh_actions: list, segments: list[list[str]]) -> bool:
    """True (and the refusal written) when the command opens a PR that gh would not make a draft.

    UNI-3547: with repository auto-merge on, the Tier 2 lane of skills-library #286 would merge
    a ready Tier 2 PR without Phill clicking Ready. Every `gh pr create` segment must carry
    --draft or -d after `create`, read by the same reader as --head; a value gh reads as false,
    a flag before `create`, or an unknown flag that may swallow --draft as its value is refused."""
    if "create" not in gh_actions:
        return False
    creates = [tokens for tokens in segments if gh_pr_action(tokens) == "create"]
    problem = None if creates else "the PR create could not be read"
    for tokens in creates:
        try:
            flags = _gh_create_flags(tokens)
        except ValueError as exc:  # a value flag with no value: gh would refuse it too
            flags, problem = None, str(exc)
        if flags is None:
            problem = problem or "the PR create could not be read"
            break
        before, _heads, unknown, draft, _tail = flags
        early = [token for token in before if token.startswith("-")]
        if early:
            problem = f"put flags after `create`, not before it ({early[0]!r})"
        elif unknown:
            problem = (f"{unknown[0]!r} is not a flag this gate knows, and it may take --draft "
                       "as its value")
        elif not draft:
            problem = "it carries no --draft, or a --draft gh reads as false"
        if problem:
            break
    if not problem:
        return False
    refuse("pr-create-not-draft", f"an agent opens a PR only as a draft: {problem}. Run "
           "`gh pr create --draft ...`. Tier 2 auto-merge would merge a ready PR without Phill "
           "clicking Ready.")
    return True


# A release through a service instead of a shell (UNI-3634), known by what the call does: its
# action's words and the thing it changes, never by the server's name or a list of actions. Every
# excuse below is an allow-list over ALL the action's words, so no one word can excuse the rest, and
# every input is read through Call.values, so no one input can hide another.
SERVICE_READS = frozenset({"get", "list", "search", "read", "find", "view", "fetch", "compare",
                           "download"})
SERVICE_READ_NOUNS = frozenset({
    "pull", "request", "pr", "file", "content", "commit", "ref", "tree", "release", "tag", "branch",
    "latest", "by", "review", "comment", "thread", "status", "check", "diff", "code", "issue",
    "repository", "repo", "all", "my", "open", "closed", "patch", "info", "mergeability", "reaction",
    "user", "recent", "in", "changed", "filename", "name", "combined", "blob", "workflow", "run",
    "job", "log", "step", "artifact", "author", "reviewer", "label", "of", "for"})
SERVICE_FILES = frozenset({"blob", "file", "content", "commit", "ref", "tree", "release", "tag", "push",
                           "merge", "pull", "pr", "ready"})
SERVICE_DISCUSSION = frozenset({
    "review", "comment", "note", "add", "create", "update", "edit", "delete", "write", "submit",
    "dismiss", "reply", "to", "resolve", "unresolve", "pending", "pull", "pr", "request", "commit",
    "issue", "thread", "reaction", "reviewer", "label", "remove", "from"})
SERVICE_TALK = frozenset({"review", "comment", "note", "thread", "reaction", "reviewer", "label"})
SERVICE_AUTO = frozenset({"auto", "merge", "pull", "request", "pr", "set", "enable", "update"})
SERVICE_AUTO_OFF = frozenset({"disable", "cancel", "pull", "request", "pr", "auto", "merge"})
SERVICE_PR_EDIT = frozenset({"update", "edit", "pull", "request", "pr"})
SERVICE_PR_NO_RELEASE = frozenset({"bind", "unbind", "close", "pull", "request", "pr"})
SERVICE_PR_TO_DRAFT = frozenset({"convert", "pull", "request", "pr", "to", "draft"})
SERVICE_TEXT = frozenset({"title", "body", "description", "comment", "message"})


def service_releases(call) -> bool:
    """True when this service call would publish code, open, ready or merge a pull request."""
    words = [word if len(word) < 3 or word.endswith(("ss", "us"))
             else word.removesuffix("es" if word.endswith("uses") else "s")
             for word in call.action.split("_")]
    for i in range(len(words) - 1):  # GitLab's name for a pull request
        if words[i:i + 2] == ["merge", "request"]:
            words[i] = "pull"
    said = set(words)
    if SERVICE_READS & said and SERVICE_READS | SERVICE_READ_NOUNS >= said:
        return False
    if {"auto", "merge"} <= said:  # turning auto-merge off releases nothing
        enabled = call.values("enabled")
        if enabled and all(value is False for value in enabled) and SERVICE_AUTO >= said:
            return False
        return not ({"disable", "cancel"} & said and SERVICE_AUTO_OFF >= said)
    if SERVICE_TALK & said and SERVICE_DISCUSSION >= said:
        return False
    pull = "pr" in said or {"pull", "request"} <= said
    if (pull or "diff" in said) and ({"merge", "ready"} & said or _asks_to_release(call)):
        return True
    if pull and {"update", "edit"} & said and SERVICE_PR_EDIT >= said:  # an edit, unless it changes the draft state
        return any(value is not True for value in call.values("draft"))
    if pull:
        return not (({"bind", "unbind", "close"} & said and SERVICE_PR_NO_RELEASE >= said)
                    or ({"convert", "draft"} <= said and SERVICE_PR_TO_DRAFT >= said))
    if "push" in said and {"git", "branch", "commit", "repo", "repository", "fork"} & said:
        return True
    if any(call.values("project_id")) and {"release", "tag"} & set(words[1:]):
        return True
    return _names_repository(call) and bool(SERVICE_FILES & said)


def _names_repository(call) -> bool:
    """An input with the word repo or repository in its name, whatever its other words (repo,
    repository_full_name, repo_slug), or GitLab's project with a branch, ref or tag. A folder on this
    machine (repo_path) is not one."""
    for name, value in call.items():
        words = set(name.split("_"))
        if value and {"repo", "repository"} & words and not {"path", "dir", "folder"} & words:
            return True
    return any(call.values("project_id")) and any(
        call.values("branch", "ref", "tag_name", "commit_message"))


def _asks_to_release(call) -> bool:
    """An input that is one word or name, not free text, and says to ready or merge."""
    return any(isinstance(value, str) and re.fullmatch(r"[A-Za-z_-]+", value)
               and {"ready", "merge"} & set(_tool_call().spell(value).split("_"))
               for name, value in call.items() if name not in SERVICE_TEXT)


def _tool_call():
    """hooks/lib/tool_call.py, loaded only by the hook. If it cannot load, the hook refuses."""
    lib = str(Path(__file__).resolve().parents[3] / "hooks" / "lib")
    if lib not in sys.path:
        sys.path.append(lib)
    import tool_call
    return tool_call


HOOK_ID = "pr-release-gate"


def _block_events():
    """hooks/lib/hook_block_events.py, or None when it is not installed beside this gate."""
    try:
        lib = str(Path(__file__).resolve().parents[3] / "hooks" / "lib")
        if lib not in sys.path:
            sys.path.append(lib)
        import hook_block_events
        return hook_block_events
    except Exception:  # noqa: BLE001 - logging is never a reason to change a decision
        return None


def record_block(reason_id: str) -> None:
    """Write one block event (constants only); never raises, never changes the decision."""
    try:
        events = _block_events()
        if events is not None:
            events.record(HOOK_ID, reason_id)
    except Exception:  # noqa: BLE001
        pass


def refuse(reason_id: str, text: str) -> int:
    """THE ONE WAY this gate refuses a hook call: log the block event, write the message, return 2.

    Every refusal in hook mode goes through here (the test walks the code to prove it), so a
    refusal with no event cannot be written. `reason_id` is a fixed constant of the call site,
    never text from the command."""
    record_block(reason_id)
    try:
        sys.stderr.write(f"PR release gate BLOCKED: {text}\n")
    except BaseException:  # noqa: BLE001 - a broken stderr must not turn a refusal into a crash
        pass
    return 2


def _hook_recorded() -> int:
    """_hook, plus a catch-all: a non-zero exit that wrote no event is still counted."""
    events = _block_events()
    before = events.events_recorded() if events is not None else 0
    code = _hook()
    if code != 0 and events is not None and events.events_recorded() == before:
        record_block("unclassified-refusal")
    return code


_HOOK_COMMANDS: list[str] = []


def hook(attest: bool = False) -> int:
    """The PreToolUse hook; every refusal is written to the shared block log.

    With `attest` (the ssh hand-off, see SSH_GATE) an allow also prints hook_allow_line for
    the commands judged, so the caller can tell a decision from a silent exit 0."""
    _HOOK_COMMANDS.clear()
    code = run_logged("pr_release_gate", _hook_recorded)
    if attest and code == 0 and _HOOK_COMMANDS:
        sys.stdout.write(hook_allow_line(_HOOK_COMMANDS) + "\n")
    return code


def _hook() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return refuse("malformed-payload", "malformed hook payload")
    events = _block_events()
    if events is not None:
        events.note_payload(payload)
    call = _tool_call().Call(payload) if isinstance(payload, dict) else None
    if call is None or not call.has_input:
        return refuse("missing-tool-input", "missing hook tool_input schema")
    tool = call.tool
    commands = call.commands()
    if not commands and tool in ("", "Bash", "PowerShell"):
        return refuse("missing-command", "missing hook command")
    # A server's own shell runs in a folder this hook cannot know, so a release there is refused
    # below. Every other check on the command's text is the same for every shell.
    served = tool.startswith("mcp__")
    if served and service_releases(call):
        return refuse("service-release", f"`{tool}` carries no release receipt, so this gate cannot "
            "check what it would publish. Push with git and open the draft with "
            "`pr_release_gate.py pr-create`, from the session's own shell. Ready and merge "
            "are Phill's.")
    if not commands:
        return 0
    _HOOK_COMMANDS[:] = list(commands)
    try:
        folder = call.folder()
    except ValueError as exc:
        return refuse("folder-invalid", f"{exc}")
    # Which of two commands a tool runs is not known, so each is judged, and the first refusal stands.
    for command in commands[1:]:
        refused = _hook_command(command, tool, folder)
        if refused:
            return refused
    return _hook_command(commands[0], tool, folder)


def _hook_command(command: str, tool: str, hook_cwd: str | None) -> int:
    served = tool.startswith("mcp__")
    if os.environ.get("PR_RELEASE_GATE_HUMAN_OVERRIDE") == "1" and (
        invokes(command, "git") or invokes(command, "gh")
    ):
        log_human_override(command)
        return 0
    global _HOOK_CWD
    _HOOK_CWD = str(hook_cwd) if hook_cwd else None  # one directory for every heredoc pass
    # A command run through wsl.exe executes inside WSL: its repository, git aliases and
    # receipt can be read only there, so a check here that reads them reads the wrong machine
    # ([Errno 2] on /home/u/repo). Its SHAPE is decided here, on the command as typed; the gate
    # installed inside WSL -- the same gate, called, never copied -- decides the command itself,
    # release or not (see wsl_release_parts). The text-only refusals below still run first.
    # One owner decides whether WSL runs anything (the normaliser); exactly one form is routed.
    # WSL behind another wrapper, inside sh -c, or in a compound command is refused: the host
    # gate would check the caller's repository instead of the one WSL acts on (Codex P1 on
    # 52c53c2b: `env wsl.exe --cd X -- git push` passed on a host receipt).
    try:
        wsl = wsl_release_parts(command)
    except ValueError as exc:
        return refuse("wsl-shape", f"{exc}")
    if wsl is None and wsl_runs_a_command(data_heredocs_removed(command)):
        return refuse("wsl-unchained", f"a command run through WSL must be one unchained command "
            f"starting with wsl.exe, as `{WSL_SHAPE}`")
    if wsl is None:
        reason = (hidden_release_reason(command, hook_cwd)
                  or hidden_release_reason(normalised_command(command), hook_cwd))
        if reason:
            return refuse("hidden-release", f"{reason}")
        for body in substitution_bodies(data_heredocs_removed(command)):
            reason = substitution_release_reason(body, hook_cwd)
            if reason:
                return refuse("substitution-hides-release", f"a shell substitution hides a release: {reason}")
    visible = inert_text_removed(command)
    if ("\n" in visible or "\r" in visible) and RELEASE_INTENT.search(visible):
        return refuse("multiline-git", "multiline Git/PR commands are forbidden")
    if substitution_near_git(command):
        return refuse("shell-substitution-near-git", "shell substitution around Git/PR commands is forbidden")
    typed_command, command = command, normalised_command(command)
    # normalised_command flattens newlines, so heredoc structure must be read BEFORE it: the
    # release decision below sees the command with proven-data heredoc bodies removed.
    release_view = normalised_command(data_heredocs_removed(typed_command))
    visible = inert_text_removed(release_view)
    git_run, deq = invokes(command, "git"), dequoted_text(command)
    if git_run and (NO_VERIFY.search(command) or NO_VERIFY.search(deq)):
        return refuse("no-verify-flag", "bypass/force flags are agent-forbidden")
    if git_run and (FORCE.search(command) or FORCE.search(deq)) and (
        PUSH_INTENT.search(command) or PUSH_INTENT.search(deq)
    ):
        return refuse("force-push-flag", "bypass/force flags are agent-forbidden")
    # After the force / --no-verify refusals above, which read the whole typed command, and
    # before the gh pr literal parser below: that parser reads the quoted inner command as a
    # lookalike. The inner command's gh pr actions are judged here and by the remote gate.
    try:
        ssh = ssh_release_parts(data_heredocs_removed(typed_command))
    except ValueError as exc:
        return refuse("ssh-release-unparsed", str(exc))
    if ssh is not None:
        if served:
            return refuse("ssh-release-served-shell", f"`{tool}` runs its own shell; run the ssh "
                          "release in the session's own shell")
        inner_actions = literal_gh_pr_actions(ssh[1])
        if agent_forbidden_refusal(inner_actions):
            return 2
        # Creating a PR is not handed over ssh: the draft is opened with
        # `pr_release_gate.py pr-create` from the session's own shell.
        if "create" in inner_actions:
            return refuse("ssh-pr-create", "a PR is not created over ssh; open the draft "
                          "with `pr_release_gate.py pr-create` from the session's own shell")
        return ssh_delegated_hook(*ssh)
    # Decided on shell-semantics words (dequoted), never on the blanked text alone.
    gh_actions = literal_gh_pr_actions(visible)
    if gh_pr_lookalike(visible):
        return refuse("gh-pr-lookalike", "gh pr action must be a literal recognised subcommand")
    if (GH_PR_ANY.search(visible) or GH_PR_ANY.search(dequoted_text(visible)) or gh_actions) and (
        not gh_actions or any(action not in RELEASE_ACTIONS | NONRELEASE_ACTIONS | UPDATE_ACTIONS
                              for action in gh_actions)
    ):
        return refuse("gh-pr-nonliteral", "gh pr action must be a literal recognised subcommand")
    # `gh pr ready --undo` puts a PR BACK to draft. It releases nothing, so it needs no
    # receipt and no green checks (25/09/2026: the gate refused it on a red PR, the one
    # moment it was needed).
    if is_draft_undo(command):
        sys.stderr.write("PR release gate: `ready --undo` returns a PR to draft; allowed\n")
        return 0
    if served and (is_push_invocation(release_view)
                   or any(action in RELEASE_ACTIONS | UPDATE_ACTIONS for action in gh_actions)
                   or (wsl is not None and not _release_is_plain(shlex.join(wsl[2])))
                   or (wsl is not None and is_push_invocation(shlex.join(wsl[2])))):
        return refuse("served-shell-release", f"`{tool}` runs its own shell, and this gate cannot tell "
            "which folder that shell is in. Run the release command in the session's own shell.")
    if wsl is not None:
        # The command inside an admitted wsl.exe call is held to the plain-release rule (see
        # release_not_plain) here, before WSL is asked, whatever gate version WSL has.
        # This runs before the update-branch exit: the gate inside WSL decides a
        # `gh pr update-branch` it is handed, against the repository WSL can read.
        if not _release_is_plain(shlex.join(wsl[2])):
            return 2
        # Decided here too, whatever gate version WSL has (see agent_forbidden_refusal).
        if agent_forbidden_refusal(gh_actions):
            return 2
        if non_draft_create_refusal(gh_actions, [wsl[2]]):
            return 2
        return wsl_delegated_hook(*wsl, start_dir=hook_cwd)
    has_gh_release = any(action in RELEASE_ACTIONS for action in gh_actions)
    # `gh pr update-branch` moves the PR head, so it takes the same path as every other
    # release below: the --repo / target refusals and the plain-release rule run first, and
    # update_branch_hook decides only a plain command. (Merging main's update-branch exit in
    # front of those checks admitted `flock X gh pr update-branch 7`, a wrapper that can
    # change where the command runs: kind K2 of UNI-3401.)
    has_update = any(action in UPDATE_ACTIONS for action in gh_actions)
    # A data heredoc's body (see _data_heredoc) is text written to a file. A note that
    # says "git push" is not a push (grill 18). Everything after this still reads `command`.
    is_push = is_push_invocation(release_view)
    if not is_push and not has_gh_release and not has_update:
        # A release the normaliser did not reach (behind an unknown program, as a path, in an
        # argument string) is still refused here, before the not-a-release exit.
        return 0 if _release_is_plain(data_heredocs_removed(typed_command)) else 2
    if (has_gh_release or has_update) and (
        gh_names_repo(command) or GH_REPO_ASSIGN.search(command)
        or GH_REPO_ASSIGN.search(typed_command) or os.environ.get("GH_REPO")
    ):
        return refuse("gh-repo-flag", "run gh PR actions from the target repo, not --repo")
    if is_push and (
        GIT_TARGET_OVERRIDE.search(command) or GIT_TARGET_OVERRIDE.search(typed_command)
        or os.environ.get("GIT_DIR") or os.environ.get("GIT_WORK_TREE")
    ):
        return refuse("git-target-override", "Git target-directory overrides are forbidden")
    # Deliberately LAST of the refusals: force, --no-verify and target-directory overrides are
    # all rejected above and unconditionally, so this can only ever waive the RECEIPT, never
    # another check. It announces, because a silent `return 0` is indistinguishable from a pass
    # -- that is exactly how #30 survived.
    # The repository a release targets is read from the caller's directory or `git -C`. A
    # word in front of the release (env -C, sudo -D, chroot ...) made the gate check one
    # repository while the command acted on another (Codex P1 on 26c8d0e9). Allow-list, not a
    # model of each wrapper: only a plain git / gh release is decided. After the refusals
    # above, so their more specific messages win; before the receipt and the waiver below.
    if not _release_is_plain(data_heredocs_removed(typed_command)):
        return 2
    # After the shape refusals above (their more specific messages win), before any receipt
    # check: no receipt makes an agent merge or ready a PR, or open one that is not a draft.
    if agent_forbidden_refusal(gh_actions):
        return 2
    if non_draft_create_refusal(gh_actions, shell_segments(command)):
        return 2
    if has_update:
        return update_branch_hook(command, typed_command, release_view, gh_actions,
                                  hook_cwd)
    if is_push and not has_gh_release and is_branch_deletion_only(command):
        sys.stderr.write(
            "PR release gate: branch-deletion push, receipt waived; no other check was skipped\n")
        return 0
    try:
        default_cwd = hook_cwd or os.getcwd()
        targets = release_targets(command, str(default_cwd))
        if len(targets) != 1 or not targets[0]:
            raise ValueError(
                "release command must target exactly one explicit repository context "
                f"(parsed {len(shell_segments(command))} command segment(s) from "
                f"{command.strip()!r}). Run the release action as a single unchained command, "
                "e.g. `git -C <repo> push`."
            )
        target = Path(str(targets[0])).expanduser()
        os.chdir(target)
        # A PR action publishes no commit: GitHub's checks on the head are read below.
        validated: dict = {}
        status = verify_receipt(validated=validated,
                                **({"push_command": command} if is_push else {"published": []}))
        if status == 0 and "create" in gh_actions:
            check_create_base(validated.get("receipt") or {}, None)
        if status == 0 and any(a in ("create", "ready") for a in gh_actions):
            status = publish_if_required(target)
        if status == 0 and "create" in gh_actions:
            problems = head_github_problems(run_git("rev-parse", "HEAD", cwd=target), str(target))
            if problems:
                raise ValueError("PR create refused until GitHub itself has run this exact head "
                                 "green: " + "; ".join(problems[:8]))
        if status == 0 and "ready" in gh_actions:
            problems = remote_checks_problems(command, str(target))
            if problems:
                raise ValueError("ready refused until every GitHub check on this head is green: "
                                 + "; ".join(problems[:8]))
        if status != 0:  # publication refused: its own message is already written
            record_block("receipt-publish-refused")
        return status
    except Exception as exc:
        return refuse("receipt-check-refused", f"{exc}")


SHA40 = re.compile(r"[0-9a-f]{40}")


def pr_head_oid(selector: str, cwd: Path) -> str:
    """The PR's head commit as GitHub reports it, for this repository's PR `selector`."""
    proc = subprocess.run(["gh", "pr", "view", *([selector] if selector else []),
                           "--json", "headRefOid", "--jq", ".headRefOid"],
                          cwd=cwd, capture_output=True, text=True)
    value = proc.stdout.strip()
    if proc.returncode or not SHA40.fullmatch(value):
        raise ValueError(f"could not read the PR head from GitHub: {proc.stderr.strip()[:200]}")
    return value


def update_branch_hook(command: str, typed_command: str, release_view: str,
                       gh_actions: list, hook_cwd: str | None) -> int:
    """`gh pr update-branch`: allowed only for a receipted head that IS the PR head.

    GitHub then merges main into the PR branch, which moves the head off the receipt.
    `resign-after-update` decides whether the receipt may follow (unchanged PR diff, green
    checks) or a fresh review is needed. Merge mode only: `--rebase` rewrites the commits
    that were reviewed, so there is no reviewed head left for a receipt to follow."""
    try:
        segments = shell_segments(command)
        if len(segments) != 1 or len(gh_actions) != 1 or is_push_invocation(release_view):
            raise ValueError("update-branch must be one plain command, not chained with anything else")
        tokens = segments[0]
        tokens = tokens[:next((i for i, t in enumerate(tokens) if t.startswith("#")), len(tokens))]
        if any(t == "--rebase" or t.startswith("--rebase=") for t in tokens):
            raise ValueError("update-branch --rebase rewrites the reviewed commits; only GitHub's "
                             "merge of main can carry a receipt (drop --rebase)")
        if (gh_names_repo(command) or GH_REPO_ASSIGN.search(command)
                or GH_REPO_ASSIGN.search(typed_command) or os.environ.get("GH_REPO")):
            raise ValueError("run gh PR actions from the target repo, not --repo")
        after = tokens[tokens.index("update-branch") + 1:]
        selector = next((t for t in after if not t.startswith("-")), "")
        if selector and not selector.isdigit():
            raise ValueError("name the PR by its number (or none, for this branch's PR)")
        default_cwd = hook_cwd or os.getcwd()
        targets = release_targets(command, str(default_cwd))
        if len(targets) != 1 or not targets[0]:
            raise ValueError("update-branch must target exactly one repository context")
        target = Path(str(targets[0])).expanduser()
        os.chdir(target)
        validated: dict = {}
        verify_receipt(target, rerun_tests=False, validated=validated)
        if "receipt" not in validated:
            return 0  # a declared-exempt repository: verify_receipt announced it
        head = validated["receipt"]["head_sha"]
        pr_head = pr_head_oid(selector, target)
        if pr_head != head:
            # Main moved again after an update whose checks went red (so the receipt could
            # not follow yet): the PR head is then GitHub's earlier merge, and updating once
            # more is the way out. Allowed only when the same chain rule resign-after-update
            # applies holds; the patch-id and green checks are still resign's to decide.
            if subprocess.run(["git", "cat-file", "-e", f"{pr_head}^{{commit}}"],
                              cwd=target, capture_output=True).returncode:
                raise ValueError(f"PR head {pr_head[:12]} is not the receipted head {head[:12]} "
                                 "and is not in this clone; run `git fetch origin` and retry. "
                                 "Only a receipted PR head, or GitHub's merges of main on top of "
                                 "it, may be brought up to date")
            try:
                main_merge_chain(target, head, pr_head)
            except (ValueError, RuntimeError) as exc:
                raise ValueError(f"PR head {pr_head[:12]} is not the receipted head {head[:12]} "
                                 f"and not only merges of main on top of it: {exc}") from exc
        sys.stderr.write(
            f"PR release gate: update-branch allowed for receipted head {head[:12]}. Once GitHub's "
            f"checks on the new merge commit finish green, run: python3 {Path(__file__).resolve()} "
            f"resign-after-update --repo-path {shlex.quote(str(Path(target).resolve()))}\n")
        return 0
    except Exception as exc:
        return refuse("update-branch-refused", f"{exc}")


def content_patch_id(root: Path, base: str, head: str) -> str:
    """git patch-id of the diff base..head: the PR's own change, without its line numbers.

    --verbatim, never --stable alone: the default patch-id drops whitespace, so a changed
    indent (a changed program, in Python) would read as the same patch. Every diff option
    that config could change is pinned, so two machines compute the same id."""
    diff = subprocess.run(
        ["git", "diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff",
         "--no-textconv", "--no-color", "--no-relative", "--diff-algorithm=myers", "-U3",
         f"-O{os.devnull}", "--src-prefix=a/", "--dst-prefix=b/", base, head, "--"],
        cwd=root, capture_output=True)
    if diff.returncode:
        raise ValueError(f"could not diff {base[:12]}..{head[:12]}: {diff.stderr.decode(errors='replace')[:200]}")
    if not diff.stdout.strip():
        raise ValueError(f"{base[:12]}..{head[:12]} has no diff; nothing was reviewed to carry")
    stdin_bytes = _stdin_bytes()
    proc = stdin_bytes.run(["git", "patch-id", "--verbatim"], diff.stdout, decode=False,
                           cwd=root, capture_output=True)
    lines = proc.stdout.decode(errors="replace").splitlines()
    value = lines[0].split()[0] if len(lines) == 1 and lines[0].split() else ""
    if proc.returncode or not SHA40.fullmatch(value):
        raise ValueError(f"git patch-id gave no single id for {base[:12]}..{head[:12]}")
    return value


def main_merge_chain(root: Path, receipted_head: str, new_head: str,
                     main_ref: str = "refs/remotes/origin/main") -> list[str]:
    """The one owner of "is new_head only GitHub merges of main on top of the receipted head?"

    Walks first parents from new_head back to receipted_head. Every commit on that walk must
    be a two-parent merge whose second parent is on main and whose tree is exactly git's
    clean merge of its parents (no edit of its own), and the walk must end on the
    receipted head itself. A chain of one is GitHub's single update-branch merge; a longer
    chain is the same merge done again after main moved (a red main, then its fix), with no
    re-sign in between. A plain commit anywhere in the chain, a merge of anything but main,
    or a walk that never reaches the receipted head refuses. The PR's own patch-id is the
    caller's check (content_patch_id), never repeated here. Returns the chain, newest first."""
    rows = run_git("rev-list", "--first-parent", "--parents", f"{receipted_head}..{new_head}",
                   cwd=root).splitlines()
    chain = [row.split() for row in rows]
    if not chain:
        raise ValueError(f"{new_head[:12]} is not GitHub's merge of main into the receipted "
                         f"head {receipted_head[:12]}: it adds no commit on top of it; a fresh "
                         "independent review is required")
    for index, (sha, *parents) in enumerate(chain):
        if len(parents) != 2:
            raise ValueError(f"{sha[:12]} in the chain from the receipted head "
                             f"{receipted_head[:12]} is a commit of its own, not a merge; it is "
                             "not GitHub's merge of main, so a fresh independent review is required")
        if subprocess.run(["git", "merge-base", "--is-ancestor", parents[1], main_ref],
                          cwd=root).returncode:
            raise ValueError(f"merge {sha[:12]} in the chain from the receipted head "
                             f"{receipted_head[:12]} merges {parents[1][:12]}, which is not on "
                             "main; it is not GitHub's merge of main, so a fresh independent "
                             "review is required")
        # The merge's tree must be exactly git's own clean merge of its parents. Without
        # this, a merge can carry an edit of its own that the final patch-id cannot see:
        # patch-id ignores hunk line numbers, so moving the reviewed edit to an identical
        # block elsewhere keeps the same id (Codex review, 23/11/2026). A conflicted merge
        # has a hand resolution nobody reviewed, so it refuses too; so does a git too old
        # for `merge-tree --write-tree` (2.38+), since then nothing was checked.
        merged = subprocess.run(["git", "merge-tree", "--write-tree", "--no-messages",
                                 parents[0], parents[1]], cwd=root, capture_output=True, text=True)
        clean_tree = merged.stdout.split()[0] if merged.stdout.split() else ""
        if merged.returncode == 1:
            raise ValueError(f"merge {sha[:12]} in the chain from the receipted head "
                             f"{receipted_head[:12]} did not merge cleanly; its conflict "
                             "resolution was never reviewed, so a fresh independent review is required")
        if merged.returncode or not SHA40.fullmatch(clean_tree):
            raise ValueError(f"could not recompute merge {sha[:12]} with `git merge-tree "
                             f"--write-tree` (needs git 2.38+): {merged.stderr.strip()[:200]}")
        if run_git("rev-parse", f"{sha}^{{tree}}", cwd=root) != clean_tree:
            raise ValueError(f"merge {sha[:12]} in the chain from the receipted head "
                             f"{receipted_head[:12]} is an evil merge: its tree is not git's "
                             "clean merge of its parents, so it carries an edit of its own; a "
                             "fresh independent review is required")
        below = chain[index + 1][0] if index + 1 < len(chain) else receipted_head
        if parents[0] != below:
            raise ValueError(f"{new_head[:12]} is not GitHub's merge of main into the receipted "
                             f"head {receipted_head[:12]}: its first-parent line does not reach "
                             "that head; a fresh independent review is required")
    return [sha for sha, *_ in chain]


def check_carried(root: Path, base: str, head: str, carried: object) -> tuple[str, str]:
    """Re-derive a carry: return the (base, head) whose review and mirror stand for `head`."""
    if not isinstance(carried, dict):
        raise ValueError("carried receipt: malformed carry record")
    reviewed_head, reviewed_base, patch_id = (
        carried.get("reviewed_head"), carried.get("reviewed_base"), carried.get("patch_id"))
    if not all(isinstance(v, str) and SHA40.fullmatch(v) for v in (reviewed_head, reviewed_base, patch_id)):
        raise ValueError("carried receipt: malformed carry record")
    if reviewed_head == head or subprocess.run(
            ["git", "merge-base", "--is-ancestor", reviewed_head, head], cwd=root).returncode:
        raise ValueError("carried receipt: the reviewed head is not an ancestor of this head")
    if content_patch_id(root, reviewed_base, reviewed_head) != patch_id:
        raise ValueError("carried receipt: the recorded patch-id is not the reviewed diff's")
    if content_patch_id(root, base, head) != patch_id:
        raise ValueError("carried receipt: this head's diff against main is not the reviewed "
                         "diff; a fresh independent review is required")
    return reviewed_base, reviewed_head


def remote_branch_head(root: Path, repo: str, branch: str) -> str:
    remote = _publication_api(f"repos/{repo}/branches/{quote(branch, safe='')}", root)
    sha = remote.get("commit", {}).get("sha") if isinstance(remote, dict) else None
    if not isinstance(sha, str) or not SHA40.fullmatch(sha):
        raise ValueError(f"could not read {repo} branch {branch} from GitHub")
    return sha


def write_receipt(root: Path, receipt: dict) -> Path:
    """Sign and write atomically: a reader never sees half a receipt."""
    receipt["signature"] = sign(receipt)
    target = receipt_path(root)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    temp.chmod(0o600)
    os.replace(temp, target)
    return target


def resign_after_update(args) -> int:
    """Carry a receipt across GitHub's update-branch merge, or refuse and say why.

    Carries only when ALL hold: the local HEAD holds a valid receipt; GitHub's branch head is
    reached from that head only by merges of main (main_merge_chain: one update-branch, or
    several when main moved again before a re-sign, never a commit of its own); the PR's
    diff against main is byte-identical to the reviewed diff (patch-id --verbatim); and every
    GitHub check on the new head is finished and green. Then the local branch fast-forwards to
    the merge, the receipt is re-signed for it, the ledger records the carry, and the receipt
    status is published where policy requires it. Otherwise nothing local changes."""
    root = Path(args.repo_path).expanduser().resolve()
    try:
        publication_environment()
        if declares_exemption(root):
            raise ValueError("this repository declares itself exempt; there is no receipt to carry")
        os.chdir(root)
        validated: dict = {}
        # Silent: this checks the OLD receipt before carrying it, and a PASS line for it
        # would read as the result of this command (UNI-3922).
        verify_receipt(root, rerun_tests=False, validated=validated, announce=False)
        old = validated.get("receipt")
        if not old:
            raise ValueError("no authenticated receipt to carry")
        root, old_head, old_base = repo_state(root)
        if old.get("head_sha") != old_head:
            raise ValueError("the receipt is not for the local HEAD")
        if "stacked_on" in old:
            raise ValueError(STACKED_NOT_CARRIED)
        repo = origin_github_repo(run_git("config", "--local", "--get", "remote.origin.url", cwd=root))
        branch = origin_upstream_branch(root, run_git("symbolic-ref", "--short", "HEAD", cwd=root))
        run_git("check-ref-format", "--branch", branch, cwd=root)
        new_head = remote_branch_head(root, repo, branch)
        if new_head == old_head:
            raise ValueError(f"{repo} branch {branch} has not been updated; it is still the "
                             "receipted head, so there is nothing to re-sign")
        run_git("fetch", "--no-tags", "origin", "+refs/heads/main:refs/remotes/origin/main",
                f"+refs/heads/{branch}:refs/remotes/origin/{branch}", cwd=root)
        if run_git("rev-parse", f"refs/remotes/origin/{branch}", cwd=root) != new_head:
            raise ValueError(f"{branch} moved while re-signing; run it again")
        main_merge_chain(root, old_head, new_head)
        new_base = run_git("merge-base", new_head, "refs/remotes/origin/main", cwd=root)
        carried = old.get("carried") or {}
        reviewed_head = carried.get("reviewed_head", old_head)
        reviewed_base = carried.get("reviewed_base", old_base)
        patch_id = content_patch_id(root, reviewed_base, reviewed_head)
        new_patch_id = content_patch_id(root, new_base, new_head)
        if new_patch_id != patch_id:
            raise ValueError(f"the merge changed the PR's own diff against main (patch-id "
                             f"{patch_id[:12]} -> {new_patch_id[:12]}); a fresh independent "
                             "review and `issue` are required for the new head")
        problems = head_github_problems(new_head, str(root), api=_gh_api)
        if problems:
            raise ValueError(f"GitHub's checks on the merge commit {new_head[:12]} are not all "
                             "green yet: " + "; ".join(problems[:8]))
        if not clean(root):
            raise ValueError("dirty worktree; nothing was changed")
        run_git("merge", "--ff-only", "--quiet", new_head, cwd=root)
        if run_git("rev-parse", "HEAD", cwd=root) != new_head:
            raise ValueError("local branch did not fast-forward to the merge commit")
        receipt = dict(old)
        receipt.update(head_sha=new_head, base_sha=new_base,
                       issued_at=datetime.now(timezone.utc).isoformat(),
                       carried={"reviewed_head": reviewed_head, "reviewed_base": reviewed_base,
                                "patch_id": patch_id, "previous_head": old_head})
        target = write_receipt(root, receipt)
        check: dict = {}
        try:
            verify_receipt(root, rerun_tests=False, validated=check, announce=False)
            if check.get("receipt") != {k: v for k, v in receipt.items() if k != "signature"}:
                raise ValueError("the receipt read back is not the one written")
            append_ledger({
                "schema": 1, "event": "resign-after-update", "head_sha": new_head,
                "base_sha": new_base, "root": str(root), "previous_head": old_head,
                "reviewed_head": reviewed_head, "patch_id": patch_id,
                "issued_at": receipt["issued_at"], "receipt_signature": receipt["signature"],
            })
        except Exception as exc:
            target.unlink(missing_ok=True)
            raise ValueError(f"carried receipt NOT issued: {exc}") from exc
        announce_pass(new_head, receipt)  # after the ledger line, as in issue (UNI-3922)
        print(f"PR_RELEASE_GATE_RESIGNED head={new_head} reviewed_head={reviewed_head} "
              f"patch_id={patch_id}")
        return publish_if_required(root)
    except Exception as exc:
        sys.stderr.write(f"PR release gate BLOCKED: {exc}\n")
        return 2


# --- take-main (UNI-3749, founder ruling 3/12/2026) -------------------------------------
#
# RestoreAssist#2758: review passed, and `issue` refused because one mirrored step failed on
# the branch alone while main already held the repair. `gh pr update-branch` needs a receipt on
# the PR head, a push needs a receipt, and a local merge was reserved to the founder. take-main
# is the one agent route: git's own clean merge of main, nothing pushed, nothing carried. The
# new head gets no receipt or review, so the whole of `issue` has to pass on it.

TAKE_MAIN_NEVER_MOVES = ("main", "master", "sandbox")


def take_main_checked_out(root: Path) -> str | None:
    """The branch checked out in `root`, or None when HEAD is detached."""
    proc = subprocess.run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
                          cwd=root, capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else None


def take_main_worktree(repo_path: str) -> tuple[Path, str]:
    """(root, head) of the named worktree, which must be the one this process stands in.

    Every lane shares one GitHub login, so owning the pull request grants nothing by itself:
    the boundary is the worktree the command is run from."""
    root, head, _ = repo_state(Path(repo_path).expanduser().resolve())
    try:
        here = Path(run_git("rev-parse", "--show-toplevel", cwd=Path.cwd())).resolve()
    except RuntimeError:
        here = None
    if here != root:
        raise ValueError(f"run take-main from inside the worktree it names ({root})")
    if declares_exemption(root):
        raise ValueError("this repository declares itself exempt, so a merged head here would "
                         "carry no review; take-main is not available")
    return root, head


def take_main_branch(root: Path) -> tuple[str, str]:
    """(local branch, pull-request head branch), neither of them one take-main may move."""
    branch = take_main_checked_out(root)
    if branch is None:
        raise ValueError("HEAD is detached; check out the pull request's branch first")
    pr_branch = origin_upstream_branch(root, branch)
    for name in (branch, pr_branch):
        if name in TAKE_MAIN_NEVER_MOVES:
            raise ValueError(f"take-main never moves {name}; it brings main into a pull "
                             "request's own branch")
    return branch, pr_branch


def take_main_refuse_receipted(root: Path, head: str) -> None:
    """Refuse a HEAD a receipt names: GitHub brings that one up to date and the receipt can
    follow it. A receipt for another head is left where it is and covers nothing new."""
    path = receipt_path(root)
    if not path.exists():
        return
    try:
        named = json.loads(path.read_text(encoding="utf-8"))["head_sha"]
        if not isinstance(named, str) or not SHA40.fullmatch(named):
            raise ValueError(f"its head_sha names no commit: {named!r:.60}")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"cannot read this worktree's receipt {path} ({exc}); take-main will "
                         "not guess whether it names HEAD") from None
    if named == head:
        raise ValueError("HEAD holds a release receipt: push it, run `gh pr update-branch <n>`, "
                         "then `resign-after-update`")


def take_main_pull_request(root: Path, repo: str, pr_branch: str, head: str) -> int:
    """The number of the one open pull request this branch may take main for, or refuse."""
    owner = repo.split("/", 1)[0]
    pulls = _publication_api(f"repos/{repo}/pulls?state=open&head={owner}:"
                             f"{quote(pr_branch, safe='/')}&per_page=100", root)
    if not isinstance(pulls, list) or len(pulls) != 1:
        found = len(pulls) if isinstance(pulls, list) else "no readable list"
        raise ValueError(f"take-main needs exactly one open pull request for {repo} branch "
                         f"{pr_branch}; GitHub reports {found}")
    try:
        pull = pulls[0]
        number, state, author = pull["number"], pull["state"], pull["user"]["login"]
        base_ref, base_repo = pull["base"]["ref"], pull["base"]["repo"]["full_name"]
        ref, sha = pull["head"]["ref"], pull["head"]["sha"]
        head_repo = pull["head"]["repo"]["full_name"]
    except (KeyError, TypeError):
        raise ValueError("could not read the pull request record GitHub returned") from None
    if state != "open" or ref != pr_branch:
        raise ValueError(f"GitHub returned a pull request that is not the open one for head "
                         f"branch {pr_branch}")
    if base_ref != "main":
        raise ValueError(f"pull request #{number} has base branch {base_ref}, not main")
    if {str(base_repo).casefold(), str(head_repo).casefold()} != {repo.casefold()}:
        raise ValueError(f"pull request #{number} must have {repo} as both its base repository "
                         f"and its head repository; it has {base_repo} and {head_repo}")
    me = _publication_api("user", root)
    login = me.get("login") if isinstance(me, dict) else None
    if not login or author != login:
        raise ValueError(f"pull request #{number} has author {author}, not the logged-in "
                         f"GitHub user {login}")
    if not isinstance(sha, str) or not SHA40.fullmatch(sha) or subprocess.run(
            ["git", "merge-base", "--is-ancestor", sha, head], cwd=root,
            capture_output=True).returncode:
        raise ValueError(f"the PR head {str(sha)[:12]} is not in this branch; fetch it and "
                         "reconcile before taking main")
    return number


def take_main_merge(root: Path, repo: str, head: str) -> tuple[str, str]:
    """(GitHub's main, the tree of git's clean merge of it with head). Resolves nothing."""
    try:
        merged = merge_with_main(root, head)
    except ValueError as exc:
        raise ValueError(f"take-main cannot merge main into this branch: {exc}. take-main never "
                         "resolves a conflict; that stays with the founder (lesson K-B3)") from None
    main = merged["main_sha"]
    reported = remote_branch_head(root, repo, "main")
    if reported != main:
        raise ValueError(f"GitHub reports main at {reported[:12]} but fetching origin gave "
                         f"{main[:12]}; run it again")
    if subprocess.run(["git", "merge-base", "--is-ancestor", main, head], cwd=root).returncode == 0:
        raise ValueError(f"main ({main[:12]}) is already in this branch; there is nothing to take")
    return main, merged["merged_tree"]


def take_main_observe(root: Path) -> dict:
    """What is checked out now, at what commit, and every uncommitted entry."""
    return {"branch": take_main_checked_out(root),
            "head": run_git("rev-parse", "HEAD", cwd=root),
            "dirty": run_git("status", "--porcelain", cwd=root).splitlines()}


def take_main_fast_forward(root: Path, new: str) -> subprocess.CompletedProcess:
    """Move the checked-out branch to `new` with nothing else joining in: no hooks, no
    autostash onto the stash stack every worktree shares, no ignored file overwritten."""
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "merge", "--ff-only", "--no-autostash",
         "--no-overwrite-ignore", "--quiet", new], cwd=root, capture_output=True, text=True)


def take_main_report_incomplete(root: Path, branch: str, head: str, new: str,
                                problem: str) -> None:
    """Say what is there after a move that did not end as intended. Resets nothing: a reset
    here would be a second check-then-act on a worktree that has just surprised us."""
    lines = [f"PR release gate TAKE-MAIN INCOMPLETE: {problem}",
             f"intended: {branch} from {head} to {new}", "ledger line written: no"]
    try:
        state = take_main_observe(root)
        lines += [f"checked-out branch is {state['branch'] or '(detached)'}",
                  f"HEAD is {state['head']}"]
        if state["dirty"]:
            lines.append("worktree is not clean; do not commit these, they may be main's files:")
            lines += [f"  {entry}" for entry in state["dirty"][:40]]
        else:
            lines.append("worktree is clean")
        moved = state["branch"]
        if moved and moved != branch and state["head"] == new:
            before = run_git("rev-parse", "--verify", "ORIG_HEAD", cwd=root)
            lines.append(f"{moved} moved instead; restore it with: "
                         f"git update-ref refs/heads/{moved} {before} {new}")
    except Exception as exc:
        lines.append(f"state UNKNOWN: {exc}")
    lines.append(f"if {branch} is at {new} and unpushed, undo with: git reset --keep {head}")
    sys.stderr.write("\n".join(lines) + "\n")


def take_main(args) -> int:
    """Bring GitHub's current main into the branch of this worktree's own open pull request,
    as one clean merge commit, so that the whole of `issue` can then run on it.

    Exit 0: the branch moved and the ledger says so. Exit 2: refused, no branch or file
    changed. Exit 3: the move started and did not end as intended; the report says what is
    there. Nothing is ever pushed, and no receipt or review follows the new head."""
    try:
        publication_environment()
        root, head = take_main_worktree(args.repo_path)
        os.chdir(root)
        branch, pr_branch = take_main_branch(root)
        if not clean(root):
            raise ValueError("the worktree is not clean; commit or remove every "
                             "`git status --porcelain` entry first")
        take_main_refuse_receipted(root, head)
        ensure_branch_not_reused(root, [pr_branch])
        repo = origin_github_repo(run_git("config", "--local", "--get", "remote.origin.url", cwd=root))
        number = take_main_pull_request(root, repo, pr_branch, head)
        main_sha, tree = take_main_merge(root, repo, head)
        # The worktree's own git identity, as a typed merge would use: this commit is pushed.
        new = run_git("commit-tree", tree, "-p", head, "-p", main_sha,
                      "-m", f"Merge branch 'main' into {pr_branch}", cwd=root)
        main_merge_chain(root, head, new, main_ref=main_sha)
        print(f"PR release gate take-main: moving {branch} from {head} to {new} (main "
              f"{main_sha}). Undo while unpushed: git reset --keep {head}", flush=True)
        if take_main_observe(root) != {"branch": branch, "head": head, "dirty": []}:
            raise ValueError("the branch, HEAD or worktree changed while take-main was checking; "
                             "take-main moved nothing")
    except Exception as exc:
        sys.stderr.write(f"PR release gate BLOCKED: {exc}\n")
        return 2
    try:
        proc = take_main_fast_forward(root, new)
        problem = None
        if proc.returncode:
            problem = f"git merge --ff-only exited {proc.returncode}: {proc.stderr.strip()[-300:]}"
        elif take_main_observe(root) != {"branch": branch, "head": new, "dirty": []}:
            problem = "the move did not leave the intended branch, clean, at the merge commit"
        else:
            append_ledger({
                "schema": 1, "event": "take-main", "root": str(root), "repo": repo,
                "branch": branch, "pr": number, "previous_head": head, "head_sha": new,
                "main_sha": main_sha, "issued_at": datetime.now(timezone.utc).isoformat()})
    except Exception as exc:  # the branch may have moved: report it, never "BLOCKED"
        problem = f"{type(exc).__name__}: {exc}"
    if problem is not None:
        take_main_report_incomplete(root, branch, head, new, problem)
        return 3
    print(f"PR_RELEASE_GATE_TOOK_MAIN branch={branch} previous={head} head={new} main={main_sha}")
    print(f"Nothing was pushed, and no receipt or review covers {new}. Next: note this "
          "unreceipted head on the card; run `issue` with a fresh independent review; push; "
          f"publish. Undo while unpushed: git reset --keep {head}")
    return 0


def pr_create(args) -> int:
    """RA-7106: the explicit-path release lane for PR creation (parity with the hook's
    `git -C` handling for pushes). A session whose cwd cannot be the target repo (pinned
    background jobs) invokes this instead of `gh pr create`; it is STRICTLY STRONGER
    than the hook it substitutes for: it re-verifies the full receipt chain at the
    explicit path itself and refuses before gh is ever executed. Always creates a DRAFT
    (gate step 7: draft until remote checks are green at the exact SHA)."""
    root = Path(args.repo_path).expanduser().resolve()
    if not root.is_dir():
        sys.stderr.write(f"PR release gate BLOCKED: repo path does not exist: {root}\n")
        return 2
    os.chdir(root)
    validated: dict = {}
    try:
        rc = verify_receipt(root, rerun_tests=False, validated=validated)
        check_create_base(validated.get("receipt") or {}, args.base)
    except Exception as exc:
        sys.stderr.write(f"PR release gate BLOCKED: {exc}\n")
        return 2
    if rc != 0:
        return rc
    try:
        ensure_branch_not_reused(root)
        rc = publish_if_required(root, getattr(args, "full_suite_wait", None))
        if rc != 0:
            return rc
        problems = head_github_problems(run_git("rev-parse", "HEAD", cwd=root), str(root))
        if problems:
            raise ValueError("PR create refused until GitHub itself has run this exact head "
                             "green: " + "; ".join(problems[:8]))
    except Exception as exc:
        sys.stderr.write(f"PR release gate BLOCKED: {exc}\n")
        return 2
    branch = run_git("symbolic-ref", "--short", "HEAD", cwd=root)
    cp = subprocess.run(
        ["gh", "pr", "create", "--draft", "--base", args.base, "--head", branch,
         "--title", args.title, "--body-file", args.body_file],
        cwd=root, text=True, capture_output=True,
    )
    sys.stdout.write(cp.stdout)
    sys.stderr.write(cp.stderr)
    return cp.returncode


RECEIPT_STATUS_CONTEXT = "nexus/release-receipt"
_ORIGIN_RE = re.compile(
    r"^(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
    r"([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+?)(?:\.git)?/?$")


def origin_github_repo(url: str) -> str:
    """owner/repo from a github.com origin URL; anything else is refused."""
    match = _ORIGIN_RE.match(url.strip())
    if not match or match.group(2) in {".", "..", ".git"}:
        raise ValueError(f"origin is not a github.com repository URL: {url.strip()!r}")
    return f"{match.group(1)}/{match.group(2)}"


def origin_upstream_branch(root: Path, branch: str) -> str:
    """The origin branch `branch` tracks, else `branch` itself (RA-7791).

    A worktree on local `ug-dep-1154` tracking `origin/dependabot/...` was refused as
    "remote ug-dep-1154 is absent". Read with --local like the origin URL: one file, no
    includes. Any other upstream (another remote, a local one) keeps the local name."""
    try:
        remote = run_git("config", "--local", "--get", f"branch.{branch}.remote", cwd=root)
        merge = run_git("config", "--local", "--get", f"branch.{branch}.merge", cwd=root)
    except RuntimeError:  # no upstream configured
        return branch
    if remote == "origin" and merge.startswith("refs/heads/") and merge != "refs/heads/":
        return merge[len("refs/heads/"):]
    return branch


def publication_environment() -> None:
    redirected = redirecting_env_names()
    if redirected:
        raise ValueError("publication target is redirected by " + ", ".join(sorted(redirected)))


def _publication_api(path: str, root: Path) -> object:
    """Read only github.com; never let gh's default repository/host choose policy."""
    cp = subprocess.run(["gh", "api", path, "--hostname", "github.com"],
                        cwd=root, text=True, capture_output=True)
    if cp.returncode:
        # GitHub distinguishes an unprotected branch, and a protected branch with no
        # required checks, from an inaccessible repository. A generic 404/403 is not
        # evidence that no required checks exist.
        if path.endswith("/protection/required_status_checks"):
            try:  # one meaning only: a repeated "message" key must not choose "not protected"
                body = _merge_ready_module().strict_json(cp.stdout)
            except (ValueError, TypeError):
                body = {}
            if body.get("message") in ("Branch not protected", "Required status checks not enabled"):
                return {"contexts": [], "checks": []}
        raise ValueError(f"could not read publication prerequisite {path}: {cp.stderr.strip()[:200]}")
    return _merge_ready_module().strict_json(cp.stdout)


def publication_identity(root: Path) -> tuple[str, str, str, str, str]:
    _, head, base = repo_state(root)
    if not clean(root):
        raise ValueError("publication requires a clean worktree")
    repo = origin_github_repo(run_git("config", "--local", "--get", "remote.origin.url", cwd=root))
    branch = origin_upstream_branch(root, run_git("symbolic-ref", "--short", "HEAD", cwd=root))
    remote = _publication_api(f"repos/{repo}/branches/{quote(branch, safe='')}", root)
    if not isinstance(remote, dict) or remote.get("commit", {}).get("sha") != head:
        raise ValueError(f"{repo} branch {branch} is not the exact local head; push the verified candidate first")
    main = _publication_api(f"repos/{repo}/branches/main", root)
    main_tip = main.get("commit", {}).get("sha") if isinstance(main, dict) else None
    if not isinstance(main_tip, str) or not re.fullmatch(r"[0-9a-f]{40}", main_tip):
        raise ValueError("could not establish current GitHub main tip")
    # base binds the reviewed merge-base, not main's moving tip. Pin the live tip
    # only for drift during this publication attempt; unrelated prior merges are valid.
    return repo, branch, head, base, main_tip


def publication_policy(root: Path, repo: str) -> tuple[list[tuple[str, int | None]], str]:
    """Union of classic branch protection and effective repository/organisation rules."""
    classic = _publication_api(f"repos/{repo}/branches/main/protection/required_status_checks", root)
    if not isinstance(classic, dict) or not isinstance(classic.get("contexts"), list) or not isinstance(classic.get("checks"), list):
        raise ValueError("malformed required status-check policy")
    checks = list(classic["checks"])
    known = {c.get("context") for c in checks if isinstance(c, dict)}
    for context in classic["contexts"]:
        if context not in known:
            checks.append({"context": context, "app_id": None})
    all_rules = []
    for page in range(1, 21):
        rules = _publication_api(f"repos/{repo}/rules/branches/main?per_page=100&page={page}", root)
        if not isinstance(rules, list):
            raise ValueError("malformed effective branch rules")
        all_rules.extend(rules)
        for rule in rules:
            if not isinstance(rule, dict) or not isinstance(rule.get("type"), str):
                raise ValueError("malformed effective branch rule")
            if rule["type"] == "required_status_checks":
                required = rule.get("parameters", {}).get("required_status_checks")
                if not isinstance(required, list):
                    raise ValueError("malformed ruleset required status checks")
                checks.extend({"context": c.get("context"), "app_id": c.get("integration_id")}
                              for c in required if isinstance(c, dict))
                if any(not isinstance(c, dict) for c in required):
                    raise ValueError("malformed ruleset check")
        if len(rules) < 100:
            break
    else:
        raise ValueError("effective branch policy exceeds 20 pages; refusing partial policy")
    normalized = set()
    for check in checks:
        if not isinstance(check, dict) or not isinstance(check.get("context"), str) or not check["context"]:
            raise ValueError("malformed required check context")
        app = check.get("app_id")
        if app is not None and (type(app) is not int or app == 0 or app < -1):
            raise ValueError("malformed required check publisher binding")
        normalized.add((check["context"], None if app == -1 else app))
    fingerprint = hashlib.sha256(canonical({"classic": classic, "rules": all_rules})).hexdigest()
    return sorted(normalized, key=lambda c: (c[0], c[1] or -1)), fingerprint


def publication_checks(root: Path, repo: str, head: str) -> tuple[list[dict], list[dict]]:
    runs, statuses = [], []
    seen = set()
    total = None
    for page in range(1, 21):
        body = _publication_api(f"repos/{repo}/commits/{head}/check-runs?filter=latest&per_page=100&page={page}", root)
        if not isinstance(body, dict) or type(body.get("total_count")) is not int or not isinstance(body.get("check_runs"), list):
            raise ValueError("malformed check-run page")
        if total is not None and total != body["total_count"]:
            raise ValueError("check-run pagination changed during observation; retry")
        total = body["total_count"]
        batch = body["check_runs"]
        for run in batch:
            if not isinstance(run, dict) or type(run.get("id")) is not int or run["id"] in seen or run.get("head_sha") != head:
                raise ValueError("partial, duplicate or wrong-head check-run page")
            seen.add(run["id"])
            runs.append(run)
        if len(runs) == total:
            break
        if not batch or len(runs) > total:
            raise ValueError("partial check-run pagination")
    else:
        raise ValueError("check runs exceed 20 pages; refusing partial checks")
    seen = set()
    for page in range(1, 21):
        batch = _publication_api(f"repos/{repo}/commits/{head}/statuses?per_page=100&page={page}", root)
        if not isinstance(batch, list):
            raise ValueError("malformed classic status page")
        for status in batch:
            if not isinstance(status, dict) or type(status.get("id")) is not int or status["id"] in seen or not isinstance(status.get("context"), str):
                raise ValueError("partial or duplicate classic status page")
            seen.add(status["id"])
            statuses.append(status)
        if len(batch) < 100:
            break
    else:
        raise ValueError("statuses exceed 20 pages; refusing partial statuses")
    try:
        workflows = _publication_api(f"repos/{repo}/actions/runs?head_sha={head}&per_page=100", root)
    except Exception:  # noqa: BLE001 - unread workflows supersede nothing; every run is judged
        workflows = None
    return without_superseded_runs(runs, workflows, head), statuses


class MissingRequiredCheck(ValueError):
    """A required check has no run on the head at all (as against one that ran and failed)."""


CONFLICTING_PR = "PR conflicts with main; GitHub cannot run CI. Rebuild or update the branch first"


def pr_conflicts_with_main(root: Path, repo: str, head: str) -> bool:
    """True only when GitHub itself says the open PR for exactly `head` cannot merge.

    Ledger kind 2, 24/11/2026 09:24Z (CARSI #1348): GitHub runs no pull_request CI on a
    conflicting PR, so its required checks are simply absent and publish said "absent or
    wrong publisher". The commit's PR list carries mergeable=null; only pulls/N computes it
    (#1348 read mergeable=false, mergeable_state=dirty). A diagnosis only: any failure,
    a null (not yet computed) answer or no open PR on this head returns False, and the
    caller keeps its own refusal. It never turns a refusal into a pass."""
    try:
        pulls = _publication_api(f"repos/{repo}/commits/{head}/pulls", root)
        for pr in pulls if isinstance(pulls, list) else []:
            if not isinstance(pr, dict) or pr.get("state") != "open" or type(pr.get("number")) is not int:
                continue
            if (pr.get("head") or {}).get("sha") != head:
                continue
            detail = _publication_api(f"repos/{repo}/pulls/{pr['number']}", root)
            if (isinstance(detail, dict) and (detail.get("head") or {}).get("sha") == head
                    and detail.get("mergeable") is False):
                return True
    except Exception:  # noqa: BLE001 - a failed diagnosis keeps the original refusal
        return False
    return False


def checked_prerequisites(root: Path, repo: str, head: str, policy: list, runs: list,
                          statuses: list) -> None:
    """publication_prerequisites, naming a conflicting PR as the cause of an absent check, and
    the workflow to start by hand when GitHub made no run. A conflicting PR gets no such hint:
    starting one by hand would not make it mergeable."""
    try:
        publication_prerequisites(policy, runs, statuses)
    except ValueError as exc:
        if isinstance(exc, MissingRequiredCheck) and pr_conflicts_with_main(root, repo, head):
            raise ValueError(CONFLICTING_PR) from None
        hint = hand_start_hint(root, head, runs, publication_reader(root, repo))
        raise type(exc)(f"{exc}{hint}") from exc


def publication_prerequisites(policy: list, runs: list, statuses: list) -> None:
    for context, app in policy:
        matching = [r for r in runs if r.get("name") == context and
                    (app is None or (r.get("app") or {}).get("id") == app)]
        if context != RECEIPT_STATUS_CONTEXT:
            # Both a check and a classic status bearing the required name must pass.
            latest = next((s for s in statuses if s["context"] == context), None)
            if latest is not None and latest.get("state") != "success":
                raise ValueError(f"required status {context}: {latest.get('state') or 'unknown'}")
            if not matching and (latest is None or app is not None):
                raise MissingRequiredCheck(f"required check {context}: absent or wrong publisher")
        # Only our classic status is produced later. Any observed same-name check
        # still has to pass, including checks introduced during the POST/readback.
        for run in matching:
            if run.get("status") != "completed" or run.get("conclusion") != "success":
                raise ValueError(f"required check {context}: {run.get('conclusion') or run.get('status') or 'unknown'}")
    advisory = [r.get("name", "?") for r in runs if
                r.get("name") not in {p[0] for p in policy} and r.get("conclusion") not in ("success",)]
    if advisory:
        sys.stderr.write("Publication advisory checks (not required by policy): " + ", ".join(advisory) + "\n")


def publication_reader(root: Path, repo: str):
    """Read this repository by name: gh's default one could be a fork's parent."""
    return lambda path: _publication_api(f"repos/{repo}/{path}", root)


def publication_full_suite(root: Path, repo: str, head: str, runs: list) -> None:
    problems = full_suite_problems(root, head, runs)
    if problems:
        raise ValueError("; ".join(problems)
                         + hand_start_hint(root, head, runs, publication_reader(root, repo)))


def published_status(statuses: list, receipt: dict, actor: int) -> bool:
    latest = next((s for s in statuses if s["context"] == RECEIPT_STATUS_CONTEXT), None)
    description = f"PASS reviewer={receipt['reviewer_agent']} review={receipt['review_report_sha256'][:12]}"
    return bool(latest and latest.get("state") == "success" and
                (latest.get("creator") or {}).get("id") == actor and latest.get("description") == description)


def publish(args) -> int:
    """Resume the already-pushed, signed candidate; never push, issue or merge."""
    root = Path(args.repo_path).expanduser().resolve()
    try:
        publication_environment()
        validated: dict = {}
        rc = verify_receipt(root, rerun_tests=False, validated=validated)
        if rc:
            return rc
        receipt = validated.get("receipt")
        if not receipt:
            raise ValueError("no authenticated receipt to publish")
        identity = publication_identity(root)
        repo, _, head, base, _ = identity
        if receipt.get("head_sha") != head or receipt.get("base_sha") != base:
            raise ValueError("candidate changed after receipt verification")
        policy = publication_policy(root, repo)
        actor = _publication_api("user", root)
        if not isinstance(actor, dict) or type(actor.get("id")) is not int:
            raise ValueError("could not establish authenticated status publisher")
        # A classic status cannot satisfy a required GitHub App binding.
        if any(c == RECEIPT_STATUS_CONTEXT and app is not None for c, app in policy[0]):
            raise ValueError("receipt context requires a GitHub App publisher; raw attester cannot satisfy it")
        runs, statuses = publication_checks(root, repo, head)
        # RA-8653: the command-line lanes start an absent declared full suite and wait for it.
        # The hook passes no wait (it holds a tool call open) and keeps naming the way instead.
        wait = getattr(args, "full_suite_wait", None)
        if wait is not None:
            runs, statuses = start_full_suite(root, repo, identity[1], head, base, runs,
                                              statuses, wait)
        checked_prerequisites(root, repo, head, policy[0], runs, statuses)
        publication_full_suite(root, repo, head, runs)
        if publication_identity(root) != identity or publication_policy(root, repo) != policy:
            raise ValueError("publication identity or required-check policy changed; retry")
        # Re-observe checks as well: a rerun or newer failure must supersede old success.
        runs, statuses = publication_checks(root, repo, head)
        checked_prerequisites(root, repo, head, policy[0], runs, statuses)
        publication_full_suite(root, repo, head, runs)
        revalidated: dict = {}
        if verify_receipt(root, rerun_tests=False, validated=revalidated) != 0 or revalidated.get("receipt") != receipt:
            raise ValueError("authenticated receipt changed before publication")
        if publication_identity(root) != identity or publication_policy(root, repo) != policy:
            raise ValueError("publication identity or policy changed before attestation")
        if not published_status(statuses, receipt, actor["id"]):
            rc = attest(argparse.Namespace(repo_path=str(root)))
        else:
            rc = 0
        # The POST's exit alone is never success, including a lost acknowledgement.
        runs, statuses = publication_checks(root, repo, head)
        checked_prerequisites(root, repo, head, policy[0], runs, statuses)
        publication_full_suite(root, repo, head, runs)
        if publication_identity(root) != identity or publication_policy(root, repo) != policy:
            raise ValueError("publication identity or policy drifted during attestation")
        if not published_status(statuses, receipt, actor["id"]):
            raise ValueError(f"attestation has no latest trusted success readback (attest exit {rc})")
        final: dict = {}
        if verify_receipt(root, rerun_tests=False, validated=final) != 0 or final.get("receipt") != receipt:
            raise ValueError("authenticated receipt changed during publication readback")
        print(f"PR_RELEASE_GATE_PUBLISHED repo={repo} head={head} context={RECEIPT_STATUS_CONTEXT}")
        return 0
    except Exception as exc:
        sys.stderr.write(f"PR release publication BLOCKED: {exc}\n")
        return 2


def publish_if_required(root: Path, full_suite_wait: float | None = None) -> int:
    """`full_suite_wait`: None never starts or waits on the declared full suite (the hook);
    a number starts it when absent and waits that long (pr-create, RA-8653)."""
    publication_environment()
    repo = origin_github_repo(run_git("config", "--local", "--get", "remote.origin.url", cwd=root))
    if any(context == RECEIPT_STATUS_CONTEXT for context, _ in publication_policy(root, repo)[0]):
        return publish(argparse.Namespace(repo_path=str(root), full_suite_wait=full_suite_wait))
    return 0


def attest(args) -> int:
    """Publish the verified receipt to GitHub as a commit status on the exact pushed head.

    WHY (founder ruling 27/09/2026): `main` requires the `nexus/release-receipt` status,
    and branch protection enforces admins, so GitHub refuses to merge any PR whose head
    commit never passed this gate -- whichever account holds the token. The status is
    bound to one SHA, so any later commit drops it and needs a fresh receipt. Posting is
    refused unless the full receipt chain verifies here AND the remote branch head is
    exactly the receipted head: a receipt for a commit nobody pushed attests nothing."""
    root = Path(args.repo_path).expanduser().resolve()
    if not root.is_dir():
        sys.stderr.write(f"PR release gate BLOCKED: repo path does not exist: {root}\n")
        return 2
    # Every git call below must answer from --repo-path. GIT_DIR and its kin point git at
    # another repository; GIT_CONFIG_COUNT/KEY_n/VALUE_n inject config such as
    # url.*.insteadOf; GH_HOST and GH_REPO point gh elsewhere. A denylist kept missing the
    # next one, so every GIT_* is refused except three that only choose an editor, a
    # pager or a credential prompt, plus Cloudroom's hook-only GIT_CONFIG triple
    # (see redirecting_env_names).
    redirected = redirecting_env_names()
    if redirected:
        sys.stderr.write("PR release gate BLOCKED: git is redirected by "
                         f"{', '.join(redirected)}; attest reads only --repo-path\n")
        return 2
    os.chdir(root)
    try:
        # Refuse, not decide: verify_receipt returns 0 for a declared exemption, and an
        # exempt repository has no receipt this status could stand for.
        if declares_exemption(root):
            raise ValueError("this repository declares itself exempt from the gate; "
                             "there is no receipt to attest")
        validated: dict = {}
        rc = verify_receipt(root, rerun_tests=False, validated=validated)
        if rc != 0:
            return rc
        # Only the receipt verify_receipt itself read and checked may choose the SHA.
        # The file is not read again: a receipt rewritten after verification, signed or
        # not, would otherwise pick which commit gets the status.
        if "receipt" not in validated:
            raise ValueError("verification returned no receipt to attest")
        receipt = validated["receipt"]
        root, head, _ = repo_state(root)
        branch = origin_upstream_branch(root, run_git("symbolic-ref", "--short", "HEAD", cwd=root))
        receipted = receipt.get("head_sha")
        if receipted != head:
            raise ValueError(f"HEAD is {head}, but the receipt was issued for {receipted}")
        # origin as this repository's own config file records it: --local reads one file
        # with includes off, and `config --get` applies no url.*.insteadOf rewrite, which
        # `remote get-url` would. Not gh's default repo either (a fork or an override).
        repo = origin_github_repo(run_git("config", "--local", "--get", "remote.origin.url", cwd=root))
        # The pushed head is read from the same GitHub repository the status is posted to,
        # so no git transport, rewrite or proxy stands between the check and the post.
        # Every character encoded: '#' or '?' in a valid ref name would otherwise end the
        # path, and GitHub would answer for the prefix branch instead (review e8ec861b).
        # --hostname pins both calls to github.com, where origin was validated: GH_CONFIG_DIR
        # or XDG_CONFIG_HOME can otherwise make gh's default host another server (review 536c61e).
        cp = subprocess.run(["gh", "api", f"repos/{repo}/branches/{quote(branch, safe='')}", "--jq", ".commit.sha",
                             "--hostname", "github.com"],
                            cwd=root, text=True, capture_output=True)
        remote = cp.stdout.strip() if cp.returncode == 0 else ""
        if remote != receipted:
            raise ValueError(f"{repo} branch {branch} is {remote or 'absent'}, "
                             f"not receipted head {receipted}")
        # R1: every writer of the receipt status holds this rule, not only `publish`. The
        # status is never posted while the declared full-suite check on the head is pending,
        # failed, skipped, cancelled or absent.
        if _affected_module().declared_full_suite_checks(root, receipted):
            publication_full_suite(root, repo, receipted, publication_checks(root, repo, receipted)[0])
    except Exception as exc:
        sys.stderr.write(f"PR release gate BLOCKED: {exc}\n")
        return 2
    description = (f"PASS reviewer={receipt['reviewer_agent']} "
                   f"review={receipt['review_report_sha256'][:12]}")
    cp = subprocess.run(
        ["gh", "api", "--method", "POST", f"repos/{repo}/statuses/{receipted}",
         "-f", "state=success", "-f", f"context={RECEIPT_STATUS_CONTEXT}",
         "-f", f"description={description}", "--hostname", "github.com"],
        cwd=root, text=True, capture_output=True,
    )
    if cp.returncode != 0:
        sys.stderr.write(cp.stderr)
        return cp.returncode
    print(f"PR_RELEASE_GATE_ATTESTED repo={repo} head={head} context={RECEIPT_STATUS_CONTEXT}")
    return 0


def pull_request_number(text: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,9}", text):
        raise argparse.ArgumentTypeError(f"{text!r} is not a pull request number")
    return int(text)


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    issue_parser = sub.add_parser("issue")
    preflight_parser = sub.add_parser(
        "preflight", help="issue's cheap checks only: no --test command, no lock (RA-8585)")
    for each in (issue_parser, preflight_parser):
        each.add_argument("--primary-agent", required=True, choices=("claude", "codex"))
        each.add_argument("--review-report", required=True)
        each.add_argument("--test", action="append", default=[])
        each.add_argument("--expect-branch", default=None,
                          help="refuse unless HEAD is on exactly this branch")
        each.add_argument("--parent-pr", type=pull_request_number, default=None,
                          help="number of the open pull request this branch is built on: the CI "
                               "mirror counts changed files from its receipted head, as GitHub "
                               "does (UNI-4133). Nothing else is measured from it")
    issue_parser.add_argument(
        "--heavy-lock", default=None,
        help="flock this file for the --test commands and the mirror, after the cheap checks "
             "pass (RA-8585); the checks run again once the lock is won")
    issue_parser.add_argument("--lock-timeout", type=float, default=14400.0,
                              help="seconds to wait for --heavy-lock before refusing")
    issue_parser.add_argument("--held-heavy-lock", default=None, help=argparse.SUPPRESS)
    for each in (issue_parser, preflight_parser):
        each.add_argument(
            "--affected-tests", action="store_true",
            help="R1: add the command that runs only the tests this change can affect, or the "
                 "full suite under the per-repo heavy lock when that cannot be computed")
        each.add_argument("--full-command", default=None,
                          help="with --affected-tests: the repository's full-suite command")
    verify_parser = sub.add_parser("verify")
    # git's pre-push hook passes the ref lines it was handed (UNI-3381).
    verify_parser.add_argument("--pre-push-refs", default=None)
    verify_parser.add_argument("--pre-push-remote", default=None)
    hook_parser = sub.add_parser("hook")
    hook_parser.add_argument("--attest", action="store_true")
    provision_parser = sub.add_parser("provision")
    provision_parser.add_argument("--repo-path", default=None)
    create_parser = sub.add_parser("pr-create")
    create_parser.add_argument("--repo-path", required=True)
    create_parser.add_argument("--base", default="main")
    create_parser.add_argument("--title", required=True)
    create_parser.add_argument("--body-file", required=True)
    # RA-8653: seconds to wait for an absent or running declared full-suite check, after
    # starting its declared workflow once on the head when it has no run. 0 starts, never waits.
    create_parser.add_argument("--full-suite-wait", type=float, default=FULL_SUITE_WAIT)
    attest_parser = sub.add_parser("attest")
    attest_parser.add_argument("--repo-path", required=True)
    publish_parser = sub.add_parser("publish")
    publish_parser.add_argument("--repo-path", required=True)
    publish_parser.add_argument("--full-suite-wait", type=float, default=FULL_SUITE_WAIT)
    resign_parser = sub.add_parser("resign-after-update")
    resign_parser.add_argument("--repo-path", required=True)
    take_main_parser = sub.add_parser(
        "take-main", help="merge GitHub's main into this worktree's open-PR branch; no push")
    take_main_parser.add_argument("--repo-path", required=True)
    args = parser.parse_args()
    if args.action == "take-main":
        return take_main(args)
    if args.action == "resign-after-update":
        return resign_after_update(args)
    if args.action in ("issue", "preflight"):
        try:
            derive_heavy_lock(args, provision_root(None))
        except ValueError as exc:
            print(f"PR release gate refused: {exc}", file=sys.stderr)
            return 1
        return issue(args) if args.action == "issue" else preflight(args)
    if args.action == "verify":
        return verify_receipt(destinations=pre_push_branches(args.pre_push_refs)
                              if args.pre_push_refs else (),
                              pushed_commits=pre_push_commits(args.pre_push_refs)
                              if args.pre_push_refs else (),
                              pre_push_remote=args.pre_push_remote
                              if args.pre_push_refs else None,
                              published=pre_push_refs(args.pre_push_refs,
                                                      args.pre_push_remote or "")
                              if args.pre_push_refs else None)
    if args.action == "provision":
        provision(provision_root(args.repo_path))
        return 0
    if args.action == "pr-create":
        return pr_create(args)
    if args.action == "attest":
        return attest(args)
    if args.action == "publish":
        return publish(args)
    return hook(attest=bool(getattr(args, "attest", False)))


try:  # one block-log format for every blocking hook: hooks/lib/block_log.py
    import os as _bl_os
    sys.path.append(_bl_os.path.join(_bl_os.path.dirname(_bl_os.path.realpath(__file__)), '..', '..', '..', 'hooks', 'lib'))
    from block_log import run_logged
except ImportError:  # not installed beside this hook: decide exactly as before, unlogged
    def run_logged(_hook, fn):
        return fn()


def _hook_entry() -> None:
    """Hook mode's ONE exit: 0 allows, everything else is exactly 2, whatever the streams do.

    Claude Code treats only exit 2 as a block. With stderr broken, writing the refusal message
    raised, and interpreter shutdown then failed to flush the stream and turned exit 2 into 120,
    so a refused call could proceed (review of a97c929c, P1; main 00a54fac does the same). The
    database gate already decides this way: run under a guard, write under a guard, flush under
    a guard, then os._exit, which skips the shutdown flush that changed the status."""
    code = None
    events = _block_events()
    if events is not None:
        events.guard_streams()  # no write from here on can raise, so none can change the decision
    run_before = events.events_recorded() if events is not None else 0
    try:
        code = main()
    except BaseException as exc:  # noqa: BLE001 - a hook that could not decide has refused
        code = exc.code if isinstance(exc, SystemExit) else None
        # One run, one event: only when this run recorded nothing yet.
        if code != 0 and (events is None or events.events_recorded() == run_before):
            record_block("gate-crashed")
            try:
                sys.stderr.write(f"PR release gate BLOCKED: {type(exc).__name__}: {exc}\n")
            except BaseException:  # noqa: BLE001 - a gate that cannot explain itself still blocks
                pass
    status = 0 if code == 0 else 2
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except BaseException:  # noqa: BLE001
            pass
    os._exit(status)


if __name__ == "__main__":
    if sys.argv[1:2] == ["hook"]:
        _hook_entry()
    try:
        raise SystemExit(main())
    except Exception as exc:
        sys.stderr.write(f"PR release gate BLOCKED: {exc}\n")
        raise SystemExit(2)
