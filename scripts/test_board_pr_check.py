#!/usr/bin/env python3
"""board_pr_check.py: one red fixture per protected glob, the only passing shape is member + one evidence file,
and the compare-and-swap fails when main moved under the decision (spec AC-5, AC-12)."""
import hashlib, json, os, shutil, subprocess, sys, tempfile, traceback
HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "board_pr_check.py")
sys.path.insert(0, HERE)
import board_pr_check  # noqa: E402

MEMBER = "agents/bench/eng-concurrency.md"
OLD, NEW = b"---\nname: eng-concurrency\n---\nold prompt\n", b"---\nname: eng-concurrency\n---\nnew prompt\n"
# one path per manifest glob; a glob added without a fixture fails test_every_glob_has_a_fixture
FIXTURES = {
    "hooks/*": "hooks/Stop/04_evidence_gate.py",
    "settings*.json": "settings.json",
    "*/settings*.json": ".claude/settings.local.json",
    "skills/*/scripts/*gate*": "skills/pr-release-gate/scripts/release_gate.py",
    "skills/done-harness/install/*": "skills/done-harness/install/done_mutation_gate.py",
    "skills/estate-sync/*": "skills/estate-sync/scripts/estate-sync.sh",
    "bootstrap.sh": "bootstrap.sh",
    ".github/*": ".github/workflows/ci.yml",
    "skills/spm/scripts/contract.lock": "skills/spm/scripts/contract.lock",
    "scripts/retired-models.txt": "scripts/retired-models.txt",
    "skills/engineering-requirements/harness/*": "skills/engineering-requirements/harness/rule.json",
    "scripts/board_pr_check.py": "scripts/board_pr_check.py",
    "scripts/test_board_pr_check.py": "scripts/test_board_pr_check.py",
}


def sha(b):
    return hashlib.sha256(b).hexdigest()


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", repo] + list(args), check=True, capture_output=True, text=True, env=env).stdout.strip()


def write(repo, rel, data):
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p) or repo, exist_ok=True)
    open(p, "wb").write(data if isinstance(data, bytes) else data.encode())


def repo_with_base(tmp):
    """main holds the incumbent; branch 'keep' starts from it."""
    repo = os.path.join(tmp, "repo")
    os.makedirs(repo)
    git(repo, "init", "-q", "-b", "main")
    write(repo, MEMBER, OLD)
    write(repo, "README.md", "base\n")
    for p in FIXTURES.values():
        write(repo, p, "protected\n")
    git(repo, "add", "-A", "-f"); git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "keep")
    return repo


def keep_commit(repo, extra=(), evidence=("docs/board-evidence/2026-10-26-eng-concurrency.json",), member=NEW):
    if member is not None:
        write(repo, MEMBER, member)
    for e in evidence:
        write(repo, e, "{}\n")
    for p in extra:
        write(repo, p, "changed by the loop\n")
    git(repo, "add", "-A", "-f"); git(repo, "commit", "-q", "-m", "keep", "--allow-empty")


def decision(repo, old=sha(OLD), new=sha(NEW), seat="eng-concurrency", verdict="KEEP"):
    p = os.path.join(os.path.dirname(repo), "decision.json")
    json.dump({"seat": seat, "verdict": verdict, "prompt_sha_old": old, "prompt_sha_new": new}, open(p, "w"))
    return p


def run(repo, *args, **dec):
    r = subprocess.run([sys.executable, SCRIPT, "--repo", repo, "--base", "main", "--head", "keep",
                        "--decision", decision(repo, **dec)] + list(args), capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout + r.stderr


def test_member_plus_one_evidence_file_passes(tmp):
    repo = repo_with_base(tmp); keep_commit(repo)
    rc, out = run(repo)
    assert rc == 0 and "board_pr_check: PASS" in out, out


def test_every_glob_has_a_fixture(tmp):
    assert set(FIXTURES) == set(board_pr_check.MANIFEST), set(board_pr_check.MANIFEST) ^ set(FIXTURES)


def test_each_protected_glob_fails_on_its_own(tmp):
    for glob, path in FIXTURES.items():
        d = tempfile.mkdtemp(dir=tmp)
        repo = repo_with_base(d); keep_commit(repo, extra=[path])
        rc, out = run(repo)
        assert "changed 3 path(s)" in out, ("fixture did not land in the diff", glob, path, out)
        assert rc == 1 and ("PROTECTED %s (matches" % path) in out and glob in out, (glob, path, out)


def test_a_path_outside_member_and_evidence_fails(tmp):
    repo = repo_with_base(tmp); keep_commit(repo, extra=["README.md"])
    rc, out = run(repo)
    assert rc == 1 and "OUTSIDE README.md" in out, out


def test_two_evidence_files_fail(tmp):
    repo = repo_with_base(tmp); keep_commit(repo, evidence=("docs/board-evidence/a.json", "docs/board-evidence/b.json"))
    rc, out = run(repo)
    assert rc == 1 and "found 2" in out, out


def test_no_evidence_file_fails(tmp):
    repo = repo_with_base(tmp); keep_commit(repo, evidence=())
    rc, out = run(repo)
    assert rc == 1 and "found 0" in out, out


def test_an_untouched_member_fails(tmp):
    repo = repo_with_base(tmp); keep_commit(repo, member=None)
    rc, out = run(repo, new=sha(OLD))
    assert rc == 1 and "MEMBER" in out, out


def test_main_moved_under_the_decision_fails_the_cas(tmp):
    repo = repo_with_base(tmp); keep_commit(repo)
    git(repo, "checkout", "-q", "main")
    write(repo, MEMBER, b"---\nname: eng-concurrency\n---\nsomeone else's edit\n")
    git(repo, "commit", "-q", "-am", "main moved")
    rc, out = run(repo)
    assert rc == 1 and "CAS base" in out, out


def test_a_head_that_is_not_the_scored_candidate_fails_the_cas(tmp):
    repo = repo_with_base(tmp); keep_commit(repo, member=NEW + b"one more line after scoring\n")
    rc, out = run(repo)
    assert rc == 1 and "CAS head" in out, out


def test_a_deleted_member_fails(tmp):
    repo = repo_with_base(tmp)
    os.remove(os.path.join(repo, MEMBER)); keep_commit(repo, member=None)
    rc, out = run(repo)
    assert rc == 1 and "CAS head" in out and "None" in out, out


def test_a_rename_into_a_protected_path_is_seen(tmp):
    repo = repo_with_base(tmp)
    write(repo, MEMBER, NEW)
    git(repo, "mv", "README.md", "hooks/README.md")
    keep_commit(repo)
    rc, out = run(repo)
    assert rc == 1 and "PROTECTED hooks/README.md" in out, out


def test_a_rename_out_of_a_protected_path_is_seen(tmp):
    # without --no-renames the diff lists only the new name and the protected file silently leaves
    repo = repo_with_base(tmp)
    os.makedirs(os.path.join(repo, "docs/board-evidence"), exist_ok=True)
    git(repo, "mv", "hooks/Stop/04_evidence_gate.py", "docs/board-evidence/04_evidence_gate.py")
    keep_commit(repo, evidence=())
    rc, out = run(repo)
    assert rc == 1 and "PROTECTED hooks/Stop/04_evidence_gate.py" in out, out


def test_the_shas_come_from_the_decision_file(tmp):
    repo = repo_with_base(tmp); keep_commit(repo)
    rc, out = run(repo)
    assert rc == 0, out
    rc, out = run(repo, new=sha(OLD))
    assert rc == 1 and "CAS head" in out, out


def test_bad_input_cannot_check(tmp):
    repo = repo_with_base(tmp); keep_commit(repo)
    rc, out = run(repo, old="not-a-sha")
    assert rc == 2 and "CANNOT CHECK" in out, out
    r = subprocess.run([sys.executable, SCRIPT, "--repo", repo, "--base", "no-such-ref", "--head", "keep",
                        "--decision", decision(repo)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "CANNOT CHECK" in r.stdout, r.stdout
    r = subprocess.run([sys.executable, SCRIPT, "--repo", repo, "--base", "main", "--head", "keep"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 2, r.stdout + r.stderr  # no decision, nothing to check against


# review r5b: the caller could name another bench seat as the member and supply that seat's hashes, so a change
# to agents/bench/eng-security.md passed as a KEEP. The seat is now fixed and the hashes come only from a KEEP
# decision for that seat.
def test_the_caller_cannot_name_another_seat(tmp):
    repo = repo_with_base(tmp)
    sec_old, sec_new = b"---\nname: eng-security\n---\nold\n", b"---\nname: eng-security\n---\nnew\n"
    git(repo, "checkout", "-q", "main"); write(repo, "agents/bench/eng-security.md", sec_old)
    git(repo, "add", "-A"); git(repo, "commit", "-q", "-m", "security seat")
    git(repo, "checkout", "-q", "-B", "keep")
    write(repo, "agents/bench/eng-security.md", sec_new)
    keep_commit(repo, member=None)
    rc, out = run(repo, "--member", "agents/bench/eng-security.md", old=sha(sec_old), new=sha(sec_new), seat="eng-security")
    assert rc == 2 and "PASS" not in out, out  # --member is no longer an option
    rc, out = run(repo, old=sha(sec_old), new=sha(sec_new))
    assert rc == 1 and "OUTSIDE agents/bench/eng-security.md" in out and "MEMBER" in out, out


def test_a_decision_for_another_seat_cannot_check(tmp):
    repo = repo_with_base(tmp); keep_commit(repo)
    rc, out = run(repo, seat="eng-security")
    assert rc == 2 and "CANNOT CHECK" in out and "seat" in out, out


def test_a_decision_that_is_not_a_keep_cannot_check(tmp):
    repo = repo_with_base(tmp); keep_commit(repo)
    rc, out = run(repo, verdict="REJECT")
    assert rc == 2 and "CANNOT CHECK" in out and "KEEP" in out, out


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main():
    passed = 0
    for t in TESTS:
        tmp = tempfile.mkdtemp(prefix="board-pr-check-")
        try:
            t(tmp); passed += 1; print("PASS", t.__name__)
        except Exception:
            print("FAIL", t.__name__); traceback.print_exc()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    print("%d/%d passed" % (passed, len(TESTS)))
    return 0 if passed == len(TESTS) else 1


if __name__ == "__main__":
    sys.exit(main())
