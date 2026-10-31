#!/usr/bin/env python3
"""Close review cards that a newer review round of the same stream has replaced (stdlib only, python 3.9 ok).

Why: each exact-SHA review round adds a card (worktree rv-<stream>-<sha>) and parks it in `review`
for a consumer who never closes it. On 01/11/2026 the board held 76 `review` cards; 19 were older
rounds whose evidence a later head had already made stale. Nobody's job, so they never left.

Rule: cards are grouped by the rv-<stream> worktree named in claimed_by or note. Within a stream the
newest card (by updated, else created) stands; every OLDER card still in `review` becomes `done`
with superseded_by pointing at the newest. A stream whose timestamps cannot all be parsed is left
alone (unknown is not stale). Cards with no rv- stream are never touched.

Usage: review_supersede.py [--jobs PATH] [--apply]   (default is a dry run that changes nothing)
"""
import argparse, datetime as dt, json, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jobs_lock  # noqa: E402

DEFAULT_JOBS = "/Volumes/Mini Mini 2T Storage/ops/jobs.json"
STREAM = re.compile(r"\b(rv-[a-z0-9-]+?)-[0-9a-f]{7,40}\b")


def parse_ts(s):
    if not isinstance(s, str) or not s:
        return None
    s = s.strip().replace("Z", "+00:00")
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)  # +1000 -> +10:00
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else None  # naive times cannot be ordered against the rest


def stream_of(job):
    m = STREAM.search(" ".join(str(job.get(k) or "") for k in ("claimed_by", "note")))
    return m.group(1) if m else None


def plan(jobs):
    """Return [(old_id, newest_id)] for review cards superseded within their stream."""
    groups = {}
    for j in jobs:
        s = stream_of(j)
        # A card this sweep already closed has a fresh `updated`; ranking it would make it
        # "newest" next run and close the live round (caught by test_apply_is_idempotent).
        if s and not j.get("superseded_by"):
            groups.setdefault(s, []).append(j)
    out = []
    for cards in groups.values():
        if len(cards) < 2:
            continue
        stamped = [(parse_ts(c.get("updated")) or parse_ts(c.get("created")), c) for c in cards]
        if any(t is None for t, _ in stamped):
            continue
        stamped.sort(key=lambda p: p[0])
        newest = stamped[-1][1]
        out += [(c["id"], newest["id"]) for _, c in stamped[:-1] if c.get("status") == "review"]
    return out


def apply(d, now=None):
    now = now or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    pairs = plan(d.get("jobs", []))
    by_id = {j.get("id"): j for j in d.get("jobs", [])}
    for old, new in pairs:
        j = by_id[old]
        j["status"] = "done"
        j["superseded_by"] = new
        j["updated"] = now
        j["closed_note"] = (f"Superseded by newer review round {new} of the same stream; this "
                            "exact-SHA evidence is stale. Closed by guardian review_supersede.")
    return pairs


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", default=DEFAULT_JOBS)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    if not a.apply:
        with open(a.jobs) as f:
            pairs = plan(json.load(f).get("jobs", []))
    else:
        pairs = []
        jobs_lock.update_jobs(a.jobs, lambda d: bool(pairs.extend(apply(d)) or pairs))
    for old, new in pairs:
        print(f"{'closed' if a.apply else 'would close'} {old} -> superseded_by {new}")
    print(f"{len(pairs)} superseded review card(s){'' if a.apply else ' (dry run)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
