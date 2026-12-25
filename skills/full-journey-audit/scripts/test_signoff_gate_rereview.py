"""Locked tests (added 25/12/2026, job 25-g): what the Codex review and CodeRabbit found on skills-library #474 at 8152f038.
Each refusal was seen to fail on the gate and cursor_verify.sh at work-queue 9cf9e64."""
import os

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


@pytest.mark.parametrize("who", LANES)
@pytest.mark.parametrize("how", ["copy", "symlink", "hardlink"])
@pytest.mark.parametrize("device", ["desktop", "mobile"])
def test_same_bytes_from_the_other_lane_refused_however_shared(tmp_path, who, how, device):
    """One rule for every way of sharing: round 2 found the hard link that a path comparison missed."""
    ev, name = tmp_path / "ev", f"{other(who)}-{device}.png"
    ev.mkdir()
    (ev / name).write_text(f"ev/{name}")
    if how == "copy":
        (ev / "shared.png").write_bytes((ev / name).read_bytes())
    elif how == "symlink":
        (ev / "shared.png").symlink_to(ev / name)
    else:
        os.link(ev / name, ev / "shared.png")
    code, out = run(tmp_path, mobile_is(who, "ev/shared.png"))
    assert code == 1 and f"{who} mobile ev/shared.png" in out, out


def test_a_lane_may_list_several_files_for_one_device(tmp_path):
    (tmp_path / "ev").mkdir()
    (tmp_path / "ev" / "trace.zip").write_text("trace")
    files = ["ev/claude-mobile.png", "ev/trace.zip"]
    code, out = run(tmp_path, mutate(
        lambda m: m["journeys"][0]["verdicts"]["claude"]["viewport_evidence"].update(mobile=files)))
    assert code == 0, out


@pytest.mark.parametrize("who", LANES)
@pytest.mark.parametrize("entry", [None, 7, True, "", " ", ["ev/claude.zip"], "m.json", "./m.json", "None", "ev/notes.txt", "ev/png"])
def test_device_entry_that_is_not_a_picture_video_or_trace_refused(tmp_path, who, entry):
    (tmp_path / "ev").mkdir()
    for name in ("None", "7", "True", "ev/notes.txt", "ev/png"):
        (tmp_path / name).write_text(name)
    code, out = run(tmp_path, mobile_is(who, entry))
    assert code == 1 and f"{who} device evidence for mobile" in out, out


@pytest.mark.parametrize("name", ["a.png", "a.JPG", "a.jpeg", "a.webp", "a.webm", "a.mp4", "trace.zip"])
def test_pictures_videos_and_traces_accepted(tmp_path, name):
    (tmp_path / "ev").mkdir()
    (tmp_path / "ev" / name).write_text(name)
    code, out = run(tmp_path, mobile_is("cursor", f"ev/{name}"))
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
