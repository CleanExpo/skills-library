#!/usr/bin/env python3
"""Fail-closed proof check for SDA visual acceptance, separate from creative judgement.

This gate verifies evidence identity and mandatory human/independent reviews.
It never generates scores, marks private screenshots approved, or publishes files.
"""
import argparse
import hashlib
import json
from pathlib import Path

RUBRIC = {
    "hierarchy": 20, "readability_contrast": 15,
    "art_direction_originality": 20, "motion_pacing": 15,
    "brand_fidelity": 10, "responsive_mobile": 10, "authenticity_rights": 10,
}
REQUIRED_VIEWPORTS = {"mobile", "tablet", "desktop"}
REQUIRED_FRAME_TIMES = {0, 5, 10, 15, 20, 30, 45, 55, 59}


def check(manifest_file, release=False):
    errors = []
    path = Path(manifest_file).resolve()
    root = path.parent
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        return ["manifest missing or invalid: " + str(e)]
    if d.get("schema_version") != 1:
        errors.append("schema_version must equal 1")
    def asset(rel, expected_sha, label):
        if not isinstance(rel, str) or not rel or not isinstance(expected_sha, str):
            errors.append(label + ": missing evidence path/hash")
            return False
        p = (root / rel).resolve()
        if not p.is_relative_to(root) or not p.is_file():
            errors.append(label + ": missing/outside evidence directory: " + str(rel))
            return False
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        if expected_sha != actual:
            errors.append(label + ": SHA256 mismatch: " + str(rel))
            return False
        return True
    a = d.get("audit") or {}
    audit_ok = asset(a.get("file"), a.get("sha256"), "Playwright audit")
    audits = []
    if audit_ok:
        try:
            audits = json.loads((root / a["file"]).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            errors.append("Playwright audit cannot be parsed: " + str(e))
    if not isinstance(audits, list) or not audits:
        errors.append("Playwright audit has no pages")
        audits = []
    shot_map = d.get("screenshots") or {}
    expected_pages = d.get("expected_pages") or []
    if not expected_pages:
        errors.append("expected_pages must not be empty")
    for name in expected_pages:
        present = [x for x in audits if x.get("name") == name]
        labels = {x.get("label") for x in present}
        missing = REQUIRED_VIEWPORTS - labels
        if missing:
            errors.append(name + ": missing viewports " + ", ".join(sorted(missing)))
        for x in present:
            label = name + "/" + str(x.get("label"))
            if x.get("status") != 200:
                errors.append(label + ": HTTP not 200")
            if x.get("brokenImages", 0) != 0:
                errors.append(label + ": broken loaded images")
            if x.get("overflowing"):
                errors.append(label + ": overflowing layout")
            if x.get("errors"):
                errors.append(label + ": browser errors " + str(x["errors"])[:190])
            filename = x.get("shot")
            asset(filename, shot_map.get(filename), label + " screenshot")
    if release:
        footage = d.get("film") or {}
        asset(footage.get("file"), footage.get("sha256"), "master film")
        frames = footage.get("frames") or []
        found_times = {f.get("second") for f in frames if isinstance(f, dict)}
        for second in sorted(REQUIRED_FRAME_TIMES - found_times):
            errors.append("missing film-frame inspection at " + str(second) + "s")
        for f in frames:
            if isinstance(f, dict):
                asset(f.get("file"), f.get("sha256"), "frame " + str(f.get("second")))
        reviews = d.get("reviews") or {}
        for role in ["sda", "independent_challenger"]:
            entry = reviews.get(role) or {}
            scores = entry.get("scores") or {}
            if not entry.get("reviewer") or not entry.get("findings"):
                errors.append(role + ": reviewer identity and actual critique required")
            if set(scores) != set(RUBRIC):
                errors.append(role + ": incomplete design rubric")
            else:
                for k, max_points in RUBRIC.items():
                    val = scores[k]
                    if not isinstance(val, (int, float)) or val < max_points/2 or val > max_points:
                        errors.append(role + ": score out of bounds: " + k)
                if sum(v for v in scores.values() if isinstance(v, (int, float))) < 85:
                    errors.append(role + ": score below 85")
        if reviews.get("sda", {}).get("reviewer") == reviews.get("independent_challenger", {}).get("reviewer"):
            errors.append("independent challenger must differ from SDA")
        for key in ["creative_direction_approved", "brand_rights_verified", "claims_verified", "audio_rights_verified", "caption_alignment_verified", "actual_full_playback_verified"]:
            if d.get("acceptance", {}).get(key) is not True:
                errors.append("acceptance missing: " + key)
        if not d.get("approved_baseline_sha256") or not d.get("comparison_report_sha256"):
            errors.append("frozen prior baseline and visual comparison evidence required")
        accepted = d.get("founder_approval") or {}
        if accepted.get("master_sha256") != footage.get("sha256") or not accepted.get("approver") or not accepted.get("approved_at"):
            errors.append("exact-master founder approval missing or mismatched")
        iteration = d.get("iteration_count")
        if not isinstance(iteration, int) or iteration < 1:
            errors.append("iteration_count missing or invalid")
        elif iteration > 3:
            errors.append("iteration_count exceeded three; change direction")
    return errors


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", help="JSON manifest with SHA256 of evidence")
    parser.add_argument("--release", action="store_true", help="also enforce actual creative, rights and founder acceptance")
    args = parser.parse_args()
    errors = check(args.manifest, args.release)
    if errors:
        print("SDA HOLD: " + str(len(errors)) + " unmet evidence condition(s)")
        for error in errors:
            print("  - " + error)
        return 2
    print("SDA EVIDENCE PASS (" + ("release" if args.release else "technical") + "); human review records remain essential")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
