#!/usr/bin/env python3
"""board_pr_check.py: a Specialist Board KEEP branch may change only the member file and one evidence file.

(Specialist Board spec 2026-10-26, section 9 step 5 and section 12; AC-5, AC-12.) Run before the push and again
before the PR is opened; paste the output in the PR body. Any FAIL voids the decision.

  board_pr_check.py --decision ops/board/decisions/<key>.json [--repo DIR] [--base origin/main] [--head HEAD]

Checks, all fail-closed:
  - the decision is a KEEP for eng-concurrency, the only seat phase 1 may change (fixed, not a caller option);
  - no changed path matches the protected-path manifest (this file is on it, so the loop cannot edit its checker);
  - the diff touches the member file, exactly one file under docs/board-evidence/, and nothing else;
  - compare-and-swap: sha256(base:member) == prompt_sha_old and sha256(head:member) == prompt_sha_new.
Exit 0 = PASS, 1 = FAIL, 2 = could not check (bad input, unresolvable ref, git error).

This checks the branch against a decision; it does not prove who wrote the decision. Out of scope (founder
26/10/2026): a same-user process that hand-writes a KEEP decision file. Closing that needs a separate OS user
owning ops/board/decisions. A KEEP branch still reaches a human merge.
"""
import argparse, fnmatch, hashlib, json, re, subprocess, sys

SEAT = "eng-concurrency"  # the one seat phase 1 may change; not a caller option (review r5b)
MEMBER = "agents/bench/%s.md" % SEAT
EVIDENCE_DIR = "docs/board-evidence/"
# Spec section 12. fnmatch's * also matches "/", so "hooks/*" covers the whole tree.
MANIFEST = (
    "hooks/*",
    "settings*.json",
    "*/settings*.json",
    "skills/*/scripts/*gate*",
    "skills/done-harness/install/*",
    "skills/estate-sync/*",
    "bootstrap.sh",
    ".github/*",
    "skills/spm/scripts/contract.lock",
    "scripts/retired-models.txt",
    "skills/engineering-requirements/harness/*",
    "scripts/board_pr_check.py",
    "scripts/test_board_pr_check.py",
)
HEX64 = re.compile(r"^[0-9a-f]{64}$")


class CannotCheck(Exception):
    pass


def protected(path):
    return [g for g in MANIFEST if fnmatch.fnmatchcase(path, g)]


def git(repo, *args):
    p = subprocess.run(["git", "--no-replace-objects", "-C", repo] + list(args),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise CannotCheck("git %s failed: %s" % (" ".join(args), p.stderr.decode("utf-8", "replace").strip()))
    return p.stdout


def resolve(repo, ref):
    return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def blob_sha(repo, commit, path):
    p = subprocess.run(["git", "--no-replace-objects", "-C", repo, "cat-file", "blob", "%s:%s" % (commit, path)],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        return None
    return hashlib.sha256(p.stdout).hexdigest()


def load_shas(a):
    # review r5b: the seat and both hashes come only from a KEEP decision for the fixed seat; a caller-supplied
    # member or hash let a change to another bench seat pass as this one's KEEP
    try:
        d = json.load(open(a.decision))
    except (OSError, ValueError) as e:
        raise CannotCheck("decision file unusable (%s): %s" % (a.decision, e))
    if not isinstance(d, dict):
        raise CannotCheck("decision file is not an object: %s" % a.decision)
    if d.get("seat") != SEAT:
        raise CannotCheck("decision is for seat %r, not %s" % (d.get("seat"), SEAT))
    if d.get("verdict") != "KEEP":
        raise CannotCheck("decision verdict is %r, not KEEP" % d.get("verdict"))
    old, new = d.get("prompt_sha_old"), d.get("prompt_sha_new")
    for name, v in (("prompt_sha_old", old), ("prompt_sha_new", new)):
        if not isinstance(v, str) or not HEX64.match(v):
            raise CannotCheck("%s is not a 64-char lowercase sha256: %r" % (name, v))
    return old, new


def check(a):
    """Returns the list of FAIL lines (empty = PASS). Raises CannotCheck."""
    old, new = load_shas(a)
    base, head = resolve(a.repo, a.base), resolve(a.repo, a.head)
    raw = git(a.repo, "diff", "--name-only", "-z", "--no-renames", base, head, "--")
    changed = [p for p in raw.decode("utf-8", "surrogateescape").split("\0") if p]
    fails, evidence = [], []
    for p in changed:
        hit = protected(p)
        if hit:
            fails.append("PROTECTED %s (matches %s)" % (p, ", ".join(hit)))
        elif p == MEMBER:
            continue
        elif p.startswith(EVIDENCE_DIR):
            evidence.append(p)
        else:
            fails.append("OUTSIDE %s (only %s and one %s file may change)" % (p, MEMBER, EVIDENCE_DIR))
    if MEMBER not in changed:
        fails.append("MEMBER %s is not changed" % MEMBER)
    if len(evidence) != 1:
        fails.append("EVIDENCE expected exactly 1 file under %s, found %d" % (EVIDENCE_DIR, len(evidence)))
    got_old, got_new = blob_sha(a.repo, base, MEMBER), blob_sha(a.repo, head, MEMBER)
    if got_old != old:
        fails.append("CAS base %s:%s sha256 %s != prompt_sha_old %s" % (a.base, MEMBER, got_old, old))
    if got_new != new:
        fails.append("CAS head %s:%s sha256 %s != prompt_sha_new %s" % (a.head, MEMBER, got_new, new))
    print("base %s  head %s  changed %d path(s)" % (base, head, len(changed)))
    return fails


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--decision", required=True)
    a = ap.parse_args(argv)
    try:
        fails = check(a)
    except CannotCheck as e:
        print("CANNOT CHECK: %s" % e)
        return 2
    for f in fails:
        print("FAIL " + f)
    print("board_pr_check: %s" % ("PASS" if not fails else "FAIL (%d)" % len(fails)))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
