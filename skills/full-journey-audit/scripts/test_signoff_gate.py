"""Locked tests for signoff_gate.py. Each failure case is a positive control: the gate must say NOT PROVEN."""
import copy
import json
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
GATE = os.path.join(HERE, "signoff_gate.py")

# One evidence file per device per lane, added 21/12/2026 (Phill, queue/DECISIONS.md section 21 item 5).
DEVICES = ("desktop", "tablet", "mobile")
DEVICE_EVIDENCE = {a: {v: [f"ev/{a}-{v}.png"] for v in DEVICES} for a in ("claude", "cursor")}

GOOD = {
    "app": "demo",
    "production": {"url": "https://demo.example", "sha": "abc1234", "sha_source": "vercel dpl_x"},
    "journeys": [{
        "id": "J01", "roles": ["owner"], "viewports": ["desktop", "tablet", "mobile"],
        "handoffs": [{"from": "form", "to": "db", "check": "api readback", "status": "proven"}],
        "built_by": "claude",
        "verdicts": {
            "claude": {"result": "PASS", "sha": "abc1234", "url": "https://demo.example", "evidence": ["ev/claude.zip"], "viewport_evidence": DEVICE_EVIDENCE["claude"]},
            "cursor": {"result": "PASS", "sha": "abc1234", "url": "https://demo.example", "evidence": ["ev/cursor.zip"], "viewport_evidence": DEVICE_EVIDENCE["cursor"], "model": "grok-4.7-high"},  # model added 21/12 (stricter gate, see test_signoff_gate_model.py)
        },
    }],
    "defects": [{"id": "UNI-1", "severity": "P1", "status": "fixed", "fixed_by": "claude", "verified_by": "cursor", "regression_test": "t.spec.ts"}],
    "disagreements": [],
}


def run(tmp_path, m):
    (tmp_path / "ev").mkdir(exist_ok=True)
    for n in ("claude.zip", "cursor.zip"):
        (tmp_path / "ev" / n).write_text("x")
    for files in (f for lane in DEVICE_EVIDENCE.values() for f in lane.values()):
        (tmp_path / files[0]).write_text(files[0])
    p = tmp_path / "m.json"
    p.write_text(json.dumps(m))
    r = subprocess.run([sys.executable, GATE, str(p)], capture_output=True, text=True)
    return r.returncode, r.stdout


def mutate(fn):
    m = copy.deepcopy(GOOD)
    fn(m)
    return m


def test_all_proven_signs_off(tmp_path):
    code, out = run(tmp_path, GOOD)
    assert code == 0 and "LIVE AND PROVEN" in out and "1/1" in out


CASES = {
    "missing_cursor_verdict": lambda m: m["journeys"][0]["verdicts"].pop("cursor"),
    "cursor_fail": lambda m: m["journeys"][0]["verdicts"]["cursor"].update(result="FAIL"),
    "sha_mismatch": lambda m: m["journeys"][0]["verdicts"]["cursor"].update(sha="zzz9999"),
    "url_not_prod": lambda m: m["journeys"][0]["verdicts"]["claude"].update(url="https://preview.example"),
    "evidence_missing": lambda m: m["journeys"][0]["verdicts"]["claude"].update(evidence=["ev/nope.zip"]),
    "no_evidence": lambda m: m["journeys"][0]["verdicts"]["claude"].update(evidence=[]),
    "mobile_untested": lambda m: m["journeys"][0].update(viewports=["desktop"]),
    "ui_only_handoff": lambda m: m["journeys"][0]["handoffs"][0].update(status="ui-only"),
    "self_verified_fix": lambda m: m["defects"][0].update(verified_by="claude"),
    "open_defect": lambda m: m["defects"][0].update(status="open"),
    "p1_wontfix": lambda m: m["defects"][0].update(status="wontfix-approved"),
    "no_regression_test": lambda m: m["defects"][0].pop("regression_test"),
    "unresolved_disagreement": lambda m: m["disagreements"].append({"journey": "J01", "claude": "PASS", "cursor": "FAIL"}),
    "sha_from_memory": lambda m: m["production"].pop("sha_source"),
    "no_journeys": lambda m: m.update(journeys=[]),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_gate_refuses(tmp_path, name):
    code, out = run(tmp_path, mutate(CASES[name]))
    assert code == 1, f"{name} should be NOT PROVEN:\n{out}"
    assert "NOT PROVEN" in out


def test_blocked_external_exits_2(tmp_path):
    code, out = run(tmp_path, mutate(lambda m: m.update(blocked_external=[{"item": "live charge", "needs": "Phill GO"}])))
    assert code == 2 and "BLOCKED-EXTERNAL" in out
