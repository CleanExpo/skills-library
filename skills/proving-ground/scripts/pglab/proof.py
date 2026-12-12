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

import datetime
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
        try:
            led = json.load(f, object_pairs_hook=_strict)
        except ValueError as e:
            raise LedgerError(f"{path} cannot be read ({e})")
    if not isinstance(led, dict) or led.get("schema") != SCHEMA or not isinstance(led.get("observations"), list):
        raise LedgerError(f"{path} is not a {SCHEMA} ledger")
    if product and led.get("product") not in ("", product):
        raise LedgerError(f"{path} belongs to product {led.get('product')!r}, not {product!r}")
    if "world_sha256" in led and not _text(led["world_sha256"]):
        raise LedgerError(f"{path}: world_sha256 must be text")
    for i, o in enumerate(led["observations"], 1):
        if not isinstance(o, dict):
            raise LedgerError(f"{path}: observation {i} is not an object")
        problem = _inadmissible(o.get("cell"), o.get("result"), o.get("basis"), o.get("at"), o.get("ref"),
                                o.get("run", ""), o.get("commit", ""), o.get("env", ""), o.get("note", ""),
                                o.get("lane", ""), o.get("source", ""), saved=True)
        if problem:
            raise LedgerError(f"{path}: observation {i}: {problem}; the ledger was changed by hand "
                              "or is damaged, so nothing is read from it")
    return led


def save(led, path):
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(led, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- reading untrusted values
# Source files are untrusted JSON of any type. Every value read from one goes through these, so
# a wrong type can never count as evidence, flip a result or crash after the ledger is written.
def _text(x):
    """A non-blank string, stripped; anything else is ''."""
    return x.strip() if isinstance(x, str) and x.strip() else ""


def _items(x):
    """The dict entries of a list; anything else is []."""
    return [d for d in x if isinstance(d, dict)] if isinstance(x, list) else []


def _obj(x):
    return x if isinstance(x, dict) else {}


def _whole(x):
    """A whole number from a source file. True and False are not counts, though Python's bool is
    an int; every count or code read from a record goes through here."""
    return isinstance(x, int) and not isinstance(x, bool)


def _when(x):
    """An ISO 8601 date or date-time as an aware datetime (no zone means UTC), else None."""
    t = _text(x)
    if not t:
        return None
    try:
        d = datetime.datetime.fromisoformat(t[:-1] + "+00:00" if t[-1] in "Zz" else t)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)


_NEVER = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)


def _order(o):
    """Sort key for observations: real time order. A time that does not parse (only possible in
    a ledger written before times were checked) sorts first, so it can never be the latest."""
    return _when(o.get("at")) or _NEVER


def _inadmissible(cell, result, basis, at, ref, run, commit, env, note, lane, source, saved=False):
    """The one rule for what an observation must hold, used when one is added and when a saved
    ledger is read back, so an edited ledger can never hold what add() would refuse."""
    if not isinstance(result, str) or result not in RESULTS:
        return f"result {result!r} is not one of {RESULTS}"
    if not isinstance(basis, str) or basis not in BASES:
        return f"basis {basis!r} is not one of {BASES}"
    if not all(isinstance(x, str) for x in (run, commit, env, lane, source)):
        return "run, commit, env, lane and source must be text"
    if basis == "run" and not (run and commit):
        return ("a run observation needs a run id and the commit it ran against; "
                "evidence that cannot be tied to a commit proves no release")
    if not _when(at) or not _text(ref):
        return ("an observation needs a time (at, an ISO 8601 date or date-time) and a "
                "reference (ref) to its evidence")
    if not _text(cell) or not isinstance(note, str):
        return "an observation needs a cell name, and its note must be text"
    if basis == "run" and not source and not saved:
        return "a run observation needs its source record (a line or a try in the evidence file)"
    return ""


def add(led, cell, result, basis, at, ref, run="", commit="", env="", note="", lane="", extra=None,
        source=""):
    """Append one observation. Returns False when this exact source record is already there.

    The single admission point for evidence. Every observation names the record it came from:
    `ref` is the evidence file (with its sha256) and `source` the record inside it (a line, a
    test try). Only a second reading of the same record is merged; two different records are
    always two observations, whatever their time or result, so a failure can never be folded
    into a pass. A run observation must name its source record.
    """
    problem = _inadmissible(cell, result, basis, at, ref, run, commit, env, note, lane, source)
    if problem:
        raise LedgerError(problem)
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
        if (o.get("commit", ""), o.get("env", "")) != (commit, env):
            raise LedgerError(f"{ref} {source}: already recorded for commit {o.get('commit') or '-'} "
                              f"({o.get('env') or '-'}); one evidence file proves one commit")
        if (o["at"], o["result"]) != (at, result):
            raise LedgerError(f"{ref} {source}: the same record was read with a different result or time")
        return False
    led["observations"].append(obs)
    return True


def latest_commit(led):
    """The commit of the most recent run observation, or '' when there is none."""
    runs = [o for o in led["observations"] if o["basis"] == "run"]
    return max(runs, key=_order)["commit"] if runs else ""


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
        obs.sort(key=_order)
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
def ingest_records(led, records, default_ref="", world=None):
    """Add observations transcribed from a document. They can never count as proven.

    All or nothing: every record is checked before any is added, so one bad record leaves the
    ledger as it was.
    """
    if not isinstance(records, list):
        raise LedgerError("a records file must be a list of records")
    rows, bad = [], []
    for n, r in enumerate(records, 1):
        r = r if isinstance(r, dict) else None
        cell = _text(r.get("cell")) if r else ""
        why = ("not an object" if r is None else
               "no cell" if not cell else
               f"cell {cell!r} is not on the map" if world is not None and cell not in world.cells else
               f"result {r.get('result')!r} is not one of {RESULTS}" if r.get("result") not in RESULTS else
               "no usable time (an ISO 8601 date or date-time)" if not _when(r.get("at")) else "")
        if why:
            bad.append(f"record {n}: {why}")
            continue
        rows.append((n, cell, r))
    if bad:
        raise LedgerError("nothing recorded; " + "; ".join(bad[:5]))
    added = 0
    if world is not None:
        same_map(led, world)
    for n, cell, r in rows:
        added += add(led, cell, r["result"], "document", r["at"], _text(r.get("ref")) or default_ref,
                     note=_text(r.get("note")), env=_text(r.get("env")), lane=_text(r.get("lane")),
                     source=_text(r.get("source")) or f"record {n}")
    return added


# ---------------------------------------------------------------- ingest: walkthrough
def _http_status(x):
    return _whole(x) and 100 <= x <= 599


def _usable(entries):
    return [d for d in _items(entries) if _text(d.get("url"))]


def exercised(rec):
    """Did the step reach the network? A screenshot alone is not proof that it ran.

    Mirrors the rule in RestoreAssist's e2e/walkthrough/verify.mjs: a step was exercised only
    if it carries an HTTP status, a recorded response or request, or a positive `observed`.
    """
    return (_http_status(rec.get("status")) or bool(_usable(rec.get("badResponses")))
            or bool(_usable(rec.get("requests")))
            or (_whole(rec.get("observed")) and rec["observed"] > 0))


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
    steps, problems, run_ids, unsafe = [], [], set(), []
    for n, line in enumerate(blob.decode("utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line, object_pairs_hook=_strict)
        except ValueError:
            problems.append(f"line {n}: not JSON")
            unsafe.append(n)    # cannot tell what it recorded, so it could be a failure
            continue
        outcome = rec.get("outcome") if isinstance(rec, dict) else None
        if isinstance(rec, dict) and _text(rec.get("step")):
            rec["step"] = _text(rec["step"])
        if not isinstance(rec, dict) or not _text(rec.get("step")) or not isinstance(outcome, str) \
                or outcome not in outcomes:
            problems.append(f"line {n}: missing step or unknown outcome {outcome!r}"
                            if isinstance(rec, dict) else f"line {n}: not an object")
            unsafe.append(n)    # cannot tell what it recorded, so it could be a failure
            continue
        why = ("a cell that is not a name" if rec.get("cell") not in (None, "") and not _text(rec.get("cell")) else
               "no runId, so it cannot be tied to a run" if not _text(rec.get("runId")) else
               "no usable time (an ISO 8601 date-time)" if not _when(rec.get("at")) else "")
        if why:
            problems.append(f"line {n} ({rec['step']}): {why}")
            if outcomes[outcome] != "pass":
                unsafe.append(n)    # dropping a failure or a gap would overstate the run
            continue
        run_ids.add(_text(rec["runId"]))
        result = outcomes[rec["outcome"]]
        note = str(rec.get("note") or "")
        if result in ("pass", "fail", "gap") and not exercised(rec):
            # A step that reached no network ran nothing, so it measured nothing either way
            # (RestoreAssist e2e/walkthrough/verify.mjs uses the same rule).
            result, note = "unmeasured", ("recorded as " + rec["outcome"] + " but the step reached no network, "
                                          "so nothing was measured. " + note)
        steps.append({
            "line": n, "key": rec["step"], "cell": _text(rec.get("cell")), "title": _text(rec.get("title")) or rec["step"],
            "outcome": rec["outcome"], "result": result, "note": note[:500], "at": rec["at"],
            "ms": rec.get("ms") if isinstance(rec.get("ms"), (int, float)) else None,
            "url": rec.get("pageUrl") if isinstance(rec.get("pageUrl"), str) else "",
            "frame": _safe_frame(run_dir, rec.get("screenshot")),
            "console_errors": [str(x)[:300] for x in (rec.get("consoleErrors") if isinstance(rec.get("consoleErrors"), list) else [])][:5],
            "bad_responses": [{"status": d.get("status"), "method": d.get("method"), "url": d["url"][:300]}
                              for d in _usable(rec.get("badResponses"))][:5],
            "persona": _text(rec.get("persona")),
        })
    if unsafe:
        raise LedgerError(f"results.jsonl has {len(unsafe)} line(s) that could record a failure but "
                          f"cannot be read (lines {', '.join(map(str, unsafe[:10]))}); nothing ingested. "
                          + "; ".join(problems[:5]))
    if len(run_ids) > 1:
        raise LedgerError(f"results.jsonl mixes {len(run_ids)} runs ({', '.join(sorted(run_ids))}); "
                          "one file proves one run")
    return steps, problems, hashlib.sha256(blob).hexdigest(), (run_ids.pop() if run_ids else "")


def _strict(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"the name {k!r} appears twice in one object")
        out[k] = v
    return out


def same_map(led, world):
    """One ledger, one version of the map: results recorded under one map must not be read
    under another, where a renamed or reused cell would give them a different meaning."""
    sha = getattr(world, "sha256", "")
    if not sha:
        return
    held = led.get("world_sha256")
    if held and held != sha:
        raise LedgerError("this ledger was built on another version of the map (sha256 "
                          f"{held[:12]} vs {sha[:12]}); start a new --state folder for the changed map")
    led["world_sha256"] = sha


def cell_index(world):
    """Evidence key -> cell. An option may list keys under `keys`; `<state>/ok` is implied."""
    index = {}
    raw_states = world.raw["states"]
    for sid, st in raw_states.items():
        for oid, o in st.get("options", {}).items():
            for k in o.get("keys", []):
                if index.get(k, f"{sid}/{oid}") != f"{sid}/{oid}":
                    raise LedgerError(f"evidence key {k!r} is listed by both {index[k]} and {sid}/{oid}; "
                                      "one key, one cell")
                index[k] = f"{sid}/{oid}"
    return index


def resolve_cell(world, index, key, explicit=""):
    if explicit:
        return explicit if explicit in world.cells else ""
    if key in index:
        return index[key]
    guess = f"{key}/ok"
    return guess if guess in world.cells else ""


def reconcile_runs(led, runs):
    """Check the saved run list against the ledger, the only record of what was taken in.

    A run is trusted only if the ledger holds observations from that run and evidence file
    (same id, same sha256). A step keeps `admitted` only if the ledger holds an observation of
    that run on that cell and commit. Everything else is refused, and an untrusted run loses its
    folder, so no frame is read from a place the ledger never saw. Raises LedgerError if the run
    list is not in the expected shape.
    """
    if not isinstance(runs, list):
        raise LedgerError("runs.json is not a list of runs")
    by_run = {}
    for o in led["observations"]:
        if o.get("run"):
            by_run.setdefault(o["run"], []).append(o)
    out = []
    for i, r in enumerate(runs, 1):
        if not isinstance(r, dict) or not _text(r.get("id")) or not isinstance(r.get("steps"), list) \
                or not all(isinstance(st, dict) for st in r["steps"]) \
                or not all(isinstance(r.get(k, ""), str) for k in ("source", "sha256", "commit")) \
                or not all(isinstance(r.get(k), str) for k in ("kind", "lane", "env")) \
                or not isinstance(r.get("unmapped"), list) \
                or not all(isinstance(st.get(k), str) for st in r["steps"]
                           for k in ("cell", "key", "title", "outcome", "result", "at", "frame")):
            raise LedgerError(f"runs.json entry {i} is not a run record")
        r = json.loads(json.dumps(r))
        src, digest = r.get("source", ""), r.get("sha256", "")
        refs = {f"{src} sha256:{digest}", f"{os.path.join(src, 'results.jsonl')} sha256:{digest}"}
        held = [o for o in by_run.get(r["id"], []) if src and digest and o["ref"] in refs]
        if not held:
            r["source"] = ""
        # A saved step is only a copy of what the ledger took in. Every result and time the saved
        # steps claim for a cell, try by try and in order, must be exactly the results and times the
        # ledger holds for that run, cell and commit, and a step's own result must be its last try.
        # Otherwise none of that cell's steps is shown.
        held_by_cell = {}
        for o in held:
            if o.get("commit", "") == r.get("commit", ""):
                held_by_cell.setdefault(o["cell"], []).append((o["result"], o["at"]))
        claimed_by_cell, broken = {}, set()
        for st in r["steps"]:
            if st.get("admitted") is not True:
                continue
            tries = st.get("tries")
            if isinstance(tries, list) and tries:
                if not all(isinstance(tr, dict) for tr in tries) or tries[-1].get("result") != st.get("result"):
                    broken.add(st.get("cell"))
                    continue
                got = [(tr.get("result"), tr.get("at")) for tr in tries]
            else:
                got = [(st.get("result"), st.get("at"))]
            claimed_by_cell.setdefault(st.get("cell"), []).extend(got)
        agree = {c for c, got in claimed_by_cell.items()
                 if c not in broken and got == held_by_cell.get(c, [None])}
        for st in r["steps"]:
            if st.get("admitted") is True and st.get("cell") not in agree:
                st["admitted"] = False
                refuse(st, "the saved run disagrees with the ledger")
        out.append(r)
    return out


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
    clash = [f"line {st['line']} (step {st['key']} means {implied}, cell says {st['cell']})"
             for st in steps if st["cell"]
             for implied in [resolve_cell(world, index, st["key"])] if implied and implied != st["cell"]]
    if clash:
        raise LedgerError(f"{len(clash)} line(s) name one cell and imply another ({', '.join(clash[:5])}); "
                          "nothing ingested")
    same_map(led, world)
    ref = f"{os.path.join(run_dir, 'results.jsonl')} sha256:{digest}"
    lost = [f"line {st['line']} ({st['cell']})" for st in steps
            if st["cell"] and st["cell"] not in world.cells and st["result"] in ("fail", "gap")]
    if lost:
        raise LedgerError(f"{len(lost)} failure(s) or gap(s) name a cell that is not on the map "
                          f"({', '.join(lost[:5])}); fix the cell names, nothing ingested")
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


def _entries(x, bad):
    """The entries of a list that must hold objects. Anything else found where results are kept
    is noted in `bad`, because what it held cannot be known and could be a failure."""
    if x is None:
        return []
    if not isinstance(x, list):
        bad.append(type(x).__name__)
        return []
    out = [d for d in x if isinstance(d, dict)]
    bad.extend(type(d).__name__ for d in x if not isinstance(d, dict))
    return out


def _walk_suites(suites, bad, trail=()):
    for s in _entries(suites, bad):
        here = trail + (_text(s.get("title")),)
        for spec in _entries(s.get("specs"), bad):
            yield here, spec, _text(s.get("file")) or _text(spec.get("file"))
        for item in _walk_suites(s.get("suites"), bad, here):
            yield item


def _try_result(status, expected):
    """One try's result. A test marked expected to fail (test.fail()) that fails is a known gap;
    one that passes is unexpected, so it measures nothing until someone looks at it."""
    if status not in _PW_TRY:
        return "unmeasured"
    if expected in ("", "passed"):
        return _PW_TRY[status]
    if expected == "failed":
        return "gap" if _PW_TRY[status] == "fail" else "unmeasured"
    return "unmeasured"


def read_playwright(report, bad=None):
    """Flatten a Playwright JSON-reporter report into step records, one per test.

    A test names its cell with an annotation {type: "cell", description: "state/option"} or a
    tag "@cell:state/option". Tests that name none come back with cell "". Each try of a test
    is kept in `tries`, so a test that failed and then passed on retry is recorded as both.
    """
    steps = []
    bad = [] if bad is None else bad
    report = _obj(report)
    for _trail, spec, file in _walk_suites(report.get("suites"), bad):
        title = _text(spec.get("title"))
        tags = spec.get("tags") if isinstance(spec.get("tags"), list) else []
        for t in _entries(spec.get("tests"), bad):
            named = [_text(a["description"]) for a in _items(t.get("annotations"))
                     if a.get("type") == "cell" and _text(a.get("description"))]
            # Title words must be written as @cell:<id>; the report's tag list drops the @.
            marks = [w for w in title.split() if w.startswith("@cell:")] + \
                    ["@" + t if t.startswith("cell:") else t for t in tags if isinstance(t, str)]
            named += [m[len("@cell:"):] for m in marks if m.startswith("@cell:") and m[len("@cell:"):]]
            if len(set(named)) > 1:
                bad.append("a test naming " + " and ".join(sorted(set(named))))   # one test, one cell
            cell = named[0] if named else ""
            results = _entries(t.get("results"), bad)
            bad.extend(f"status {r.get('status')!r}" for r in results
                       if not isinstance(r.get("status"), str) or r.get("status") not in _PW_TRY)
            last = results[-1] if results else {}
            frame = ""
            for att in _items(last.get("attachments")):
                if _text(att.get("contentType")).startswith("image/") and _text(att.get("path")):
                    frame = _text(att["path"])
            err = _ANSI.sub("", _text(_obj(last.get("error")).get("message")))
            expected = _text(t.get("expectedStatus"))
            # A try with no start time takes the test's last known start time rather than being
            # dropped: dropping a failed try would leave only the pass.
            fallback = next((_text(r.get("startTime")) for r in reversed(results) if _when(r.get("startTime"))),
                            _text(_obj(report.get("stats")).get("startTime")) if _when(_obj(report.get("stats")).get("startTime")) else "")
            tries = [{"result": _try_result(r.get("status") if isinstance(r.get("status"), str) else "", expected),
                      "at": _text(r.get("startTime")) if _when(r.get("startTime")) else fallback, "n": i}
                     for i, r in enumerate(results)]
            final = tries[-1]["result"] if tries else "unmeasured"
            steps.append({
                "key": f"{file}::{title}", "cell": cell, "title": title,
                "outcome": _text(t.get("status")), "result": final,
                "note": err[:500], "at": tries[-1]["at"] if tries else "",
                "ms": last.get("duration") if _whole(last.get("duration")) else None, "url": "", "frame": frame,
                "console_errors": [], "bad_responses": [], "persona": _text(t.get("projectName")), "tries": tries,
            })
    return steps


def ingest_playwright(led, world, report_path, run_id, commit, env, lane="L3"):
    """Add one Playwright JSON report to the ledger. Returns a run record for the pack."""
    with open(report_path, "rb") as f:
        blob = f.read()
    try:
        report = json.loads(blob, object_pairs_hook=_strict)
    except ValueError as e:
        raise LedgerError(f"{report_path} cannot be read safely ({e}); nothing ingested")
    if not isinstance(report, dict):
        raise LedgerError("a Playwright report must be a JSON object")
    digest = hashlib.sha256(blob).hexdigest()
    ref = f"{report_path} sha256:{digest}"
    bad = []
    steps = read_playwright(report, bad)
    if bad:
        raise LedgerError(f"the report holds {len(bad)} item(s) that cannot be read safely "
                          f"({', '.join(sorted(set(bad))[:5])}); they could record failures, so nothing ingested")
    errors = report.get("errors")
    if errors not in (None, []):
        raise LedgerError("the report lists run errors outside any test (for example a failed setup), so "
                          "tests may be missing from it; nothing ingested")
    stats = report.get("stats") if isinstance(report.get("stats"), dict) else {}
    for word in ("unexpected", "flaky"):
        claimed = stats.get(word, 0)
        seen = sum(1 for st in steps if st["outcome"] == word)
        if claimed is not None and (not _whole(claimed) or claimed > seen):
            raise LedgerError(f"the report's totals say {claimed!r} {word} test(s) but its tests show {seen}; "
                              f"a failure is missing from the tests, so nothing ingested")
    # One rule for every test that would not be counted: it may be left out only when the report
    # itself shows it could not have failed. Anything else refuses the whole report.
    def could_fail(st):
        if any(tr["result"] in ("fail", "gap") for tr in st["tries"]):
            return True
        if st["outcome"]:
            return st["outcome"] not in ("expected", "skipped")
        return not st["tries"]            # no test status and no tries: nothing shows it passed
    left_out = []
    for st in steps:
        named = bool(st["cell"])
        on_map = st["cell"] in world.cells
        countable = on_map and st["tries"] and all(tr["at"] for tr in st["tries"])
        if (named or on_map) and not countable and could_fail(st):
            left_out.append(f"{st['key']} ({st['cell'] if not on_map else 'cannot be counted'})")
        elif countable and st["outcome"] in ("unexpected", "flaky") \
                and not any(tr["result"] in ("fail", "gap", "unmeasured") for tr in st["tries"]):
            left_out.append(f"{st['key']} (test says {st['outcome']}, its tries say pass)")
    if left_out:
        raise LedgerError(f"{len(left_out)} test(s) could record a failure that would not be counted "
                          f"({', '.join(left_out[:5])}); fix the report or the cell names, nothing ingested")
    same_map(led, world)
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
