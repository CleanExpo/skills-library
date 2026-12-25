#!/usr/bin/env python3
"""LIVE AND PROVEN sign-off gate for full-journey-audit.

Exit codes: 0 = signed off, 1 = not proven (failures listed), 2 = all proven except BLOCKED-EXTERNAL items.
Usage: signoff_gate.py <coverage-matrix.json> [--report]
       signoff_gate.py --check-model <name>   (exit 0 when the model may run lane B; cursor_verify.sh asks this)
"""
import hashlib
import json
import os
import re
import sys

VERIFIERS = ("claude", "cursor")
VIEWPORTS = {"desktop", "tablet", "mobile"}
# What may stand as device evidence. An allow-list: the matrix itself, notes, reports and non-text entries are refused.
DEVICE_EVIDENCE_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".webm", ".mp4", ".zip")
# Only these may be won't-fix. S1/S2 (SKILL.md Phase 5), P0/P1 and any severity not listed here are refused.
WONTFIX_SEVERITIES = ("s3", "s4", "p2", "p3")
CLAUDE_NAMES = ("claude", "anthropic", "opus", "sonnet", "haiku", "fable")
# Lane B is an allow-list: a model family nobody has added here is refused, however new its name is.
LANE_B_MODEL = re.compile(r"^([\w.-]+/)?(grok|gpt|gemini|composer|deepseek)(?![a-z])")
TEST_FILE = re.compile(r"(\.(spec|test)\.\w+|_test\.\w+)$|^test_.+\.\w+$")
# Written only on Phill's word. Fixed here on purpose: a path taken from the matrix would let its author write the ruling.
# One line per waiver: VIEWPORT-WAIVER <app> <journey id> <device,device> Phill <date>: "<his words>"
RULINGS = os.path.join("~", "session-handoffs", "FOUNDER-GO.md")


def name_of(value):
    return str(value or "").strip().lower()


def is_claude(name):
    return any(c in name_of(name) for c in CLAUDE_NAMES)


def lane_b_model_problem(model):
    """Why this model may not run lane B, or None when it may."""
    mdl = name_of(model)
    if is_claude(mdl):
        return f"cursor ran {model}: Claude checking Claude is self-approval"
    if not mdl or "auto" in re.split(r"[^a-z0-9]+", mdl) or mdl in ("default", "unknown"):
        return "cursor model not named (auto/default can route to a Claude model)"
    if not LANE_B_MODEL.match(mdl):
        return f"cursor model {model} is not a listed non-Claude family (grok, gpt, gemini, composer, deepseek)"
    return None


def waiver_ruled(app, jid, missing):
    try:
        with open(os.path.expanduser(RULINGS), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    for line in lines:
        w = line.split()
        if len(w) >= 4 and w[0] == "VIEWPORT-WAIVER" and w[1:3] == [str(app), str(jid)] and missing <= set(w[3].split(",")):
            return True
    return False


def repro_test_exists(base, ref):
    """ref is a non-empty test file, relative to the matrix folder or any folder up to the repo root."""
    if not isinstance(ref, str) or os.path.isabs(ref) or not TEST_FILE.search(os.path.basename(ref)):
        return False
    folders, d = [os.path.realpath(base)], os.path.realpath(base)
    while not os.path.exists(os.path.join(d, ".git")):
        if os.path.dirname(d) == d:  # not in a repo: trust the matrix folder only
            folders = folders[:1]
            break
        d = os.path.dirname(d)
        folders.append(d)
    top = folders[-1]
    for folder in folders:
        fp = os.path.realpath(os.path.join(folder, ref))
        if fp.startswith(top + os.sep) and os.path.isfile(fp) and os.path.getsize(fp) > 0:
            return True
    return False


def device_evidence_problems(base, verdicts, devices):
    """Judged once per journey, across both lanes. Each lane needs its own non-empty file for each listed device:
    one set of bytes proves one device in one lane. Content is the only identity on purpose: a copy, a symlink and a
    hard link are all the same bytes, so no path or inode rule is needed (review rounds 1 and 2, 25/12/2026)."""
    problems, uses = [], {}
    for who in VERIFIERS:
        verdict = verdicts.get(who)
        if not verdict:
            continue  # check() already reports the missing verdict
        by_device = verdict.get("viewport_evidence")
        if not isinstance(by_device, dict):
            by_device = {}
        for device in sorted(devices):
            files = by_device.get(device)
            if not files or not isinstance(files, list):
                problems.append(f"{who} device evidence missing for {device} (viewport_evidence.{device} must list files)")
                continue
            for p in files:
                if not isinstance(p, str) or os.path.splitext(p)[1].lower() not in DEVICE_EVIDENCE_TYPES:
                    problems.append(f"{who} device evidence for {device} is not a picture, video or trace: {p}")
                    continue
                fp = os.path.join(base, p)
                if not os.path.isfile(fp) or os.path.getsize(fp) == 0:
                    problems.append(f"{who} device evidence for {device} missing or empty: {p}")
                    continue
                with open(fp, "rb") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
                uses.setdefault(digest, []).append((who, device, p))
    for same in uses.values():
        if len({(who, device) for who, device, _ in same}) > 1:
            lanes = " and ".join(sorted({who for who, _, _ in same}))
            shared = "several devices" if len({device for _, device, _ in same}) > 1 else "both lanes"
            problems.append(f"{lanes} device evidence is one file for {shared}: "
                            + ", ".join(f"{who} {device} {p}" for who, device, p in same)
                            + " (same bytes; if two real screenshots came out identical, attach each lane's trace instead)")
    return problems


def check(matrix_path):
    base = os.path.dirname(os.path.abspath(matrix_path))
    with open(matrix_path) as f:
        m = json.load(f)
    fails = []
    prod = m.get("production") or {}
    sha, url = prod.get("sha"), prod.get("url")
    if not sha or not url:
        fails.append("production.sha and production.url are required")
    if not prod.get("sha_source"):
        fails.append("production.sha_source missing (read the SHA from the deployment, not memory)")
    journeys = m.get("journeys") or []
    if not journeys:
        fails.append("no journeys in matrix")
    proven = 0
    for j in journeys:
        jid = j.get("id", "?")
        jf = []
        v = j.get("verdicts") or {}
        vps = set(j.get("viewports") or [])
        for who in VERIFIERS:
            d = v.get(who)
            if not d:
                jf.append(f"no {who} verdict")
                continue
            if d.get("result") != "PASS":
                jf.append(f"{who} verdict is {d.get('result')}")
            if d.get("sha") != sha:
                jf.append(f"{who} tested sha {d.get('sha')} not production {sha}")
            if d.get("url") != url:
                jf.append(f"{who} tested {d.get('url')} not production {url}")
            if who == "cursor":
                problem = lane_b_model_problem(d.get("model"))
                if problem:
                    jf.append(problem)
            ev = d.get("evidence") or []
            if not ev:
                jf.append(f"{who} gave no evidence")
            for p in ev:
                fp = os.path.join(base, p)
                if not os.path.isfile(fp) or os.path.getsize(fp) == 0:
                    jf.append(f"{who} evidence missing or empty: {p}")
        jf += device_evidence_problems(base, v, vps)
        missing = VIEWPORTS - vps
        waiver = j.get("viewports_waiver")
        if missing and not waiver:
            jf.append(f"viewports missing {sorted(missing)}")
        if waiver and not waiver_ruled(m.get("app"), jid, missing):
            jf.append(f"viewports_waiver has no founder ruling naming it in {RULINGS} (missing {sorted(missing)})")
        hs = j.get("handoffs") or []
        if not hs:
            jf.append("no data handoffs traced")
        for h in hs:
            if h.get("status") != "proven":
                jf.append(f"handoff {h.get('from')}->{h.get('to')} is {h.get('status')}")
        if not j.get("roles"):
            jf.append("no roles listed")
        if jf:
            fails += [f"[{jid}] {x}" for x in jf]
        else:
            proven += 1
    for key in ("defects", "disagreements"):
        if not isinstance(m.get(key), list):
            fails.append(f"{key} list missing (write [] when there are none)")
            m[key] = []
    for d in m["defects"]:
        did = d.get("id", "?")
        st = d.get("status")
        if st not in ("fixed", "wontfix-approved"):
            fails.append(f"[defect {did}] status {st}")
        if st == "wontfix-approved" and name_of(d.get("severity")) not in WONTFIX_SEVERITIES:
            fails.append(f"[defect {did}] {d.get('severity')} cannot be wontfix")
        if st == "fixed":
            fixer, checker = name_of(d.get("fixed_by")), name_of(d.get("verified_by"))
            if not fixer or not checker or fixer == checker or (is_claude(fixer) and is_claude(checker)):
                fails.append(f"[defect {did}] fixed_by {d.get('fixed_by')} cannot verify its own fix")
            if not d.get("regression_test"):
                fails.append(f"[defect {did}] no regression test")
    for x in m["disagreements"]:
        if not x.get("outcome") or not repro_test_exists(base, x.get("resolved_by")):
            fails.append(f"[disagreement {x.get('journey')}] not resolved by a repro test")
    blocked = m.get("blocked_external") or []
    return fails, blocked, proven, len(journeys)


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    if argv[1] == "--check-model":
        problem = lane_b_model_problem(argv[2] if len(argv) > 2 else "")
        print(problem or "OK")
        return 1 if problem else 0
    fails, blocked, proven, total = check(argv[1])
    print(f"proven ratio: {proven}/{total}")
    for f in fails:
        print("FAIL", f)
    for b in blocked:
        print("BLOCKED-EXTERNAL", b.get("item"), "| needs:", b.get("needs"))
    if fails:
        print("RESULT: NOT PROVEN")
        return 1
    if blocked:
        print("RESULT: PROVEN EXCEPT BLOCKED-EXTERNAL")
        return 2
    print("RESULT: LIVE AND PROVEN")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
