"""Locked tests (added 25/12/2026, job 25-g): what the Codex review and CodeRabbit found on skills-library #474 at 8152f038.
Each refusal was seen to fail on the gate and cursor_verify.sh at work-queue 9cf9e64."""
import pytest
from test_cursor_verify_trust import STUB, lab  # noqa: F401  (lab is a fixture)
from test_signoff_gate import mutate, run

LANES = ("claude", "cursor")


def other(who):
    return LANES[1 - LANES.index(who)]


def mobile_is(who, path):
    return mutate(lambda m: m["journeys"][0]["verdicts"][who]["viewport_evidence"].update(mobile=[path]))


@pytest.mark.parametrize("who", LANES)
def test_other_lanes_file_for_another_device_refused(tmp_path, who):
    code, out = run(tmp_path, mobile_is(who, f"ev/{other(who)}-desktop.png"))
    assert code == 1 and "device evidence" in out and "mobile" in out, out


@pytest.mark.parametrize("who", LANES)
def test_copy_of_other_lanes_file_for_another_device_refused(tmp_path, who):
    (tmp_path / "ev").mkdir()
    (tmp_path / "ev" / "copy.png").write_text(f"ev/{other(who)}-desktop.png")  # run() writes each file's own name into it
    code, out = run(tmp_path, mobile_is(who, "ev/copy.png"))
    assert code == 1 and "device evidence" in out and "mobile" in out, out


@pytest.mark.parametrize("who", LANES)
def test_other_lanes_file_for_the_same_device_refused(tmp_path, who):
    code, out = run(tmp_path, mobile_is(who, f"ev/{other(who)}-mobile.png"))
    assert code == 1 and "device evidence" in out and "both lanes" in out, out


def test_two_lanes_may_take_the_same_picture_in_their_own_files(tmp_path):
    (tmp_path / "ev").mkdir()
    (tmp_path / "ev" / "own.png").write_text("ev/claude-mobile.png")
    code, out = run(tmp_path, mobile_is("cursor", "ev/own.png"))
    assert code == 0, out


def wontfix(severity):
    return mutate(lambda m: m["defects"][0].update(severity=severity, status="wontfix-approved"))


@pytest.mark.parametrize("severity", ["S1", "S2", "s1", " P1 ", "p0", None, "high"])
def test_serious_or_unknown_severity_cannot_be_wontfix(tmp_path, severity):
    code, out = run(tmp_path, wontfix(severity))
    assert code == 1 and "cannot be wontfix" in out, out


@pytest.mark.parametrize("severity", ["S3", "S4", "P2", "P3"])
def test_minor_defect_may_be_wontfix(tmp_path, severity):
    code, out = run(tmp_path, wontfix(severity))
    assert code == 0, out


def test_allowed_folder_that_is_itself_a_link_refused(lab, tmp_path):  # noqa: F811
    real = tmp_path / "elsewhere"
    real.mkdir()
    (lab.home / "session-handoffs").rmdir()
    (lab.home / "session-handoffs").symlink_to(real)
    code, err, call = lab(real / "repo")
    assert code == 6 and "trust" in err and call is None, err


def test_verdict_from_an_earlier_run_is_not_accepted(lab, tmp_path):  # noqa: F811
    repo = lab.home / "session-handoffs" / "work" / "audit"
    assert lab(repo)[0] == 0
    silent = "\n".join(line for line in STUB.splitlines() if "verdict.json" not in line)
    (tmp_path / "bin" / "cursor-agent").write_text(silent + "\n")
    code, err, _ = lab(repo)
    assert code == 5 and "no verdict.json" in err, err
