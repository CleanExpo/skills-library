#!/usr/bin/env python3
"""Seed the conveyor queue with the CARSI branches in flight on 19/10/2026 (brief-conveyor.md §7).

Refuses to overwrite an existing queue. Brief templates are copied out of /tmp into the state
directory so they survive a reboot. Prior review state is read from the coordinator's real
reports, so the conveyor never re-buys a review that already happened for the same head.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conveyor as C  # noqa: E402

D = Path("/tmp/carsi-discover")
CR = "/Users/phillmcgurk/.gui-cloudroom/plugins/environment-git-worktree/host-data/worktrees"
WT = "/Users/phillmcgurk/CARSI/.claude/worktrees"
MAIN = "989d8491e7de7ae10fc24434240688962492c8d9"


def template(name):
    src = D / name
    if not src.is_file():
        return None
    dst = C.STATE / "templates" / name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        shutil.copy2(src, dst)
    return str(dst)


def prior(report, round_no, stage_if_fail="fixing", stage_if_pass="gating"):
    """Fields describing the last coordinator review, read from the real report."""
    p = D / report
    if not p.is_file():
        return {}
    r = json.loads(p.read_text())
    keep = C.STATE / "reviews" / report
    keep.parent.mkdir(parents=True, exist_ok=True)
    if not keep.exists():
        shutil.copy2(p, keep)
    out = {"round": round_no, "reviewed_head": r.get("head_sha"), "head": r.get("head_sha"),
           "base": r.get("base_sha"), "last_report": str(keep)}
    if r.get("verdict") == "FAIL":
        out["findings"] = [{k: f.get(k) for k in ("severity", "title", "id", "file", "line", "reproduction", "suggested_fix")}
                           for f in r.get("blocking_findings") or []]
        out["stage"] = stage_if_fail
    else:
        out["stage"] = stage_if_pass
    return out


def items():
    N = C.new_item
    return [
        N("fix/industry-faq-licence-v2", f"{WT}/industry-faq-licence-v2", "thr_pwknt5tutq",
          brief_template=template("brief-industry-r8.md"),
          review_paths=[":(exclude)docs/compliance/licence-inventory.csv", ":(exclude)docs/compliance/licence-inventory.md"],
          notes="Review paths exclude docs/compliance/licence-inventory.csv and .md.",
          **prior("review-industry-r8-or.json", 8)),
        N("feat/seo-app-ready-v2", f"{WT}/seo-app-ready-v2", None, after="fix/industry-faq-licence-v2",
          brief_template=template("brief-seo-r8.md"),
          notes="After industry merges. Owner thread not named in the brief: messages go to the coordinator until set.",
          **prior("review-seo-r7.json", 7, stage_if_fail="waiting-builder")),
        N("fix/ccw-venues-event-markup", f"{CR}/thr_3b6tbzdu5r-1/CARSI", "thr_3b6tbzdu5r",
          brief_template=template("brief-ccw-r3.md"), **prior("review-ccw-r3-or.json", 3)),
        N("feat/review-request-email-v2", f"{WT}/review-request-email-v2", "thr_t6v5vkfjsd",
          brief_template=template("brief-email-v2-r3.md"), holds=["founder-signoff:copy"],
          notes="The email send switch stays OFF (admin-audited switch, off by default). pg lock failure being fixed by the builder.",
          gate_blocked_streak=1,
          **dict(prior("review-email-v2-r3b-or.json", 3), stage="fixing",
                 waiting_on="builder: pg lock failure (release gate BLOCKED)")),
        N("fix/lms-admin-db-role-only", f"{CR}/thr_55s2prqnib-1/CARSI", "thr_55s2prqnib",
          brief_template=template("brief-admin-r2.md"), holds=["prod-lockout-check"],
          notes="Gate passed and GitHub CI green at 26be1922 (coordinator, 19/10/2026). The lockout check must pass on "
                "production before this PR opens: opening it merges it.",
          **dict(prior("review-admin-r2-or.json", 2), stage="ready-to-open",
                 ci={"head": "26be1922b2024ac6a9e3026eb59c2a66085b2db8", "note": "green per coordinator"})),
        N("feat/ecosystem-coming-soon", f"{CR}/thr_jqusqags4e-1/CARSI", "thr_jqusqags4e",
          holds=["founder-signoff:copy"]),
        N("feat/designations-live-v2", f"{WT}/designations-live-v2", "thr_yvrdnq4czu",
          after="fix/industry-faq-licence-v2", brief_template=template("brief-designations-r13.md"),
          notes="After industry merges; it must then rebase onto main and is re-reviewed on the new base.",
          **dict(prior("review-designations-r13-or.json", 13), stage="waiting-builder")),
        N("fix/socials-connected-gamification-licence", f"{CR}/thr_zw78w4ngcc-1/CARSI", "thr_zw78w4ngcc"),
    ]


def main():
    C.STATE.mkdir(parents=True, exist_ok=True)
    if (C.STATE / "queue.json").exists():
        print(f"queue exists at {C.STATE / 'queue.json'}; not overwriting")
        return 1
    q = {"items": items(), "meta": {"seeded_from": "brief-conveyor.md", "main_at_seed": MAIN}}
    for it in q["items"]:
        it["stage_since"] = C.utcnow()
    C.save_queue(q)
    print(f"seeded {len(q['items'])} items")
    return 0


if __name__ == "__main__":
    sys.exit(main())
