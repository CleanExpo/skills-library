#!/usr/bin/env python3
"""05_claim_verifier.py — mechanically check the checkable claims in the reply.

Why this exists, and why 03 and 04 cannot do its job.

  03_quality_gate.py dispatches LLM reviewers over the reply text. They read prose
  and judge whether it SOUNDS evidenced. A reviewer cannot run a command, so the
  strongest thing it can ever say is "this lacks evidence". It can never say
  "this is false". That is a hard ceiling.

  04_evidence_gate.py blocks a completion claim only when the turn ran ZERO tools
  (`if not final_text or tool_activity > 0: return`). Every wrong claim recorded on
  2026-08-30 was made WITH tools running — the tools ran, and the reply then said
  something their output did not support. 04 passes all of those.

This gate closes that gap for the claims a machine can settle outright:

  1. commit SHAs   — a stated hash must resolve in some known repo
  2. file paths    — a stated path must exist on disk
  3. negative-existence claims — "is missing", "does not exist", "no matches" —
     must be backed by a same-turn tool result, and must NOT rest on a search this
     turn recorded as killed or timed out

(3) is the one that bit on 2026-08-30: a `find` was killed at 120 s, returned empty,
and the empty result was reported as absence. Chapters 1 and 2 were in the folder the
whole time, in a directory listing already printed earlier in the same session.

Exit contract matches its siblings: JSON {"decision":"block","reason":...} to block,
empty output to allow. Fails OPEN on its own errors, but never SILENTLY — a check
that could not run must never look like a check that passed.
"""
import json, os, re, subprocess, sys, time

try:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from hook_failure import record_failure, record_skip
except Exception:  # noqa: BLE001
    def _shim(*parts):
        try:
            sys.stderr.write(" ".join(str(p) for p in parts) + "\n")
        except Exception:  # noqa: BLE001
            pass

    def record_failure(hook, where, exc=None, note=None):
        _shim("[hook-failure:no-module]", hook, where, exc, note)

    def record_skip(hook, reason):
        _shim("[hook-skip:no-module]", hook, reason)

HOME = os.path.expanduser("~")
# Repos a stated SHA could belong to. A hash that resolves in ANY of them passes;
# the claim is "this commit exists", not "it is in this particular repo".
REPO_ROOTS = [
    os.path.join(HOME, ".claude"),
    os.path.join(HOME, "2nd Brain"),
    os.path.join(HOME, "Pi-Dev-Ops"),
    os.getcwd(),
]
# Sub-roots people name paths relative to in conversation. Second false positive,
# 2026-08-30: the gate blocked a reply citing `seo/.env`, which exists at
# ~/.claude/skills/seo/.env (439 bytes). Only the four roots above were tried, so a
# path relative to the skills tree read as missing. The wrong half of that block was
# not the check — it was the resolver's reach. Widening the reach does not weaken it:
# an invented path still fails every root.
REPO_ROOTS += [
    os.path.join(HOME, ".claude", "skills"),
    os.path.join(HOME, ".claude", "skills-library"),
    os.path.join(HOME, ".claude", "hooks"),
    os.path.join(HOME, "2nd Brain", "2nd Brain"),
]

SHA = re.compile(r"`([0-9a-f]{7,40})`")
# Only backticked paths with a separator AND an extension. A bare word in backticks
# is usually a flag or a function name, and flagging those would make the gate noise.
#
# Spaces are ALLOWED inside the backticks. The first version used [^`\s]* and so
# stopped at the first space — which made every path on this machine unmatchable,
# because the home directory is "C:\Users\Disaster Recovery 4". The gate reported a
# clean pass on a path that did not exist. Caught 2026-08-30 by its own control, not
# by review: a check written on a machine without spaces in its paths would look
# perfect and catch nothing here.
PATH = re.compile(r"`([~./A-Za-z][^`]*[/\\][^`]*\.[A-Za-z0-9]{1,6})`")
NEGATIVE = re.compile(
    r"\b(is (?:not present|missing|absent)|are (?:not present|missing|absent)|"
    r"does not exist|do not exist|no such (?:file|directory|path)|"
    r"not (?:in|on) (?:that|this) (?:folder|directory|repo|machine)|"
    r"nowhere (?:on|in)|zero matches|no matches|cannot be found|could not be found|"
    r"never (?:existed|present))\b",
    re.I,
)
# Words a killed or truncated search leaves in the transcript.
KILLED = re.compile(r"did not complete within its .* timeout|moved to the background|"
                    r"Command timed out|exit code 143|killed", re.I)
HEDGE = re.compile(r"\b(unverified|not verified|have not checked|did not check|"
                   r"I have not|cannot confirm|no evidence)\b", re.I)

# ---------------------------------------------------------------------------
# SCREENING LAYER - added 2026-08-30 after eight recorded misfire classes.
#
# Every one had the same shape: a backticked string that was never a claim about
# THIS disk was tested as if it were, and the gate reported a defect that did not
# exist. A gate whose findings are usually wrong trains the reader to skip it,
# which is strictly worse than no gate. These screens narrow WHAT is treated as a
# live claim; they do not soften the verdict on anything that survives them.
# The control suite (test_05_misfire_classes.py) holds both legs: every class
# below must stop firing, and a genuinely invented path/SHA must still block.

URL_SCHEME = re.compile(r"^[a-z][a-z0-9+.\-]*://", re.I)            # class 2
GLOB_META = re.compile(r"[*?\[\]]")                                 # class 3
PLACEHOLDER = re.compile(r"[<>{}$]|\.\.\.")                         # class 4
# class 8 - a command line, not a path. Either the first word is a known program,
# or some token is a flag. `grep -c x .claude/settings.json` hit both.
CMD_WORDS = {
    "grep", "rg", "egrep", "fgrep", "sed", "awk", "cat", "head", "tail", "ls",
    "find", "python", "python3", "node", "npm", "npx", "pnpm", "yarn", "git",
    "gh", "bash", "sh", "powershell", "pwsh", "cp", "mv", "rm", "mkdir", "touch",
    "chmod", "curl", "wget", "diff", "wc", "sort", "uniq", "tee", "xargs", "jq",
    "pytest", "ruff", "tsc", "vercel", "supabase", "docker", "make", "go", "cargo",
}
FLAG_TOKEN = re.compile(r"(?:^|\s)-{1,2}[A-Za-z]")


def looks_like_command(text):
    if not re.search(r"\s", text):
        return False
    first = text.strip().split()[0].split("/")[-1].split("\\")[-1].lower()
    return first in CMD_WORDS or bool(FLAG_TOKEN.search(text))


def foreign_os_path(text):
    """A POSIX absolute path that cannot exist on this host.

    class 5 - `/Users/phill-mac/...` quoted from a macOS ticket. On Windows the
    only POSIX-absolute form that resolves is git-bash's /c/... drive spelling,
    which path_exists already normalises. Anything else under / is a claim about
    a DIFFERENT machine, and this gate has no standing to call it missing.
    """
    if os.name != "nt":
        return False
    return text.startswith("/") and not re.match(r"^/[A-Za-z]/", text)


def path_is_checkable(text):
    """(checkable, why_not) - is this backticked string a claim about this disk?"""
    if URL_SCHEME.search(text):
        return False, "a URL, never expected on disk"
    if GLOB_META.search(text):
        return False, "a glob/ignore pattern, which is a rule and not a filename"
    if PLACEHOLDER.search(text):
        return False, "a placeholder template, which must not resolve literally"
    if looks_like_command(text):
        return False, "a shell command line, not a path"
    if foreign_os_path(text):
        return False, "an absolute path belonging to another operating system"
    return True, None


# class 6 - agent ids, run ids and other hex-looking tokens read as commit SHAs.
# `a616700b` was a subagent identifier; the sentence around it said so. A short
# hex token is only treated as a commit claim when something nearby says commit.
COMMIT_CUE = re.compile(
    r"\b(commit|sha|hash|revision|rev|HEAD|merge[ds]?|cherry[- ]pick|tag|branch|"
    r"pushe?d?|revert(?:ed)?|checkout|rebase|squash|blame|bisect|git)\b", re.I)

# class 7 - a PROVEN NEGATIVE reported as a failed claim. The gate had no polarity
# check: it could not tell "X is absent" from "X is present" and treated every
# mention as an assertion of presence. When the sentence already says the thing does
# not exist, a non-resolving token AGREES with the reply. Blocking there asks the
# author to fix a sentence that was already correct.
NEGATED = re.compile(
    r"\b(does not exist|doesn't exist|do not exist|don't exist|does not resolve|"
    r"did not resolve|no longer|never existed|nonexistent|non-existent|is absent|"
    r"are absent|is missing|was deleted|were deleted|was removed|were removed|"
    r"is gone|not found|no such|cannot be found|could not be found|fabricated|"
    r"invented|made[- ]up|negative control|deliberately (?:wrong|invalid|fake))\b",
    re.I)


def clause_around(text, token):
    """The sentence-ish span the token sits in, for cue and polarity tests."""
    i = text.find("`" + token + "`")
    if i < 0:
        i = text.find(token)
    if i < 0:
        return text
    start = max((text.rfind(c, 0, i) for c in ".\n!?;"), default=-1) + 1
    ends = [e for e in (text.find(c, i) for c in ".\n!?;") if e != -1]
    return text[start:min(ends) if ends else len(text)]


def is_repo(root):
    """True for a repo OR a linked worktree.

    class 1, mechanism found 2026-08-30. Every caller tested
    `os.path.isdir(root + '/.git')`, but a linked worktree stores a `.git` FILE
    pointing at the parent's object store. The D:/pi-wt-* and D:/ato-wt-* trees are
    all worktrees, so the resolver skipped every one of them and reported real
    commits made there as resolving nowhere. Verified on this host: pi-wt-ra7317's
    .git is a file, Pi-Dev-Ops's .git is a directory.
    """
    try:
        return os.path.exists(os.path.join(root, ".git"))
    except Exception:  # noqa: BLE001
        return False


# Deliberately OUTSIDE the repo. ~/.claude/.gitignore line 60 is `!hooks/**`, which
# re-includes everything under hooks/, so an index written beside this file would be
# committed and auto-pushed on the 15-minute timer - a churning cache in a tracked
# tree, and the untracked-file class the harness is known to delete.
import tempfile
_INDEX = os.path.join(tempfile.gettempdir(), "claude_05_repo_index.json")
_INDEX_TTL = 6 * 3600


# Directories that are never a project checkout and are expensive or noisy to walk.
# Hidden holders that DO contain checkouts. Claude Code parks worktrees in
# ~/.claude-worktrees/<name>; skipping every dot-dir hid them all, so commits made
# there were reported as missing (01/11/2026). Descent is allowed for these only.
_SCAN_DOT_ALLOW = {".claude-worktrees"}

_SCAN_SKIP = {
    "Library", "Applications", "Movies", "Music", "Pictures", "Public",
    "node_modules", ".Trash", ".npm", ".cache", ".cargo", ".rustup", ".nvm",
    ".vscode", ".docker", ".ollama", ".local", "Photos Library.photoslibrary",
    "site-packages", "venv", ".venv", "__pycache__", "dist", "build",
}
# Cheap insurance against a pathological home directory. A scan that walks
# 20,000 entries is a Stop hook that times out, which fails OPEN and is worse
# than a narrow scan that is honest about its scope.
#
# The budget counts EVERY directory entry the scan looks at, decremented before
# any per-entry work and shared across all parents. An earlier version counted
# only entries that had already survived an isdir() filter and reset the count
# per parent, so a directory of 10,000 plain files cost 10,000 stat calls and
# consumed none of the budget. Independent review, 06/09/2026.
# 12,000 since UNI-3824 (11/12/2026): adding the Windows home folder needs about 8,500
# entries on the PC (drives 5,509, home 2,972), and the scan is cached for six hours.
_SCAN_BUDGET = 12000


def _scan_parents():
    """Directories whose children are plausibly repo checkouts.

    On Windows repos sit directly under a drive root, so the drive roots are
    the parents. On POSIX they do NOT sit under `/` -- they sit under $HOME and
    under mounted volumes. The original code used `["/"]` on POSIX and listed
    only its immediate children, so `is_repo("/Users")` was the closest it ever
    got to a checkout and `discovered_roots()` returned an EMPTY LIST on every
    Mac. Measured 06/09/2026: 0 roots, which is why a real pushed commit in
    ~/ra-worktrees/hotfix-tenancy was reported as resolving nowhere.
    """
    if os.name == "nt":
        # The home folder too (UNI-3824, 10/12/2026): repos under C:\Users\<name>\ sit
        # three levels below C:\, one deeper than _repo_candidates looks, so a real commit
        # in C:\Users\Disaster Recovery 4\Pi-CEO was reported as resolving nowhere. It goes
        # LAST: the budget is shared in order, and home first spent it before D:\ and
        # dropped 39 repos there (measured 11/12/2026). Drive roots keep what they had.
        import string
        return [d + ":\\" for d in string.ascii_uppercase
                if os.path.isdir(d + ":\\")] + [os.path.expanduser("~")]
    # POSIX: $HOME only. /Volumes is DELIBERATELY not scanned.
    #
    # It was, for one commit. Review round 4 killed it on two counts and both are
    # right. A stat on an unresponsive network mount blocks with no timeout, and
    # this runs in a Stop hook -- a hang there is worse than any false positive
    # it could prevent. And skipping the boot volume by realpath is a guessing
    # game: it is "/" on this Mac but the data volume can present as
    # /System/Volumes/Data elsewhere, so the scan would walk a whole volume root
    # again -- the exact traversal this function exists to stop.
    #
    # HONEST COST: a checkout on an external drive is not auto-discovered. That
    # is not a regression -- this function returned NOTHING on POSIX before this
    # branch -- and such a repo still resolves through REPO_ROOTS or by being
    # named in the message, which is how repos_named_in() already works.
    return [os.path.expanduser("~")]


def _repo_candidates(parent, budget):
    """Checkouts under `parent`, looking at depth 1 and depth 2.

    Depth 2 is not optional. A repo is routinely parked one level down -- a
    worktree holder (`~/ra-worktrees/<branch>`), or simply `~/code/<project>`.
    A depth-1 scan sees the holder, which is not a repo, and stops one level
    above every checkout inside it.

    TWO RULES, BOTH FROM THE 06/09/2026 REVIEW:

    * `is_repo()` is tested BEFORE the denylist. The denylist gates DESCENT, it
      never gates DETECTION. Applying it first meant a genuine checkout that
      happened to be called `Library` or `build` vanished from the scan -- and on
      Windows, where repos sit directly at a drive root, `D:\\Library` was a real
      root under the old code and disappeared under the new one.
    * `budget` is a one-element list, decremented for EVERY entry seen and
      shared across parents, so it bounds real filesystem work rather than
      entries that already passed a filter.

    `os.scandir` is used over `listdir` + `isdir` because its dirent carries the
    type, so the common case costs no extra stat call.
    """
    try:
        top = os.scandir(parent)
    except Exception:  # noqa: BLE001
        return
    with top:
        for entry in top:
            budget[0] -= 1
            if budget[0] <= 0:
                return
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            p = entry.path
            if is_repo(p):
                yield p
                continue          # a checkout's children are its contents
            if entry.name in _SCAN_SKIP or (entry.name.startswith(".")
                                            and entry.name not in _SCAN_DOT_ALLOW):
                continue          # descent only: detection already happened
            try:
                inner = os.scandir(p)
            except Exception:  # noqa: BLE001
                continue
            with inner:
                for e2 in inner:
                    budget[0] -= 1
                    if budget[0] <= 0:
                        return
                    try:
                        if not e2.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    if is_repo(e2.path):
                        yield e2.path


def discovered_roots():
    """Every repo and worktree on the local drives, cached.

    class 1, second half. REPO_ROOTS was four fixed paths, so a commit in any of
    the ~58 repos on D: read as resolving nowhere. A full scan costs about ten
    seconds, which is far too slow for a Stop hook to pay every turn - so it is
    cached for six hours AND only consulted after a SHA has already failed the
    fast path. A passing claim never pays for it.
    """
    import time
    try:
        if os.path.exists(_INDEX) and time.time() - os.path.getmtime(_INDEX) < _INDEX_TTL:
            return json.load(open(_INDEX, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    found = []
    try:
        budget = [_SCAN_BUDGET]        # shared across parents, not per parent
        for dr in _scan_parents():
            for p in _repo_candidates(dr, budget):
                if p not in found:
                    found.append(p)
        for r in list(found):
            try:
                out = subprocess.run(["git", "-C", r, "worktree", "list", "--porcelain"],
                                     capture_output=True, text=True, timeout=20)
                for line in out.stdout.splitlines():
                    if line.startswith("worktree "):
                        w = line[9:].strip()
                        if w and w not in found and os.path.isdir(w):
                            found.append(w)
            except Exception:  # noqa: BLE001
                continue
        json.dump(found, open(_INDEX, "w", encoding="utf-8"))
    except Exception:  # noqa: BLE001
        record_failure("05_claim_verifier", "discover-roots")
    return found


def repos_named_in(text):
    """Git repos whose path the message itself mentions.

    Third false positive, 2026-08-30: a real commit in
    D:\\_archive\\2026-08-09\\D__Unite-Hub was reported unresolvable because the archive
    is not a standing root. Widening REPO_ROOTS a third time treats the symptom; the
    principle is that a claim carries its own context — if a message cites a repo path
    beside a SHA, that repo is where the SHA should be checked. Fixed roots stay as the
    default for bare claims.
    """
    # Backtick-delimited first, so SPACES survive. The first version used
    # [^\s`"',;]+ and therefore found nothing on this machine, where home is
    # "C:\Users\Disaster Recovery 4" — the identical whitespace defect the PATH
    # regex had, repeated fifteen lines below its own fix comment. Only D: paths
    # resolved, which made the happy-path test pass and hid it. Caught by an
    # edge-case control, not by review.
    cands = re.findall(r'`([^`]+)`', text)
    cands += re.findall(r'(?<![`\w])([A-Za-z]:[\\/][^\s`"\',;]+|~/[^\s`"\',;]+)', text)
    out = []
    for raw in cands:
        raw = raw.strip().rstrip('.,;:')
        # Git Bash form /c/Users/... -> C:/Users/...
        m = re.match(r'^/([A-Za-z])/(.*)$', raw)
        if m:
            raw = m.group(1).upper() + ':/' + m.group(2)
        if not re.match(r'^([A-Za-z]:[\\/]|~[\\/]|[\\/])', raw):
            continue                      # not a path; skip flags, names, prose
        p = os.path.expanduser(raw)
        for _ in range(6):                       # walk up to a repo root
            if is_repo(p):
                if p not in out:
                    out.append(p)
                break
            nxt = os.path.dirname(p)
            if nxt == p:
                break
            p = nxt
    return out


def sha_resolves(sha, extra_roots=(), _widen=True):
    for root in list(REPO_ROOTS) + list(extra_roots):
        if not is_repo(root):
            continue
        try:
            r = subprocess.run(["git", "-C", root, "cat-file", "-e", sha + "^{commit}"],
                               capture_output=True, timeout=15)
            if r.returncode == 0:
                return True
        except Exception:  # noqa: BLE001
            continue
    if _widen:
        # Only now pay for the full index: the fast roots said no, and calling a
        # real commit missing is the expensive mistake this gate keeps making.
        return sha_resolves(sha, discovered_roots(), _widen=False)
    return False


def path_exists(p):
    """Resolve against cwd AND the estate roots before calling a path missing.

    First live firing, 2026-08-30, was a false positive on `hooks/Stop/05_claim_verifier.py`
    — a legitimate shorthand for a file that exists at `~/.claude/hooks/Stop/...`. Checking
    only cwd punishes ordinary repo-relative shorthand and trains the reader to ignore the
    gate, which is worse than not having it. An invented path still fails every root, so
    this widens resolution without weakening the check.
    """
    q = os.path.expanduser(p)
    # Git Bash writes /c/Users/... for C:\Users\... . repos_named_in normalised this and
    # path_exists did not, so an absolute path in the shell's own idiom read as missing.
    # Found 2026-08-30 by a depth-and-symlink sweep, not by review — the happy-path cases
    # all used Windows-form absolutes.
    gb = re.match(r'^/([A-Za-z])/(.*)$', q)
    if gb:
        q = gb.group(1).upper() + ':/' + gb.group(2)
    if os.path.isabs(q) or q.startswith("~"):
        return os.path.exists(q)
    for root in [os.getcwd()] + REPO_ROOTS:
        if os.path.exists(os.path.join(root, q)):
            return True
    return os.path.exists(q)


# "macmini" was never an ssh alias on the MacBook, so every remote check failed closed
# (24/10/2026: real Mini commits reported as resolving nowhere). Use the configured aliases.
FLEET_NODES = ("unite-mac-mini", "mini", "macmini", "macbook")

# Read-only fleet probe: does any main clone on the node hold this commit? Linked worktrees
# share their main clone's object store, so checking main clones covers them.
# ~/.claude (the skills-library clone every agent works in) is asked first, by name, so
# the commonest answer never waits behind a walk of both external drives. The walk's
# pipeline is the script's last command, so its exit is the answer in any POSIX shell:
# before UNI-3824 a trailing `exit 1` overrode a find in sh and bash, and only zsh, which
# runs the last pipeline stage in the main shell, ever reported one.
FLEET_SHA_PROBE = """sha="$1"
for d in "$HOME/.claude"; do
  git -C "$d" cat-file -e "$sha^{commit}" 2>/dev/null && { echo "FOUND $d"; exit 0; }
done
find "/Volumes/Mini Mini 2T Storage/code" "/Volumes/Mini Mini 2T Storage/worktrees" \\
     "/Volumes/Storage Unit" "$HOME" -maxdepth 3 -type d -name .git -prune 2>/dev/null |
{
  while IFS= read -r g; do
    d="${g%/.git}"
    git -C "$d" cat-file -e "$sha^{commit}" 2>/dev/null && { echo "FOUND $d"; exit 0; }
  done
  exit 1
}
"""


# Nodes that refused or timed out in THIS process. 28/11/2026, Mini offline for two days:
# one unresolved commit cost the Stop hook a connect timeout per alias (two aliases name the
# same host) per probe, so a single reply stalled for minutes. A dead node is asked once.
_fleet_dead = set()


def reset_fleet_reachability():
    """Forget which nodes were unreachable (tests; a long-lived process)."""
    _fleet_dead.clear()


def fleet_ssh(node, args, **kw):
    """One BatchMode ssh to `node`, or None when it is (now known to be) unreachable.

    Exit 255 is ssh's own "could not connect"; the probe scripts exit 0 or 1.

    A probe script goes to ssh as UTF-8 bytes, never through text mode (UNI-3824,
    11/12/2026). On Windows text mode turns every "\\n" into "\\r\\n" on the way in, so the
    node's shell read `sha="$1"\\r` and a broken line continuation, and every commit that
    lived only on the Mini was reported as resolving nowhere. Output is still decoded for
    callers that ask for text.
    """
    if node in _fleet_dead:
        return None
    text = kw.pop("text", False)
    if isinstance(kw.get("input"), str):
        kw["input"] = kw["input"].encode("utf-8")
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", node, *args],
                           capture_output=True, **kw)
        if text:
            r.stdout, r.stderr = (s.decode("utf-8", "replace") if isinstance(s, bytes) else s or ""
                                  for s in (r.stdout, r.stderr))
    except (OSError, subprocess.TimeoutExpired):
        _fleet_dead.add(node)
        return None
    if r.returncode == 255:
        _fleet_dead.add(node)
        return None
    return r


def fleet_sha_resolves(sha):
    """True only when a fleet node's own git answers for this commit NOW, in any main clone.

    Asked fresh over ssh (BatchMode, short timeout), never inferred from transcript text,
    so an echoed hash cannot pass. Covers short hashes and paths with spaces, which the
    command-scoped remote_sha_resolves() cannot see. An unreachable node fails closed.
    """
    if not re.fullmatch(r"[0-9a-f]{7,40}", sha):
        return False
    for node in FLEET_NODES:
        r = fleet_ssh(node, ["zsh", "-s", "--", sha], input=FLEET_SHA_PROBE, text=True, timeout=25)
        if r is not None and r.returncode == 0 and r.stdout.startswith("FOUND "):
            return True
    return False


def remote_path_exists(p):
    """True only when a fleet node answers `test -e <p>` with exit 0.

    Only POSIX home or volume paths are asked about, so a Windows path is never sent.
    BatchMode and a short timeout keep a down node from stalling the Stop hook; an
    unreachable node is "not found", so the claim still fails closed.
    """
    if not re.match(r"^(~/|/Users/|/Volumes/)", p) or "'" in p:
        return False
    quoted = p[:2] + chr(39) + p[2:] + chr(39) if p.startswith("~/") else chr(39) + p + chr(39)
    for node in FLEET_NODES:
        r = fleet_ssh(node, [f"test -e {quoted}"], timeout=12)
        if r is not None and r.returncode == 0:
            return True
    return False


# Read-only fleet probe for a RELATIVE path: is it under any repo, worktree or the SSD root
# on the node? Sent over stdin so paths with spaces need no quoting. (24/10/2026: real Mini
# files cited relative to their worktree were reported missing.)
FLEET_REL_PROBE = """setopt null_glob
rel="$1"; S="/Volumes/Mini Mini 2T Storage"
for r in "$S" "$S"/code/* "$S"/worktrees/*/* "$S"/worktrees/*/*/* "$S"/session-handoffs "$HOME" "$HOME"/code/*; do
  [ -e "$r/$rel" ] && { echo "FOUND $r/$rel"; exit 0; }
done
exit 1
"""


def fleet_rel_path_exists(p):
    """True only when a fleet node finds <root>/<p> NOW for one of its standing roots."""
    rel = p.replace("\\", "/").lstrip("./")
    if not rel or rel.startswith(("/", "~")) or ".." in rel.split("/") or len(rel) > 300:
        return False
    for node in FLEET_NODES:
        r = fleet_ssh(node, ["zsh", "-s", "--", rel], input=FLEET_REL_PROBE, text=True, timeout=20)
        if r is not None and r.returncode == 0 and r.stdout.startswith("FOUND "):
            return True
    return False


GH_REPO = re.compile(r"(?:\brepos/|(?:^|\s)-R\s+|--repo[ =])([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
SSH_GIT_DIR = re.compile(r"\bssh\b[^\n]*?\b(" + "|".join(FLEET_NODES) + r")\b[^\n]*?\bgit\s+-C\s+['\"]?([~/][A-Za-z0-9_./-]*)")


def remote_sha_resolves(sha, cmds):
    """True only when GitHub or a fleet node's git answers for this exact commit NOW.

    A commit that lives only on GitHub or a fleet node is settled by asking again, not by
    reading the transcript: review P1-REMOTE-SHA-ECHO-BYPASS (16/10/2026) showed that
    `ssh macmini echo <sha>` passed the old "any ssh output containing the sha" rule.
    Only repos and git dirs that this turn's own commands named are asked.
    """
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return False
    blob = "\n".join(cmds)
    for repo in sorted(set(GH_REPO.findall(blob))):
        try:
            r = subprocess.run(["gh", "api", f"repos/{repo}/commits/{sha}", "--jq", ".sha"],
                               capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode == 0 and r.stdout.strip() == sha:
            return True
    for node, gdir in sorted(set(SSH_GIT_DIR.findall(blob))):
        try:
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", node,
                                "git", "-C", gdir, "cat-file", "-e", sha + "^{commit}"],
                               capture_output=True, timeout=12)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode == 0:
            return True
    return False


# Grill 17 Q4 (Phill, 07/11/2026): four false alarms in one day were real commits and files
# inside WSL (Linux on a Windows PC). Windows git cannot see the WSL disk, so WSL is asked, by
# the rule this hook already uses for this disk: a commit counts when a repository on it holds
# the commit. Git's answer, now, is the only evidence. Every ~/ or /home/ path this turn wrote
# or read is only a place to look, because one PC's WSL had 317 object stores and asking all of
# them took 20 seconds. So a wrong path costs a look and can never make a false commit pass;
# what a command meant by a path, or whether it ran, is not worked out and does not matter.
WSL_PLACE = re.compile(r"(?:~|/home)/[A-Za-z0-9_./+@-]+")
WSL_PLACES = 40
# One line: a line break in an argument does not survive wsl.exe or Git for Windows' bash.exe.
_WSL_SHA = ('export GIT_NO_LAZY_FETCH=1; s="$1"; shift; for d; do '
            'case "$d" in "~/"*) d="$HOME/${d#\\~/}";; esac; [ -d "$d" ] || d="${d%/*}"; '
            'git -C "$d" cat-file -e "$s^{commit}" 2>/dev/null && exit 0; done; exit 1')
_WSL_EXISTS = 'p="$1"; case "$p" in "~/"*) p="$HOME/${p#\\~/}";; esac; test -e "$p"'
WSL_SECONDS = 20.0             # for the whole run, however many commits and paths are asked
_wsl_left = WSL_SECONDS


def _wsl_ok(script, *args):
    """The one place WSL is started. True only when the script exits 0 there.

    A WSL that is absent, slow or hung is "not found", so the claim still fails closed. All the
    questions of one run share WSL_SECONDS, so a reply with many of them cannot hold the Stop
    hook for minutes.
    """
    global _wsl_left
    if _wsl_left <= 0:
        return False
    started = time.monotonic()
    try:
        r = subprocess.run(["wsl.exe", "-e", "bash", "-c", script, "_", *args],
                           capture_output=True, timeout=_wsl_left)
    except (OSError, subprocess.TimeoutExpired):
        _wsl_left = 0
        return False
    _wsl_left -= time.monotonic() - started
    return r.returncode == 0


def wsl_places(*texts):
    """The ~/ and /home/ paths in these texts, the last named first."""
    found = [m.rstrip("/.") for text in texts for m in WSL_PLACE.findall(text)]
    return list(dict.fromkeys(reversed(found)))[:WSL_PLACES]


def wsl_sha_resolves(sha, places):
    """True only when git in a WSL repository at one of these places has this commit."""
    return bool(places and re.fullmatch(r"[0-9a-f]{7,40}", sha)) and _wsl_ok(_WSL_SHA, sha, *places)


def wsl_path_exists(p):
    """True only when WSL's `test -e` exits 0 for a ~/ or /home/ path."""
    if not re.match(r"^(~/|/home/)", p) or "'" in p or '"' in p:
        return False
    return _wsl_ok(_WSL_EXISTS, p)


# Grill 17 Q4: `242c452440a36ca7` was the sha256 of a file, read as a commit because the
# sentence said "hash". A hex token whose clause labels it a file digest is not a commit
# claim. Any other commit word in the clause (commit, sha, HEAD, pushed, ...) keeps the
# check: "HEAD `<sha>` pushed, sha256 verified" is still a claim about a commit.
FILE_HASH = re.compile(r"\b(sha-?256|sha-?512|sha-?1sum|sha256sum|shasum|checksum|md5|file hash)\b",
                       re.I)


def is_file_hash_clause(clause):
    rest, labels = FILE_HASH.subn(" ", clause)
    if not labels:
        return False
    rest = re.sub(r"\bhash\b", " ", rest, flags=re.I)
    return not (COMMIT_CUE.search(rest) or re.search(r"\bcommit", rest, re.I))


def read_turn(path):
    """Entries after the last real user message. Mirrors 04's parser deliberately."""
    turn = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if e.get("type") == "user" and not e.get("isMeta"):
                content = e.get("message", {}).get("content")
                is_tool_result = isinstance(content, list) and any(
                    isinstance(c, dict) and c.get("type") == "tool_result" for c in content
                )
                if not is_tool_result:
                    turn = []
                    continue
            turn.append(e)
    return turn


def main():
    try:
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        payload = json.load(sys.stdin)
    except Exception as e:  # noqa: BLE001
        record_failure("05_claim_verifier", "read-stdin", e)
        print(json.dumps({"systemMessage": (
            "Claim verifier (05) DID NOT RUN: payload unreadable "
            f"({type(e).__name__}). Paths, hashes and absence claims are UNCHECKED.")}))
        return
    if payload.get("stop_hook_active"):
        return
    # Stop supplies the current reply before it is guaranteed to reach the transcript.
    # A transcript tail can be an older reply or intermediate commentary.
    final_text = payload.get("last_assistant_message")
    if not isinstance(final_text, str):
        record_skip("05_claim_verifier", "last_assistant_message absent or not a string")
        print(json.dumps({"systemMessage": "Claim verifier (05) DID NOT RUN: current Stop reply absent or not a string. Paths, hashes and absence claims are UNCHECKED."}))
        return
    tpath = payload.get("transcript_path")
    if not tpath or not os.path.exists(tpath):
        reason = "transcript_path absent" if not tpath else "transcript file does not exist"
        record_skip("05_claim_verifier", reason)
        print(json.dumps({"systemMessage": (
            f"Claim verifier (05) DID NOT RUN: {reason}. Paths, hashes and absence "
            "claims are UNCHECKED.")}))
        return

    try:
        turn = read_turn(tpath)
        tool_results, tool_uses = [], 0
        turn_text = []
        remote_cmds = []
        for e in turn:
            if e.get("type") == "assistant":
                for c in e.get("message", {}).get("content", []) or []:
                    if isinstance(c, dict) and c.get("type") == "tool_use":
                        tool_uses += 1
                        turn_text.append(json.dumps(c.get("input") or {})[:20000])
                        cmd = str((c.get("input") or {}).get("command", ""))
                        if re.search(r"\bgh\b|\bssh\b", cmd):
                            remote_cmds.append(cmd)
            elif e.get("type") == "user":
                for c in e.get("message", {}).get("content", []) or []:
                    if isinstance(c, dict) and c.get("type") == "tool_result":
                        tool_results.append(json.dumps(c.get("content", ""))[:20000])
        if not final_text:
            return

        failures = []

        named_repos = repos_named_in(final_text)
        places = wsl_places(*tool_results, *turn_text, final_text)
        for sha in set(SHA.findall(final_text)):
            clause = clause_around(final_text, sha)
            if not COMMIT_CUE.search(clause):
                continue          # class 6 - hex token with nothing calling it a commit
            if NEGATED.search(clause):
                continue          # class 7 - the reply already says it does not exist
            if is_file_hash_clause(clause):
                continue          # grill 17 Q4 - a labelled file digest, not a commit
            if sha_resolves(sha, named_repos):
                continue
            if wsl_sha_resolves(sha, places):
                continue          # grill 17 Q4 - git inside WSL answered for it
            if not remote_sha_resolves(sha, remote_cmds) and not fleet_sha_resolves(sha):
                failures.append(
                    f"commit `{sha}` does not resolve in any repo on this machine or the Mini "
                    f"({len(set(REPO_ROOTS) | set(named_repos) | set(discovered_roots()))} "
                    "searched, including linked worktrees)")

        # Paths are also resolvable against what THIS TURN's tools actually touched.
        # Fourth false positive, 2026-08-30: a real file was reported missing because
        # the reply cited it relative to D:\Unite-Group\Unite-Group, a repo that is not
        # a standing root and that the prose never named in full — while the same turn's
        # tool output contained its absolute path. The gate was reading the claim and
        # ignoring the evidence sitting beside it.
        tool_blob = "\n".join(tool_results)
        for p in set(PATH.findall(final_text)):
            checkable, _why = path_is_checkable(p)
            if not checkable:
                continue          # classes 2, 3, 4, 5, 8 - never a claim about this disk
            if NEGATED.search(clause_around(final_text, p)):
                continue          # class 7 - the reply already says it is not there
            if path_exists(p):
                continue
            norm = p.replace("\\", "/").lstrip("./")
            # 2026-10-15: a path the reply places on the Mac Mini or MacBook was reported
            # "does not exist on disk" because only THIS disk was searched. Ask the fleet
            # node directly; only a zero exit from `test -e` there counts as evidence.
            if remote_path_exists(p) or fleet_rel_path_exists(p):
                continue
            if wsl_path_exists(p):
                continue          # grill 17 Q4 - the file is on this PC's WSL disk
            # An absolute path in the tool output ending with the cited relative path
            # is the same file. Confirm on disk; never trust the transcript alone.
            seen = False
            for m in re.finditer(r'([A-Za-z]:[\\/][^\s"\'`,;)]+|/[a-z]/[^\s"\'`,;)]+)',
                                 tool_blob):
                cand = m.group(1).replace("\\", "/")
                cm = re.match(r'^/([a-z])/(.*)$', cand)      # git-bash /d/... form
                if cm:
                    cand = cm.group(1).upper() + ":/" + cm.group(2)
                if cand.lower().endswith(norm.lower()) and os.path.exists(cand):
                    seen = True
                    break
            if not seen:
                failures.append(f"path `{p}` does not exist on disk here or on the Mini")

        # An absence claim is only as good as the search behind it. If this turn's
        # tool output shows a killed or timed-out command, an empty result proves
        # nothing -- that is exactly the 2026-08-30 chapters-1-and-2 failure.
        if NEGATIVE.search(final_text) and not HEDGE.search(final_text):
            blob = "\n".join(tool_results)
            if tool_uses == 0:
                failures.append("the reply asserts something is missing/absent, but this "
                                "turn ran no tool that could establish absence")
            elif KILLED.search(blob):
                failures.append("the reply asserts absence while this turn's tool output "
                                "shows a killed or timed-out command; an empty result from "
                                "a dead search is not evidence of absence")

        if failures:
            print(json.dumps({"decision": "block", "reason": (
                "Claim verifier (05) — these statements are checkable and did not check out:\n  - "
                + "\n  - ".join(failures)
                + "\n\nFix the statement, or run the command that settles it and show the output. "
                  "For an absence claim, run a positive control first: prove the search can "
                  "return a hit before reporting that it returned none.")}))
    except Exception as e:  # noqa: BLE001
        record_failure("05_claim_verifier", "scan-transcript", e)
        print(json.dumps({"systemMessage": (
            "Claim verifier (05) DID NOT RUN: transcript could not be scanned "
            f"({type(e).__name__}). Paths, hashes and absence claims are UNCHECKED.")}))
        return


if __name__ == "__main__":
    main()
