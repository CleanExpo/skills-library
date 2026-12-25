"""Each jam here really happened between 17 and 25 December 2026. The good twin beside it must stay quiet."""
import datetime as dt, sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import jams as J

H = "5ce8dac0"
def pr(**k): return {**dict(number=2988, head=H, draft=False, merge_state="BLOCKED", receipt="pending", receipt_text="Not reviewed yet: Codex login needs renewing. Retries automatically."), **k}
def row(**k): return {**dict(head_sha=H, primary_agent="codex", reviewer_agent="cursor", ci_mirror_verdict="PASS", mutation_control_verdict="PASS", receipt_signature="s"), **k}

def test_passed_but_github_never_told():
    assert J.passed_not_published([pr()], [row()], "a/b")
def test_quiet_when_published_other_commit_or_self_review():
    assert not J.passed_not_published([pr(receipt="success")], [row()], "a/b")
    assert not J.passed_not_published([pr(head="other")], [row()], "a/b")
    assert not J.passed_not_published([pr()], [row(reviewer_agent="Codex")], "a/b")
    assert not J.passed_not_published([pr()], [row(ci_mirror_verdict="FAIL")], "a/b")
def test_newest_ledger_row_wins():
    assert not J.passed_not_published([pr()], [row(), row(ci_mirror_verdict="FAIL")], "a/b")
def test_crashed_review_is_not_a_failed_review():
    assert J.never_reviewed([pr(receipt="failure", receipt_text="Codex exited 1")]) and J.never_reviewed([pr()])
    assert not J.never_reviewed([pr(receipt="failure", receipt_text="FAIL: 2 blocking findings")])
    assert not J.never_reviewed([pr(receipt="success", receipt_text="PASS reviewer=codex")])
def test_one_click():
    assert J.one_click([pr(receipt="success", merge_state="CLEAN")])
    assert not J.one_click([pr(receipt="success", merge_state="CLEAN", draft=True)])
    assert not J.one_click([pr(receipt="pending", merge_state="CLEAN")])
def run(w, c, t): return dict(workflow=w, conclusion=c, created=t)
def test_red_main():
    assert J.red_main([run("Unit Tests", "success", "2026-12-22T01"), run("Unit Tests", "failure", "2026-12-23T01")])
    assert not J.red_main([run("Unit Tests", "failure", "2026-12-22T01"), run("Unit Tests", "success", "2026-12-23T01")])
    assert J.red_main([run("U", "failure", "2026-12-22"), run("U", "cancelled", "2026-12-23"), run("U", "", "2026-12-24")])
def test_queue_dry():
    now = dt.datetime(2026, 12, 25, 12, tzinfo=dt.timezone.utc); later = now + dt.timedelta(hours=3)
    assert J.queue_dry([], now) and J.queue_dry([dict(name="a", not_before=later)], now)
    assert not J.queue_dry([dict(name="a", not_before=None)], now)
RULING = "5. Sign-off gate (job 00-07b, PHILL.md 21/12 13:20): YES."
def test_answered_but_still_held():
    f = "00-07f-signoff-gate-hole-6-and-474.WAITING-ON-PHILL.md"
    assert J.answered_held([(f, "WAITING ON PHILL (00-07b, 21/12): runs only after his yes")], RULING)
    assert not J.answered_held([("00-02o-carsi-l2.WAITING-ON-PHILL.md", "Release only after Phill answers")], RULING)
    assert not J.answered_held([("00-07f.DONE.md", "(00-07b, 21/12)")], RULING)
def test_same_work_under_new_names_counts_together():
    reds = ["2026-12-23 07:32 | 23-recover-2882 | red | 85 min", "2026-12-24 03:26 | 24-recover-2882 | red (exit 1) | 0 min", "2026-12-24 06:05 | 24-recover-2882-resume1 | red | 156 min"]
    assert J.same_fault(reds)[0][0] == "2882"
    assert not J.same_fault(reds[:2]) and not J.same_fault(reds + ["2026-12-25 01:00 | 25-recover-2882 | green | 9 min"])
def test_a_green_review_job_does_not_clear_the_work():
    reds = [f"2026-12-2{i} 07:32 | 2{i}-recover-2961 | red | 5 min" for i in (1, 2, 3)]
    assert J.same_fault(reds + ["2026-12-23 10:14 | 23-recover-2961-answer-r1 | green | 35 min"])
def test_unreadable_source_is_said_not_hidden(capsys, tmp_path):
    assert J.main(["--hold", str(tmp_path), "--decisions", str(tmp_path / "missing")]) == 2
    assert "UNKNOWN" in capsys.readouterr().out
def test_reviewed_work_left_as_a_draft():
    assert J.passed_but_draft([pr(receipt="success", draft=True)])
    assert not J.passed_but_draft([pr(receipt="success")]) and not J.passed_but_draft([pr(draft=True)])
def test_a_pass_needs_a_signed_receipt_and_no_failed_part():
    assert not J.passed_not_published([pr()], [row(receipt_signature="")], "a/b")
    assert not J.passed_not_published([pr()], [row(review_verdict="FAIL")], "a/b")
    assert not J.passed_not_published([pr()], [row(review_verdict="PENDING")], "a/b")
    assert not J.passed_not_published([pr()], [row(review_verdict="")], "a/b") and not J.passed_not_published([pr()], [row(review_verdict=None)], "a/b")
    assert J.passed_not_published([pr()], [row(merged_with_main_verdict="SAME-TREE", mutation_control_verdict="N/A")], "a/b")
def test_missing_folder_or_broken_ledger_is_unknown(capsys, tmp_path, monkeypatch):
    (tmp_path / "d").write_text("x"); led = tmp_path / "l"; led.write_text('{"head_sha":"a"}\n{"head_sha":"a"')
    assert J.main(["--queue", str(tmp_path / "no")]) == 2 and J.main(["--hold", str(tmp_path / "no"), "--decisions", str(tmp_path / "d")]) == 2
    monkeypatch.setattr(J, "read_prs", lambda r: [pr()]); monkeypatch.setattr(J, "read_runs", lambda r: [])
    assert J.main(["a/b", "--ledger", str(led)]) == 2 and "PASSED, NOT PUBLISHED (JSONDecodeError)" in capsys.readouterr().out
def test_a_window_or_ledger_that_would_read_nothing_is_refused(tmp_path):
    for args in (["--status", str(tmp_path), "--days", "-1"], ["--status", str(tmp_path), "--ledger", str(tmp_path / "none")]):
        with pytest.raises(SystemExit) as e: J.main(args)
        assert e.value.code == 2
def test_a_list_of_statuses_cut_short_is_not_an_answer(monkeypatch):
    rows = [dict(number=1, headRefOid=H, isDraft=False, mergeStateStatus="CLEAN")]
    monkeypatch.setattr(J, "gh", lambda *a: rows if a[0] == "pr" else {"total_count": 101, "statuses": [{"context": "x"}] * 100})
    with pytest.raises(RuntimeError): J.read_prs("a/b")
def test_only_a_success_clears_a_red_main():
    for later in ("skipped", "neutral", "cancelled", "", None):
        assert J.red_main([run("Unit Tests", "failure", "1"), run("Unit Tests", later, "2")])
    assert not J.red_main([run("Unit Tests", "failure", "1"), run("Unit Tests", "success", "2"), run("Unit Tests", "skipped", "3")])
def test_two_workflows_with_one_name_are_kept_apart():
    assert J.red_main([{**run("CI", "failure", "1"), "id": 1}, {**run("CI", "success", "2"), "id": 2}])
def test_a_review_of_another_repository_never_counts():
    assert not J.passed_not_published([pr()], [row(repo="c/d")], "a/b")
    assert J.passed_not_published([pr()], [row(repo="A/b"), row(repo="c/d", review_verdict="FAIL")], "a/b")
    assert "does not name its repository" in J.passed_not_published([pr()], [row()], "a/b")[0][1]
def test_no_source_or_an_empty_one_is_refused_not_called_clean():
    for args in ([], ["--queue", ""], ["--hold", " ", "--decisions", "d"], ["--status", ""], ["a/b", "--ledger", ""], [""], ["--hold", "h"],
                 ["--decisions", "d"], ["--status", "s", "--days", "999999999"]):
        with pytest.raises(SystemExit) as e: J.main(args)
        assert e.value.code == 2
def test_a_hold_is_read_the_way_the_runner_reads_it(tmp_path):
    (tmp_path / "a.md").write_text("\n" * 30 + "NOT-BEFORE: 2099-01-01T00:00:00Z\n")
    assert J.read_jobs(tmp_path)[0]["not_before"].year in (2098, 2099)
def test_a_ruling_named_at_the_end_of_a_note_is_found():
    assert J.answered_held([("x.WAITING-ON-PHILL.md", "wait for 00-07b")], "ruling 00-07b yes")
def test_an_older_green_does_not_clear_newer_reds():
    rows = [f"2026-12-2{d} 07:00 | 21-recover-2961 | {w} | 5 min" for d, w in ((4, "red"), (3, "green"), (5, "red"), (6, "red"))]
    assert J.same_fault(rows)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
