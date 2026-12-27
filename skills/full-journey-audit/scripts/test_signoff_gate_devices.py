"""Locked tests (added 21/12/2026, job 00-07g): each lane shows its own evidence for every device the row lists.
Source: hole 6 of the Cursor recheck; Phill's yes is queue/DECISIONS.md section 21 item 5. Seen to fail on the gate at b66b330."""
import pytest
from test_signoff_gate import DEVICES, mutate, run
from test_signoff_gate_holes import own_home, rule  # noqa: F401  (own_home is an autouse fixture)


def lane(who, fn):
    return mutate(lambda m: fn(m["journeys"][0]["verdicts"][who]))


CASES = {
    "no_device_evidence": lambda v, who: v.pop("viewport_evidence"),
    "not_a_map": lambda v, who: v.update(viewport_evidence=[f"ev/{who}-mobile.png"]),
    "one_device_missing": lambda v, who: v["viewport_evidence"].pop("mobile"),
    "empty_list": lambda v, who: v["viewport_evidence"].update(mobile=[]),
    "text_not_list": lambda v, who: v["viewport_evidence"].update(mobile=f"ev/{who}-mobile.png"),
    "file_not_there": lambda v, who: v["viewport_evidence"].update(mobile=["ev/nope.png"]),
    "folder_not_file": lambda v, who: v["viewport_evidence"].update(mobile=["ev"]),
    "same_file_for_two": lambda v, who: v["viewport_evidence"].update(mobile=[f"ev/{who}-desktop.png"]),
}


@pytest.mark.parametrize("who", ["claude", "cursor"])
@pytest.mark.parametrize("name", sorted(CASES))
def test_device_evidence_refused(tmp_path, name, who):
    code, out = run(tmp_path, lane(who, lambda v: CASES[name](v, who)))
    assert code == 1 and "NOT PROVEN" in out, out
    assert f"{who} device evidence" in out and "mobile" in out, out


@pytest.mark.parametrize("content", ["", "ev/cursor-desktop.png"])
def test_empty_file_or_copy_of_another_device_refused(tmp_path, content):
    (tmp_path / "ev").mkdir()
    (tmp_path / "ev" / "copy.png").write_text(content)
    code, out = run(tmp_path, lane("cursor", lambda v: v["viewport_evidence"].update(mobile=["ev/copy.png"])))
    assert code == 1 and "cursor device evidence" in out and "mobile" in out, out


@pytest.mark.parametrize("device", DEVICES)
def test_each_listed_device_is_checked(tmp_path, device):
    code, out = run(tmp_path, lane("cursor", lambda v: v["viewport_evidence"].pop(device)))
    assert code == 1 and f"cursor device evidence missing for {device}" in out, out


def test_waived_device_needs_no_evidence_but_the_listed_one_does(tmp_path, own_home):  # noqa: F811
    rule(own_home, "VIEWPORT-WAIVER demo J01 tablet,mobile")

    def desktop_only(m, files):
        m["journeys"][0].update(viewports=["desktop"], viewports_waiver="ruled")
        for who, v in m["journeys"][0]["verdicts"].items():
            v["viewport_evidence"] = {"desktop": [f"ev/{who}-desktop.png"]} if files else {}

    assert run(tmp_path, mutate(lambda m: desktop_only(m, True)))[0] == 0
    code, out = run(tmp_path, mutate(lambda m: desktop_only(m, False)))
    assert code == 1 and "device evidence missing for desktop" in out, out
