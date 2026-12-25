"""Locked tests (added 21/12/2026, Mini chat): lane B must name a non-Claude model, or the 'independent' check can be Claude
approving Claude. cursor-agent with no --model, or --model auto, uses whatever model Cursor last used (pr-release-gate notes, 11/11/2026)."""
import copy
from test_signoff_gate import GOOD, run


def with_model(m):
    x = copy.deepcopy(GOOD)
    x["journeys"][0]["verdicts"]["cursor"]["model"] = m
    return x


def test_named_non_claude_model_passes(tmp_path):
    assert run(tmp_path, with_model("grok-4.7-high"))[0] == 0


def test_missing_model_fails(tmp_path):
    x = copy.deepcopy(GOOD)
    x["journeys"][0]["verdicts"]["cursor"].pop("model", None)
    code, out = run(tmp_path, x)
    assert code == 1 and "model" in out


def test_auto_model_fails(tmp_path):
    code, out = run(tmp_path, with_model("auto"))
    assert code == 1 and "model" in out


def test_claude_model_in_cursor_lane_fails(tmp_path):
    code, out = run(tmp_path, with_model("claude-sonnet-5-5"))
    assert code == 1 and "self-approval" in out
