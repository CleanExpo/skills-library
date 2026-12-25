import json, os, sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import forge as F

E = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

@pytest.fixture
def repo(tmp_path):
    git = lambda *a, ok=(0,): F.run("git", "-C", tmp_path, *a, ok=ok, env=E)
    F.run("git", "init", "-q", "-b", "main", tmp_path)
    def commit(branch, files, start="main"):
        if branch != "main": git("checkout", "-q", "-B", branch, start)
        for n, t in files.items(): (tmp_path / n).write_text(t)
        git("add", "-A"); git("commit", "-qm", branch); sha = git("rev-parse", "HEAD").stdout.strip(); git("checkout", "-q", "main"); return sha
    body = "".join(f"line {i}\n" for i in range(30))
    commit("main", {"a.txt": body, "b.txt": body, "package-lock.json": body})
    return git, commit, body

def pr(n, head): return dict(number=n, head=head, title=str(n), draft=False)

def test_train_orders_and_names_what_blocks(repo):
    git, commit, body = repo
    one = commit("one", {"a.txt": body.replace("line 3\n", "ONE\n")})
    two = commit("two", {"a.txt": body.replace("line 3\n", "TWO\n"), "c.txt": "c"})
    three = commit("three", {"b.txt": body.replace("line 9\n", "THREE\n")})
    p = F.plan(git, git("rev-parse", "main").stdout.strip(), [pr(2, two), pr(1, one), pr(3, three)])
    assert p["train"] == [1, 3]
    late = next(r for r in p["rows"] if r["number"] == 2)
    assert late["state"] == "after others" and late["after"] == [1] and late["clash"] == ["a.txt"]

def test_real_clash_lockfile_and_finished_work_are_told_apart(repo):
    git, commit, body = repo
    clash = commit("clash", {"a.txt": body.replace("line 3\n", "X\n")})
    lock = commit("lock", {"package-lock.json": body.replace("line 3\n", "X\n")})
    old = git("rev-parse", "main").stdout.strip()
    same = commit("same", {"b.txt": body.replace("line 5\n", "SAME\n")})
    commit("main", {"a.txt": body.replace("line 3\n", "M\n"), "package-lock.json": body.replace("line 3\n", "M\n"), "b.txt": body.replace("line 5\n", "SAME\n")})
    got = {r["number"]: r["state"] for r in F.plan(git, git("rev-parse", "main").stdout.strip(), [pr(1, clash), pr(2, lock), pr(3, old), pr(4, same)])["rows"]}
    assert got == {1: "clashes with main", 2: "lockfile only", 3: "already in main", 4: "changes nothing"}

def test_the_checkout_is_never_touched(repo):
    git, commit, body = repo
    head = commit("one", {"a.txt": "new\n"}); before = git("status", "--porcelain=v1", "--branch").stdout, git("rev-parse", "HEAD").stdout
    F.plan(git, git("rev-parse", "main").stdout.strip(), [pr(1, head)])
    assert (git("status", "--porcelain=v1", "--branch").stdout, git("rev-parse", "HEAD").stdout) == before

def test_work_stacked_on_another_pull_request_is_not_called_clean(repo):
    git, commit, body = repo
    one = commit("one", {"a.txt": body.replace("line 3\n", "B\n")})
    two = commit("two", {"a.txt": body.replace("line 3\n", "C\n"), "d.txt": "d"}, start="one")
    p = F.plan(git, git("rev-parse", "main").stdout.strip(), [pr(1, one), pr(2, two)])
    assert p["train"] == [1] and p["rows"][1]["state"] == "after others" and p["rows"][1]["after"] == [1]

def test_odd_file_names_survive(repo):
    git, commit, body = repo; n = "a b \u00e9.txt"; commit("main", {n: "1\n"})
    x = commit("x", {n: "2\n"}); commit("main", {n: "3\n"})
    assert F.plan(git, git("rev-parse", "main").stdout.strip(), [pr(1, x)])["rows"][0]["clash"] == [n]

def fake_github(monkeypatch, looks, planned):
    looks = iter(looks); real = F.run
    def run(*c, **k):
        if c[0] == "gh": run.now = next(looks); return type("R", (), {"stdout": json.dumps([dict(number=1, headRefOid=run.now[1], title="", isDraft=False, baseRefName="main")])})
        if c[:2] == ("git", "ls-remote"): return type("R", (), {"stdout": run.now[0] + " refs/heads/main"})
        if "fetch" in c: return None
        return real(*c, **k)
    monkeypatch.setattr(F, "run", run); monkeypatch.setattr(F, "plan", lambda git, main, prs: planned.append((main, prs[0]["head"])) or dict(train=[], rows=[], hot=[]))

def test_plan_is_redone_when_main_or_a_pull_request_moves(monkeypatch):
    done = []; fake_github(monkeypatch, [("m1", "h1"), ("m2", "h1"), ("m2", "h2"), ("m2", "h2")], done)
    assert F.train("a/b", None)["main"] == "m2" and done == [("m1", "h1"), ("m2", "h1"), ("m2", "h2")]

def test_a_repo_that_never_settles_gives_no_plan(monkeypatch):
    fake_github(monkeypatch, [(f"m{i}", "h") for i in range(9)], [])
    with pytest.raises(RuntimeError): F.train("a/b", None)

def test_a_repo_with_no_main_is_unknown(monkeypatch):
    monkeypatch.setattr(F, "run", lambda *c, **k: type("R", (), {"stdout": "[]" if c[0] == "gh" else ""}))
    with pytest.raises(RuntimeError, match="no main"): F.train("a/b", None)

def test_a_draft_is_not_called_landable(monkeypatch, capsys):
    row = dict(number=7, title="", draft=True, head="h", state="clean", files=["a"], clash=[])
    monkeypatch.setattr(F, "train", lambda *a: dict(repo="a/b", main="m" * 40, other_base=[], train=[7], rows=[row], hot=[]))
    F.main(["a/b"])
    assert "still drafts, so not yet landable: #7" in capsys.readouterr().out

def test_a_command_that_hangs_is_unknown(monkeypatch):
    monkeypatch.setattr(F, "LIMIT", 0.2)
    with pytest.raises(RuntimeError, match="did not finish"): F.run(sys.executable, "-c", "import time; time.sleep(30)")

def test_the_json_plan_names_its_drafts(monkeypatch, capsys):
    row = dict(number=7, title="", draft=True, head="h", state="clean", files=["a"], clash=[])
    monkeypatch.setattr(F, "train", lambda *a: dict(repo="a/b", main="m", other_base=[], train=[7], rows=[row], hot=[]))
    F.main(["a/b", "--json"])
    assert json.loads(capsys.readouterr().out)["drafts"] == [7]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
