"""The rules in SKILL.md and references/voyage.md, checked on real evidence files in a real git repository."""
import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import captain as C

E = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
MERGE, LIVE = "b" * 40, "c" * 40
SITE = "https://example.com"


class Voyage:
    """One item with a real commit. Every proof is made by captain.prove, never typed."""

    def __init__(self, where: Path, files: dict, touches: list):
        self.where = where
        self.git("init", "-q", "-b", "main", ".")
        (where / "start.txt").write_text("start\n")
        self.git("add", "-A"); self.git("commit", "-qm", "start")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.head = self.commit(files)
        self.item = {"id": "X-1", "idea": "i", "who": "w", "result": "r", "acceptance": ["pays", "gets a receipt"],
                     "live_check": ["open it"], "touches": touches, "site": SITE, "builder_family": "anthropic",
                     "head": self.head, "changed": sorted(files)}
        self.item["go"] = self.yes("build it", C.go_stamp(self.item))

    def git(self, *a):
        return subprocess.run(["git", *a], cwd=self.where, env=E, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files):
        for name, text in files.items():
            (self.where / name).parent.mkdir(parents=True, exist_ok=True)
            (self.where / name).write_text(text)
            self.git("add", name)
        self.git("commit", "-qm", "change")
        return self.git("rev-parse", "HEAD")

    @staticmethod
    def yes(words, stamp):
        return {"by": "founder", "answer": "yes", "words": words, "source": "chat", "for": stamp}

    def checks(self, key):
        return "".join(f"captain-check {C.check_id(x)} pass\n" for x in self.item[key])

    def prove(self, name, says="", code=0, times=1, commit=None):
        return C.prove(self.item, name, commit or self.head, times, [sys.executable, "-c", f"import sys; print({says!r}); sys.exit({code})"])

    def undo(self):
        """The change taken out: every file it touched is as it was before."""
        for f in self.git("diff", "--name-only", "--no-renames", "origin/main", self.head).splitlines():
            if self.git("ls-tree", "--name-only", "origin/main", f):
                self.git("checkout", "origin/main", "--", f)
            else:
                self.git("rm", "-qf", f)

    def redo(self):
        self.git("reset", "-q", "--hard", self.head)

    def tests(self, red=None):
        """One command, run with the change and without it."""
        command = [sys.executable, "-c", "import pathlib, sys; sys.exit(0 if pathlib.Path(%r).exists() else 1)" % self.item["changed"][0]]
        self.item["tests"] = {"sha": self.head, **C.prove(self.item, "tests", self.head, 1, command)}
        self.undo()
        self.item["tests_without"] = {"sha": self.head, **C.prove(self.item, "tests-without", self.head, 1, red or command)}
        self.redo()

    def live_words(self, site=SITE, errors=0):
        return self.checks("live_check") + f"captain-new-errors {errors}\ncaptain-site {site} {LIVE}"

    def sail(self):
        """Every stage, done properly."""
        i, on = self.item, {"sha": self.head}
        self.tests()
        i["simulation"] = {**on, **self.prove("simulation", self.checks("acceptance"), times=3), "target": "product"}
        i["review"] = {**on, **self.prove("review", "VERDICT: PASS"), "family": "openai"}
        i["second_review"] = {**on, **self.prove("second-review", "VERDICT: PASS"), "family": "google"}
        i["merge"] = {"sha": MERGE, "head": self.head, "changed": i["changed"]}
        i["live"] = {"sha": LIVE, "contains": MERGE, **self.prove("live", self.live_words(), commit=LIVE)}
        i["accepted"] = self.yes("done", C.accept_stamp(i))
        return i

    def stuck_at(self):
        return C.stage(self.item)["next"]


@pytest.fixture
def voyage(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(C, "BASE", tmp_path)
    return Voyage(tmp_path, {"app/page.tsx": "new\n"}, ["app"])


def test_a_voyage_with_every_proof_is_done(voyage):
    voyage.sail()
    assert C.stage(voyage.item) == {"id": "X-1", "reached": "accepted", "next": None, "missing": [], "done": True}


@pytest.mark.parametrize("gone, stage", [
    ("idea", "captured"), ("acceptance", "planned"), ("live_check", "planned"), ("site", "planned"), ("go", "planned"),
    ("head", "built"), ("changed", "built"), ("tests", "tested"), ("tests_without", "tested"), ("simulation", "simulated"), ("review", "reviewed"),
    ("second_review", "reviewed"), ("merge", "released"), ("live", "live"), ("accepted", "accepted")])
def test_no_stage_passes_without_its_own_proof(voyage, gone, stage):
    voyage.sail(); del voyage.item[gone]
    assert not C.stage(voyage.item)["done"]
    assert C.STAGES.index(voyage.stuck_at()) <= C.STAGES.index(stage)


def test_a_new_commit_voids_every_proof_after_built(voyage):
    voyage.sail(); voyage.item["head"] = voyage.commit({"app/page.tsx": "newer\n"})
    assert voyage.stuck_at() == "tested"


def test_a_changed_plan_voids_the_go_and_then_the_proofs(voyage):
    voyage.sail(); voyage.item["live_check"] = ["an easier step"]
    assert voyage.stuck_at() == "planned"
    voyage.item["go"] = voyage.yes("yes", C.go_stamp(voyage.item))
    assert voyage.stuck_at() == "tested"


@pytest.mark.parametrize("name, stage, times", [("tests", "tested", 1), ("simulation", "simulated", 3), ("live", "live", 1)])
def test_a_later_failed_run_beats_an_older_pass(voyage, name, stage, times):
    voyage.sail()
    voyage.prove(name, "broke", code=1, times=times, commit=LIVE if name == "live" else None)
    assert voyage.stuck_at() == stage


def test_a_later_run_that_never_finished_beats_an_older_pass(voyage, monkeypatch):
    voyage.sail(); monkeypatch.setattr(C, "RUN_LIMIT", 0.5)
    got = C.prove(voyage.item, "tests", voyage.head, 1, [sys.executable, "-c", "import time; time.sleep(60)"])
    assert got["passed"] is False and voyage.stuck_at() == "tested"


@pytest.mark.parametrize("damage", [lambda f: f.unlink(), lambda f: f.write_text("{"), lambda f: f.write_text("[]"), lambda f: f.write_text("{}")])
def test_a_lost_or_damaged_record_of_the_latest_run_is_not_a_pass(voyage, damage):
    voyage.sail(); damage(voyage.where / "X-1-latest.json")
    assert voyage.stuck_at() == "tested"


def test_a_file_edited_after_the_run_does_not_count(voyage):
    voyage.sail(); log = voyage.where / voyage.item["tests"]["evidence"]["path"]
    log.write_text(log.read_text() + "note\n")
    assert voyage.stuck_at() == "tested"


def test_a_stale_file_list_cannot_skip_the_simulation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path); monkeypatch.setattr(C, "BASE", tmp_path)
    v = Voyage(tmp_path, {"docs/setup.md": "words\n", "app/checkout.ts": "code\n"}, ["app", "docs"])
    v.sail(); del v.item["simulation"]
    assert v.stuck_at() == "simulated"
    v.item["changed"] = v.item["merge"]["changed"] = ["docs/setup.md"]
    assert v.stuck_at() == "tested"


def test_only_documents_changed_needs_no_simulation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path); monkeypatch.setattr(C, "BASE", tmp_path)
    v = Voyage(tmp_path, {"docs/setup.md": "words\n"}, ["docs"])
    v.sail(); del v.item["simulation"]
    assert C.stage(v.item)["done"]


def test_code_moved_into_docs_still_counts_as_code(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path); monkeypatch.setattr(C, "BASE", tmp_path)
    v = Voyage(tmp_path, {"app/a.ts": "one\ntwo\nthree\n"}, ["app", "docs"])
    v.git("update-ref", "refs/remotes/origin/main", "HEAD")
    (tmp_path / "docs").mkdir(); v.git("mv", "app/a.ts", "docs/a.md"); v.git("commit", "-qm", "move")
    v.head = v.item["head"] = v.git("rev-parse", "HEAD")
    v.item["tests"] = {"sha": v.head, **v.prove("tests")}
    assert 'captain-changed ["app/a.ts", "docs/a.md"]' in (tmp_path / v.item["tests"]["evidence"]["path"]).read_text()


def test_work_outside_the_plan_is_stopped(voyage):
    voyage.item["changed"] = ["app/page.tsx", "billing/pay.ts"]
    assert "outside the plan: billing/pay.ts" in C.stage(voyage.item)["missing"][0]


@pytest.mark.parametrize("site, errors", [("https://preview.example.com", 0), (SITE, 2)])
def test_a_preview_or_new_errors_do_not_prove_live(voyage, site, errors):
    voyage.sail(); voyage.item["live"].update(voyage.prove("live", voyage.live_words(site, errors), commit=LIVE))
    assert voyage.stuck_at() == "live"


def test_the_live_commit_must_contain_this_merge(voyage):
    voyage.sail(); voyage.item["live"]["contains"] = None
    assert voyage.stuck_at() == "live"


@pytest.mark.parametrize("says", ["VERDICT: FAIL", "Unable to review", "VERDICT: PASS\nVERDICT: FAIL"])
def test_a_review_needs_the_reviewers_own_pass(voyage, says):
    voyage.sail(); voyage.item["review"].update(voyage.prove("review", says))
    assert voyage.stuck_at() == "reviewed"


def test_the_command_cannot_supply_the_verdict(voyage):
    voyage.sail()
    voyage.item["review"].update(C.prove(voyage.item, "review", voyage.head, 1, [sys.executable, "-c", "print('Unable to review')", "return VERDICT: PASS"]))
    assert voyage.stuck_at() == "reviewed"


def test_an_earlier_failed_review_in_the_same_proof_is_kept(voyage):
    voyage.sail(); flip = "import pathlib; p = pathlib.Path('seen'); print('VERDICT: ' + ('PASS' if p.exists() else 'FAIL')); p.write_text('x')"
    voyage.item["review"].update(C.prove(voyage.item, "review", voyage.head, 2, [sys.executable, "-c", flip]))
    assert voyage.stuck_at() == "reviewed"


@pytest.mark.parametrize("part, family", [("review", "Anthropic"), ("second_review", "openai"), ("second_review", " ANTHROPIC ")])
def test_reviewers_come_from_two_other_families(voyage, part, family):
    voyage.sail(); voyage.item[part]["family"] = family
    assert voyage.stuck_at() == "reviewed"


def test_simulation_needs_three_runs_that_agree(voyage):
    voyage.sail(); voyage.item["simulation"].update(voyage.prove("simulation", voyage.checks("acceptance"), times=2))
    assert voyage.stuck_at() == "simulated"


def test_a_check_written_for_other_words_does_not_answer(voyage):
    voyage.sail()
    voyage.item["simulation"].update(voyage.prove("simulation", f"captain-check {C.check_id('pays')} pass\ncaptain-check {C.check_id('other')} pass", times=3))
    assert voyage.stuck_at() == "simulated"


@pytest.mark.parametrize("words", ["Yes, but fix the header", "is it done?", "no", "don't ship it", "yes if it works", "maybe"])
def test_only_a_plain_yes_is_an_acceptance(voyage, words):
    voyage.sail(); voyage.item["accepted"]["words"] = words
    assert voyage.stuck_at() == "accepted"


def test_an_acceptance_is_for_one_exact_release(voyage):
    voyage.sail(); voyage.item["live"]["contains"] = voyage.item["merge"]["sha"] = "e" * 40
    assert voyage.stuck_at() == "accepted"


def test_a_goal_yes_covers_only_its_scope_and_no_founder_only_step(voyage):
    i = voyage.item; i["goal"] = "checkout"
    i["go"] = {**voyage.yes("go", C.goal_stamp("checkout", ["app"])), "scope": ["app"]}
    assert voyage.stuck_at() == "tested"
    assert C.stage({**i, "needs": "spend"})["next"] == "planned"
    assert C.stage({**i, "touches": ["app", "billing"]})["next"] == "planned"


def test_prove_refuses_code_that_is_not_that_commit(voyage):
    with pytest.raises(ValueError):
        voyage.prove("tests", commit="d" * 40)
    (voyage.where / "app/page.tsx").write_text("edited\n")
    with pytest.raises(ValueError):
        voyage.prove("tests")


def test_a_file_in_no_commit_cannot_help_a_proof_pass(voyage):
    (voyage.where / "helper.py").write_text("x = 1\n")
    with pytest.raises(ValueError, match="helper.py"):
        C.prove(voyage.item, "tests", voyage.head, 1, [sys.executable, "-c", "import helper"])
    assert not list(voyage.where.glob("X-1*"))


def test_the_card_and_its_evidence_may_sit_in_the_checkout_but_other_json_may_not(voyage):
    (voyage.where / "item.json").write_text(json.dumps(voyage.item))
    assert voyage.prove("tests")["passed"] and voyage.prove("tests")["passed"]
    (voyage.where / "package.json").write_text("{}")
    with pytest.raises(ValueError, match="package.json"):
        voyage.prove("tests")


def test_a_run_that_changes_the_code_it_checks_is_not_a_pass(voyage):
    got = C.prove(voyage.item, "tests", voyage.head, 1, [sys.executable, "-c", "open('app/page.tsx', 'w').write('easier')"])
    assert got["passed"] is False


def test_saying_the_tests_were_seen_failing_is_not_evidence(voyage):
    voyage.sail(); del voyage.item["tests_without"]; voyage.item["tests"]["seen_failing"] = True
    assert voyage.stuck_at() == "tested"


def test_the_failing_run_must_be_the_same_command(voyage):
    voyage.sail(); voyage.tests(red=[sys.executable, "-c", "raise SystemExit(1)"])
    assert voyage.item["tests_without"]["passed"] and voyage.stuck_at() == "tested"


@pytest.mark.parametrize("command", [["-c", "pass"], ["-c", "import os; os.kill(os.getpid(), 9)"]])
def test_a_pass_or_a_crash_is_not_a_test_seen_failing(voyage, command):
    voyage.undo()
    assert C.prove(voyage.item, "tests-without", voyage.head, 1, [sys.executable, *command])["passed"] is False


@pytest.mark.parametrize("change", [lambda v: None, lambda v: (v.where / "app/page.tsx").write_text("other\n"),
                                    lambda v: (v.undo(), (v.where / "start.txt").write_text("other\n"))])
def test_tests_without_needs_the_change_taken_out_and_nothing_else_touched(voyage, change):
    change(voyage)
    with pytest.raises(ValueError, match="put back"):
        voyage.prove("tests-without", code=1)


def test_the_card_cannot_call_code_low_risk(voyage):
    voyage.sail(); voyage.item["high_risk"] = False
    assert C.stage(voyage.item)["done"]
    del voyage.item["second_review"]
    assert voyage.stuck_at() == "reviewed"


def test_documents_marked_low_risk_need_one_reviewer(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path); monkeypatch.setattr(C, "BASE", tmp_path)
    v = Voyage(tmp_path, {"docs/setup.md": "words\n"}, ["docs"])
    v.sail(); del v.item["second_review"], v.item["tests_without"]
    assert v.stuck_at() == "reviewed"
    v.item["high_risk"] = False
    assert C.stage(v.item)["done"]


@pytest.mark.parametrize("name, says, times", [("review", "VERDICT: FAIL", 1), ("simulation", "all good", 3)])
def test_prove_never_says_passed_where_the_stage_says_no(voyage, name, says, times):
    assert voyage.prove(name, says, times=times)["passed"] is False


def test_evidence_must_sit_beside_the_card(voyage):
    voyage.sail(); name = voyage.item["tests"]["evidence"]["path"]
    voyage.item["tests"]["evidence"]["path"] = str(voyage.where / name)
    assert voyage.stuck_at() == "tested"


def test_two_cards_never_share_a_record():
    assert C._latest({"id": "A/B"}) != C._latest({"id": "A_B"}) == "A_B-latest.json"


@pytest.mark.parametrize("odd", [{"wip_limit": 1.5}, {"wip_limit": True}, {"wip_limit": -1}, {"live_faults": [{"what": "down"}]},
                                 {"repeats": [{"count": 3}]}, {"items": [{"id": "a", "needs": "spned"}]}])
def test_a_malformed_estate_is_unknown_not_a_plan(odd):
    with pytest.raises(ValueError):
        C.next_moves({"items": [], "live_faults": [], "repeats": [], **odd})


def test_reading_an_item_changes_nothing(voyage):
    voyage.sail(); before = copy.deepcopy(voyage.item), {f: f.read_bytes() for f in voyage.where.glob("*") if f.is_file()}
    C.stage(voyage.item); C.next_moves({"items": [voyage.item], "live_faults": [], "repeats": []})
    assert (voyage.item, {f: f.read_bytes() for f in voyage.where.glob("*") if f.is_file()}) == before


def test_an_unread_source_is_unknown_not_empty(tmp_path, capsys):
    for missing in ("items", "live_faults", "repeats"):
        estate = {k: [] for k in ("items", "live_faults", "repeats") if k != missing}
        (tmp_path / "e.json").write_text(json.dumps(estate))
        assert C.main(["next", str(tmp_path / "e.json")]) == 2
    assert "UNKNOWN" in capsys.readouterr().err


def test_an_old_incident_does_not_park_a_new_one(voyage):
    voyage.item["attempts"] = [{"stage": "live", "approach": a, "fault": "login down"} for a in "abc"]
    def plan(what): return C.next_moves({"items": [voyage.item], "live_faults": [{"id": "X-1", "what": what}], "repeats": []})
    assert plan("checkout down")["do"][0]["do"] == "fix-live" and not plan("login down")["do"]


def test_merge_is_asked_for_only_when_every_proof_is_there(voyage):
    voyage.sail(); del voyage.item["merge"]
    ask = C.next_moves({"items": [voyage.item], "live_faults": [], "repeats": []})["ask"]
    assert [a["decide"] for a in ask] == ["merge"]
    voyage.prove("tests", "broke", code=1)
    assert not C.next_moves({"items": [voyage.item], "live_faults": [], "repeats": []})["ask"]


def test_release_facts_come_from_github(monkeypatch):
    said = {"repos/a/b/pulls/7": {"merged": True, "merge_commit_sha": MERGE, "head": {"sha": "a" * 40}},
            f"repos/a/b/compare/{MERGE}...{LIVE}": {"status": "behind"}}
    monkeypatch.setattr(C, "_gh", lambda p: said[p] if p in said else [{"filename": "docs/a.md", "previous_filename": "app/a.ts"}])
    got = C.release("a/b", "7", LIVE)
    assert got["live"]["contains"] is None and got["merge"]["changed"] == ["app/a.ts", "docs/a.md"]
    said[f"repos/a/b/compare/{MERGE}...{LIVE}"]["status"] = "ahead"
    assert C.release("a/b", "7", LIVE)["live"]["contains"] == MERGE


def test_board_never_calls_the_unknown_ready():
    ok, receipt = [{"name": "checks", "status": "completed", "conclusion": "success"}], [{"context": "nexus/release-receipt", "state": "success"}]
    assert C.pr_bucket({"mergeable": True}, ok, receipt).startswith("receipted")
    assert C.pr_bucket({"mergeable": None}, ok, receipt) == "unknown"
    assert C.pr_bucket({"mergeable": True}, [], receipt) == "no checks ran"
    assert C.pr_bucket({"mergeable": True}, ok, []) == "no review receipt"
    assert C.pr_bucket({"mergeable": True}, [{**ok[0], "conclusion": "failure"}], receipt) == "checks red"


def test_the_rules_hold_over_random_work():
    assert C.audit(1500) == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
