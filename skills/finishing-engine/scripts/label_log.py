#!/usr/bin/env python3
"""Append-only, local-only log of Finishing Engine training rows.

  label_log.py add < row.json        validate one row, assign its split, append it
  label_log.py stats                 rows per question and answer; pairs under 15
  label_log.py --self-test

Rows go to ~/.unite-group/finishing-engine/labels.jsonl, or the path in env
FINISHING_ENGINE_LABELS. Founder rule 17/12/2026: the file stays on Phill's
server; every row is already redacted (pii_redacted true, storage "local").
Existing lines are never rewritten; a correction is a new row whose
`supersedes` names the example_id it replaces. The split is derived from a hash
of inspection_id, so every row of one job lands in the same split.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

REFS = Path(__file__).resolve().parent.parent / "references"
MIN_PER_PAIR = 15
VERDICT_SOURCES = {"human_review", "standards_rule", "record_cross_check"}


def labels_path() -> Path:
    env = os.environ.get("FINISHING_ENGINE_LABELS")
    return Path(env).expanduser() if env else Path.home() / ".unite-group" / "finishing-engine" / "labels.jsonl"


def load_bank() -> dict[str, dict]:
    bank = json.loads((REFS / "question-bank-v0.json").read_text())
    return {q["id"]: q for q in bank}


def load_required() -> list[str]:
    return json.loads((REFS / "label-schema-v0.json").read_text())["required"]


def split_for(inspection_id: str) -> str:
    bucket = int(hashlib.sha256(inspection_id.encode()).hexdigest(), 16) % 100
    return "train" if bucket < 70 else "validation" if bucket < 85 else "test"


def validate(row: dict, bank: dict[str, dict], required: list[str], existing_ids: set[str]) -> list[str]:
    errs = [f"missing {k}" for k in required if k not in row]
    if row.get("pii_redacted") is not True:
        errs.append("pii_redacted must be true: redact the input first (redact.py)")
    if row.get("storage") != "local":
        errs.append('storage must be "local": training data never leaves this server')
    q = bank.get(row.get("question_id"))
    if q is None:
        errs.append(f"unknown question_id {row.get('question_id')!r}")
    options = set(q["options"]) if q else set()
    answer = (row.get("model_answer") or {}).get("answer")
    if q and answer is not None and answer not in options:
        errs.append(f"model answer {answer!r} is not an option of {q['id']}")
    verdict = row.get("verdict") or {}
    if q and verdict.get("answer") not in options:
        errs.append(f"verdict answer {verdict.get('answer')!r} is not an option of {q['id'] if q else '?'}")
    if verdict.get("source") not in VERDICT_SOURCES:
        errs.append(f"verdict.source must be one of {sorted(VERDICT_SOURCES)}")
    inp = row.get("input") or {}
    if not inp.get("inspection_id"):
        errs.append("input.inspection_id is required to assign the split")
    if row.get("example_id") in existing_ids:
        errs.append(f"example_id {row.get('example_id')!r} already logged; add a new row with supersedes instead")
    sup = row.get("supersedes")
    if sup is not None and sup not in existing_ids:
        errs.append(f"supersedes {sup!r} names no logged row")
    return errs


def read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def add(row: dict, path: Path) -> list[str]:
    rows = read_rows(path)
    errs = validate(row, load_bank(), load_required(), {r["example_id"] for r in rows})
    if errs:
        return errs
    row = dict(row)
    row.setdefault("provenance", {})
    row["provenance"] = dict(row["provenance"], split=split_for(row["input"]["inspection_id"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:  # append only; never rewrite
        fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    return []


def stats(path: Path) -> dict:
    rows = read_rows(path)
    superseded = {r["supersedes"] for r in rows if r.get("supersedes")}
    live = [r for r in rows if r["example_id"] not in superseded]
    pairs: Counter = Counter((r["question_id"], r["verdict"]["answer"]) for r in live)
    per_q: dict[str, dict] = defaultdict(dict)
    for (qid, ans), n in sorted(pairs.items()):
        per_q[qid][ans] = n
    bank = load_bank()
    short = [
        {"question_id": qid, "answer": opt, "rows": pairs.get((qid, opt), 0)}
        for qid in sorted(per_q)
        for opt in bank[qid]["options"]
        if pairs.get((qid, opt), 0) < MIN_PER_PAIR
    ]
    return {"rows": len(rows), "live_rows": len(live), "questions_with_rows": len(per_q),
            "per_question": per_q, f"pairs_under_{MIN_PER_PAIR}": short,
            "splits": dict(Counter(r["provenance"]["split"] for r in live))}


def _fixture(example_id: str, inspection_id: str, **over) -> dict:
    row = {
        "example_id": example_id,
        "question_id": "PHO-01",
        "question_bank_version": "v0",
        "input": {"surface": "meter_photo", "ref": "local://fixture/0001.jpg", "inspection_id": inspection_id},
        "model_answer": {"model": "typesafe-ai/jev-1.16.0", "answer": "yes", "probabilities": {"yes": 0.9, "no": 0.1}},
        "verdict": {"answer": "yes", "source": "human_review"},
        "labeller": "fixture",
        "labelled_at": "2026-12-17T00:00:00Z",
        "provenance": {"app": "fixture"},
        "pii_redacted": True,
        "storage": "local",
    }
    row.update(over)
    return row


def self_test() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "labels.jsonl"
        if add(_fixture("ex-1", "insp-A"), path):
            print("SELF-TEST FAILED: a valid row was refused")
            return 1
        refusals = {
            "unredacted": _fixture("ex-2", "insp-A", pii_redacted=False),
            "cloud storage": _fixture("ex-3", "insp-A", storage="cloud"),
            "unknown question": _fixture("ex-4", "insp-A", question_id="NOPE-99"),
            "answer not an option": _fixture("ex-5", "insp-A", verdict={"answer": "maybe", "source": "human_review"}),
            "duplicate id": _fixture("ex-1", "insp-A"),
            "dangling supersedes": _fixture("ex-6", "insp-A", supersedes="ex-404"),
        }
        for name, row in refusals.items():
            if not add(row, path):
                print(f"SELF-TEST FAILED: {name} row was accepted")
                return 1
        before = path.read_text()
        if add(_fixture("ex-7", "insp-A", supersedes="ex-1", verdict={"answer": "no", "source": "human_review"}), path):
            print("SELF-TEST FAILED: a valid correction was refused")
            return 1
        if not path.read_text().startswith(before):
            print("SELF-TEST FAILED: an existing line was rewritten")
            return 1
        rows = read_rows(path)
        if len({r["provenance"]["split"] for r in rows}) != 1:
            print("SELF-TEST FAILED: one job spans splits")
            return 1
        s = stats(path)
        if s["live_rows"] != 1 or not s[f"pairs_under_{MIN_PER_PAIR}"]:
            print(f"SELF-TEST FAILED: stats wrong {s}")
            return 1
    print(f"self-test ok: valid row and correction appended, {len(refusals)} bad rows refused, one split per job")
    return 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    path = labels_path()
    if argv[:1] == ["add"]:
        errs = add(json.load(sys.stdin), path)
        for e in errs:
            print(f"REFUSED {e}", file=sys.stderr)
        return 1 if errs else 0
    if argv[:1] == ["stats"]:
        print(json.dumps(stats(path), indent=2))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
