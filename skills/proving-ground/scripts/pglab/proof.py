"""The proof ledger: what has actually been observed on the real product, cell by cell.

The ledger is an append-only list of observations. A status is always *derived* from it for
one target commit, never stored, so nothing can be marked proven by editing a field.

Two rules do most of the work:
  1. A pass belongs to the commit it was observed on. On any other commit it is `stale`.
  2. A failure stays a failure until a later pass on the target commit disproves it.

Statuses, from strongest to weakest evidence that the cell works:
  proven      every measured result on the target commit passed
  flaky       passes and failures on the target commit, the latest a pass
  stale       passed on an earlier commit, or recorded as passing in a document
  unmeasured  it was tried but the environment could not measure it
  untested    nothing has been observed
  gap         the code is known not to support it yet
  defect      the latest measured result is a failure
"""
from __future__ import annotations

import hashlib
import json
import os
import re

SCHEMA = "proving-ground.proof/1"
RESULTS = ("pass", "fail", "gap", "unmeasured")
BASES = ("run", "document")
STATUSES = ("proven", "flaky", "stale", "unmeasured", "untested", "gap", "defect")
UNKNOWN = ("flaky", "stale", "unmeasured", "untested")     # neither proven nor known broken

# Default vocabulary of the RestoreAssist three-persona walkthrough (e2e/walkthrough/recorder.ts).
# A world may replace it under evidence.outcomes.
WALKTHROUGH_OUTCOMES = {
    "PASS": "pass", "PURCHASED": "pass", "FAIL": "fail", "EXPECTED-BY-CODE": "gap",
    "SIMULATED": "unmeasured", "BYPASS": "unmeasured", "UNMEASURED": "unmeasured",
}


class LedgerError(ValueError):
    pass


def new_ledger(product):
    return {"schema": SCHEMA, "product": product, "observations": []}


def load(path, product=None):
    if not path or not os.path.exists(path):
        return new_ledger(product or "")
    with open(path, encoding="utf-8") as f:
        led = json.load(f)
    if not isinstance(led, dict) or led.get("schema") != SCHEMA or not isinstance(led.get("observations"), list):
        raise LedgerError(f"{path} is not a {SCHEMA} ledger")
    if product and led.get("product") not in ("", product):
        raise LedgerError(f"{path} belongs to product {led.get('product')!r}, not {product!r}")
    return led


def save(led, path):
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(led, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def add(led, cell, result, basis, at, ref, run="", commit="", env="", note="", lane="", extra=None,
        source=""):
    """Append one observation. Returns False when this exact source record is already there.

    The single admission point for evidence. Every observation names the record it came from:
    `ref` is the evidence file (with its sha256) and `source` the record inside it (a line, a
    test try). Only a second reading of the same record is merged; two different records are
    always two observations, whatever their time or result, so a failure can never be folded
    into a pass. A run observation must name its source record.
    """
    if result not in RESULTS:
        raise LedgerError(f"result {result!r} is not one of {RESULTS}")
    if basis not in BASES:
        raise LedgerError(f"basis {basis!r} is not one of {BASES}")
    if basis == "run" and not (run and commit):
        raise LedgerError("a run observation needs a run id and the commit it ran against; "
                          "evidence that cannot be tied to a commit proves no release")
    if not at or not ref:
        raise LedgerError("an observation needs a time (at) and a reference (ref) to its evidence")
    if basis == "run" and not source:
        raise LedgerError("a run observation needs its source record (a line or a try in the evidence file)")
    obs = {"cell": cell, "result": result, "basis": basis, "at": at, "ref": ref, "run": run,
           "commit": commit, "env": env, "note": note[:500], "lane": lane, "source": source}
    if extra:
        obs.update(extra)
    for o in led["observations"]:
        if (o["cell"], o["basis"], o.get("run", ""), o["ref"]) != (cell, basis, run, ref):
            continue
        if not o.get("source"):
            # Written before records carried a source: merge only an exact repeat, so re-reading
            # an old evidence file does not count it twice. Same time and result, so no result
            # is ever lost by this merge.
            if (o["at"], o["result"]) == (at, result):
                return False
            continue
        if o["source"] != source:
            continue
        if (o["at"], o["result"]) != (at, result):
            raise LedgerError(f"{ref} {source}: the same record was read with a different result or time")
        return False
    led["observations"].append(obs)
    return True


def latest_commit(led):
    """The commit of the most recent run observation, or '' when there is none."""
    runs = [o for o in led["observations"] if o["basis"] == "run"]
    return max(runs, key=lambda o: o["at"])["commit"] if runs else ""


def statuses(led, commit=None):
    """Derive {cell: {status, passes, fails, last, env, commit, refs, note}} for one commit.

    commit=None means the commit of the most recent run observation. Runs on the target commit
    are judged on their own. Where there are none, history decides: an old failure or gap still
    stands, and an old pass is only `stale`.
    """
    target = commit if commit else latest_commit(led)
    by_cell = {}
    for o in led["observations"]:
        by_cell.setdefault(o["cell"], []).append(o)
    out = {}
    for cell, obs in by_cell.items():
        obs.sort(key=lambda o: o["at"])
        decisive = [o for o in obs if o["result"] != "unmeasured"]
        fresh = [o for o in decisive if o["basis"] == "run" and target and o["commit"] == target]
        counted = fresh if fresh else decisive      # judge the target commit on its own runs
        last = counted[-1] if counted else obs[-1]
        passes = sum(o["result"] == "pass" for o in counted)
        fails = sum(o["result"] == "fail" for o in counted)
        if not counted:
            status = "unmeasured"
        elif last["result"] == "fail":
            status = "defect"
        elif last["result"] == "gap":
            status = "gap"
        elif not fresh:
            status = "stale"            # the latest pass is not a run on the target commit
        elif fails:
            status = "flaky"
        else:
            status = "proven"
        out[cell] = {
            "status": status, "passes": passes, "fails": fails, "last": last["at"],
            "env": last.get("env", ""), "commit": last.get("commit", ""),
            "basis": last["basis"], "fresh": bool(fresh),
            "refs": [o["ref"] for o in obs[-3:]], "note": last.get("note", ""),
        }
    return out


def status_of(table, cell):
    return table.get(cell, {}).get("status", "untested")


# ---------------------------------------------------------------- ingest: documents
def ingest_records(led, records, default_ref=""):
    """Add observations transcribed from a document. They can never count as proven."""
    added = 0
    for n, r in enumerate(records, 1):
        added += add(led, r["cell"], r["result"], "document", r["at"], r.get("ref", default_ref),
                     note=r.get("note", ""), env=r.get("env", ""), lane=r.get("lane", ""),
                     source=str(r.get("source") or f"record {n}"))
    return added


# ---------------------------------------------------------------- ingest: walkthrough
def _http_status(x):
    return isinstance(x, int) and not isinstance(x, bool) and 100 <= x <= 599


def _usable(entries):
    return [d for d in entries or [] if isinstance(d, dict) and isinstance(d.get("url"), str) and d["url"]]


def exercised(rec):
    """Did the step reach the network? A screenshot alone is not proof that it ran.

    Mirrors the rule in RestoreAssist's e2e/walkthrough/verify.mjs: a step was exercised only
    if it carries an HTTP status, a recorded response or request, or a positive `observed`.
    """
    return (_http_status(rec.get("status")) or bool(_usable(rec.get("badResponses")))
            or bool(_usable(rec.get("requests")))
            or (isinstance(rec.get("observed"), int) and rec["observed"] > 0))


def _safe_frame(run_dir, rel):
    """A screenshot path is used only if it resolves inside the run folder and exists."""
    if not isinstance(rel, str) or not rel or os.path.isabs(rel):
        return ""
    root = os.path.realpath(run_dir)
    full = os.path.realpath(os.path.join(root, rel))
    return rel if full.startswith(root + os.sep) and os.path.isfile(full) else ""


def read_walkthrough(run_dir, outcomes=None):
    """Read <run_dir>/results.jsonl. Returns (steps, problems, sha256 of the file, run id).

    Every line must carry the same runId: one file proves one run.
    """
    outcomes = outcomes or WALKTHROUGH_OUTCOMES
    path = os.path.join(run_dir, "results.jsonl")
    with open(path, "rb") as f:
        blob = f.read()
    steps, problems, run_ids = [], [], set()
    for n, line in enumerate(blob.decode("utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            problems.append(f"line {n}: not JSON")
            continue
        if not isinstance(rec, dict) or not isinstance(rec.get("step"), str) or rec.get("outcome") not in outcomes:
            problems.append(f"line {n}: missing step or unknown outcome {rec.get('outcome')!r}"
                            if isinstance(rec, dict) else f"line {n}: not an object")
            continue
        if not isinstance(rec.get("runId"), str) or not rec["runId"]:
            problems.append(f"line {n} ({rec['step']}): no runId, so it cannot be tied to a run")
            continue
        if not isinstance(rec.get("at"), str) or not rec["at"]:
            problems.append(f"line {n} ({rec['step']}): no time")
            continue
        run_ids.add(rec["runId"])
        result = outcomes[rec["outcome"]]
        note = str(rec.get("note") or "")
        if result in ("pass", "fail", "gap") and not exercised(rec):
            result, note = "unmeasured", ("recorded as " + rec["outcome"] + " but the step reached no network, "
                                          "so nothing was measured. " + note)
        steps.append({
            "line": n, "key": rec["step"], "cell": rec.get("cell", ""), "title": str(rec.get("title") or rec["step"]),
            "outcome": rec["outcome"], "result": result, "note": note[:500], "at": rec["at"],
            "ms": rec.get("ms") if isinstance(rec.get("ms"), (int, float)) else None,
            "url": rec.get("pageUrl") if isinstance(rec.get("pageUrl"), str) else "",
            "frame": _safe_frame(run_dir, rec.get("screenshot")),
            "console_errors": [str(x)[:300] for x in (rec.get("consoleErrors") or [])][:5],
            "bad_responses": [{"status": d.get("status"), "method": d.get("method"), "url": d["url"][:300]}
                              for d in _usable(rec.get("badResponses"))][:5],
            "persona": rec.get("persona", ""),
        })
    if len(run_ids) > 1:
        raise LedgerError(f"results.jsonl mixes {len(run_ids)} runs ({', '.join(sorted(run_ids))}); "
                          "one file proves one run")
    return steps, problems, hashlib.sha256(blob).hexdigest(), (run_ids.pop() if run_ids else "")


def cell_index(world):
    """Evidence key -> cell. An option may list keys under `keys`; `<state>/ok` is implied."""
    index = {}
    raw_states = world.raw["states"]
    for sid, st in raw_states.items():
        for oid, o in st.get("options", {}).items():
            for k in o.get("keys", []):
                index[k] = f"{sid}/{oid}"
    return index


def resolve_cell(world, index, key, explicit=""):
    if explicit:
        return explicit if explicit in world.cells else ""
    if key in index:
        return index[key]
    guess = f"{key}/ok"
    return guess if guess in world.cells else ""


def refuse(st, reason):
    """The one place a step the ledger did not take in is recorded. Its result becomes
    unmeasured, so every reader (labels, chips, ticks, counts, events) shows what the ledger
    holds rather than what the source file claimed; the claim is kept in `claimed`."""
    st["admitted"] = False
    st["claimed"] = st.get("result", "")
    st["result"] = "unmeasured"
    st["refused"] = reason
    st["note"] = f"not counted: {reason}" + (f"; {st['note']}" if st.get("note") else "")


def ingest_walkthrough(led, world, run_dir, commit, env, lane="L3"):
    """Add one walkthrough run to the ledger. Returns a run record for the pack."""
    outcomes = world.raw.get("evidence", {}).get("outcomes")
    steps, problems, digest, run_id = read_walkthrough(run_dir, outcomes)
    if not run_id:
        raise LedgerError("no usable record in results.jsonl; nothing ingested")
    index = cell_index(world)
    ref = f"{os.path.join(run_dir, 'results.jsonl')} sha256:{digest}"
    added, unmapped = 0, []
    for st in steps:
        cell = resolve_cell(world, index, st["key"], st["cell"])
        st["cell"] = cell
        if not cell:
            unmapped.append(st["key"])
            refuse(st, "no matching cell in the world")
            continue
        st["admitted"] = True
        added += add(led, cell, st["result"], "run", st["at"], ref, run=run_id, commit=commit, env=env,
                     note=st["note"], lane=lane, source=f"line {st['line']}")
    return {"id": run_id, "kind": "walkthrough", "lane": lane, "commit": commit, "env": env,
            "source": run_dir, "sha256": digest, "steps": steps, "added": added,
            "unmapped": unmapped, "problems": problems}


# ---------------------------------------------------------------- ingest: Playwright JSON
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")   # terminal colour codes in Playwright messages
_PW_TRY = {"passed": "pass", "failed": "fail", "timedOut": "fail", "interrupted": "unmeasured",
           "skipped": "unmeasured"}


def _walk_suites(suites, trail=()):
    for s in suites or []:
        here = trail + ((s.get("title") or ""),)
        for spec in s.get("specs", []) or []:
            yield here, spec, s.get("file") or spec.get("file") or ""
        for item in _walk_suites(s.get("suites"), here):
            yield item


def read_playwright(report):
    """Flatten a Playwright JSON-reporter report into step records, one per test.

    A test names its cell with an annotation {type: "cell", description: "state/option"} or a
    tag "@cell:state/option". Tests that name none come back with cell "". Each try of a test
    is kept in `tries`, so a test that failed and then passed on retry is recorded as both.
    """
    steps = []
    for _trail, spec, file in _walk_suites(report.get("suites")):
        title = spec.get("title", "")
        words = title.split() + [str(t) for t in (spec.get("tags") or [])]
        for t in spec.get("tests", []) or []:
            cell = ""
            for a in t.get("annotations", []) or []:
                if a.get("type") == "cell" and isinstance(a.get("description"), str):
                    cell = a["description"].strip()
            for word in words:
                word = word.lstrip("@")
                if not cell and word.startswith("cell:"):
                    cell = word[len("cell:"):]
            results = t.get("results", []) or []
            last = results[-1] if results else {}
            frame = ""
            for att in last.get("attachments", []) or []:
                if str(att.get("contentType", "")).startswith("image/") and att.get("path"):
                    frame = att["path"]
            err = _ANSI.sub("", (last.get("error") or {}).get("message") or "")
            # A try with no start time takes the test's last known start time rather than being
            # dropped: dropping a failed try would leave only the pass.
            fallback = next((r.get("startTime") for r in reversed(results) if r.get("startTime")),
                            report.get("stats", {}).get("startTime") or "")
            tries = [{"result": _PW_TRY.get(r.get("status"), "unmeasured"),
                      "at": r.get("startTime") or fallback, "n": i} for i, r in enumerate(results)]
            final = tries[-1]["result"] if tries else "unmeasured"
            steps.append({
                "key": f"{file}::{title}", "cell": cell, "title": title,
                "outcome": t.get("status", ""), "result": final,
                "note": str(err)[:500], "at": last.get("startTime") or "",
                "ms": last.get("duration"), "url": "", "frame": frame, "console_errors": [],
                "bad_responses": [], "persona": t.get("projectName", ""), "tries": tries,
            })
    return steps


def ingest_playwright(led, world, report_path, run_id, commit, env, lane="L3"):
    """Add one Playwright JSON report to the ledger. Returns a run record for the pack."""
    with open(report_path, "rb") as f:
        blob = f.read()
    report = json.loads(blob)
    digest = hashlib.sha256(blob).hexdigest()
    ref = f"{report_path} sha256:{digest}"
    steps = read_playwright(report)
    added, unmapped, problems = 0, [], []
    for t_index, st in enumerate(steps):
        if not st["cell"] or st["cell"] not in world.cells:
            unmapped.append(st["key"])
            st["cell"] = ""
            refuse(st, "no matching cell in the world")
            continue
        if not st["tries"]:
            refuse(st, "the test has no tries")
            continue
        if any(not tr["at"] for tr in st["tries"]):
            # No time anywhere: none of this test's tries is counted, so a pass never stands alone.
            problems.append(f"{st['key']}: a try has no start time; none of its tries counted")
            refuse(st, "a try has no start time")
            continue
        for tr in st["tries"]:
            added += add(led, st["cell"], tr["result"], "run", tr["at"], ref, run=run_id,
                         commit=commit, env=env, note=st["note"], lane=lane,
                         source=f"test {t_index} try {tr['n']}")
        st["admitted"] = True
    return {"id": run_id, "kind": "playwright", "lane": lane, "commit": commit, "env": env,
            "source": report_path, "sha256": digest, "steps": steps, "added": added,
            "unmapped": unmapped, "problems": problems}
