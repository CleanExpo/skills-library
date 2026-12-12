#!/usr/bin/env python3
"""Proving Ground lab: the Nexus Simulation Lab engine.

    lab.py validate WORLD                      check a world file
    lab.py cycle WORLD [--commit SHA] ...      statuses -> crowd -> bar -> pack -> console
    lab.py ingest walkthrough RUN_DIR ...      add a persona walkthrough run to the ledger
    lab.py ingest playwright REPORT.json ...   add a Playwright JSON report to the ledger
    lab.py ingest records FILE ...             add results written down in a document
    lab.py journey WORLD --id N                replay one simulated customer, step by step
    lab.py jev-plan WORLD --out DIR ...        write Jev decision cards and a manifest proposal
    lab.py jev-ingest WORLD --plan P --answers A [A ...]
    lab.py calibrate WORLD --observed FILE     score the crowd against real behaviour
    lab.py surfaces --next APP_DIR             list a Next.js app's page routes
    lab.py selftest                            prove the engine works and that its checks can fail

Standard library only. Nothing here calls a model, touches a network or writes outside the
state folder (default ~/.local/state/proving-ground/<product>) and the paths you name.
Exit codes: 0 ok, 1 the thing checked is not ok, 2 usage or unreadable input.
"""
from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from pglab import calibrate as cal  # noqa: E402
from pglab import gates, jevplan, pack, proof, shapes, sim  # noqa: E402
from pglab import world as wm  # noqa: E402

CONSOLE = os.path.join(os.path.dirname(HERE), "assets", "lab-console.html")
SAMPLE = os.path.join(os.path.dirname(HERE), "assets", "sample-world")


def _world(path):
    try:
        return wm.compile_file(path)
    except wm.WorldError as e:
        print(f"WORLD NOT USABLE  {path}")
        for p in e.problems:
            print(f"  - {p}")
        raise SystemExit(1)
    except (OSError, ValueError) as e:
        print(f"CANNOT READ  {path}: {e}")
        raise SystemExit(2)


def _state_dir(args, product, create=True):
    """The state folder. A command that only reads passes create=False, so looking at a product
    never leaves an empty folder behind."""
    d = args.state or os.path.join(os.path.expanduser("~"), ".local", "state", "proving-ground", product)
    if create:
        os.makedirs(d, exist_ok=True)
    elif os.path.exists(d) and not os.path.isdir(d):
        raise NotADirectoryError(f"{d} is not a folder")
    return d


_REQUIRED = object()


def _json(path, default=_REQUIRED):
    """Read a JSON file, refusing a name given twice like every other reader. A file the caller
    needs (no default given) must exist: a mistyped path is an error, never an empty file."""
    if not path or not os.path.exists(path):
        if default is _REQUIRED:
            raise FileNotFoundError(f"{path or '(no path)'} does not exist")
        return default
    try:
        return shapes.load_json_bytes(path)[0]
    except ValueError as e:
        raise ValueError(f"{path} cannot be read ({e})") from None


def _pct(x):
    return f"{100 * x:5.1f}%"


# ------------------------------------------------------------------------------- commands
def cmd_validate(a):
    w = _world(a.world)
    bar_problems = gates.validate_bar(w.raw)
    cells = w.proof_cells()
    print(f"WORLD OK  {w.product}: {len(w.state_ids)} states, {len(w.cells)} options, "
          f"{len(cells)} cells to prove, {len(w.personas)} personas, {len(w.axes)} trait axes")
    for msg in w.warnings:
        print(f"  warning: {msg}")
    for msg in bar_problems:
        print(f"  - {msg}")
    return 1 if bar_problems else 0


def summary_lines(w, pk, where=""):
    s, lines = pk["sim"], []
    lines.append(f"PROVING GROUND  {w.product}  commit {pk['commit'] or 'none named'}  {pk['generated_at']}")
    if pk["label"]:
        lines.append(f"  {pk['label']}")
    c = pk["counts"]
    total = sum(c.values())
    lines.append("EVIDENCE  " + " | ".join(f"{c.get(k, 0)} {k}" for k in proof.STATUSES) + f"  (of {total} cells)")
    if s:
        b = s["band"]
        lines += [
            f"SIMULATED  {s['journeys']:,} customers, seed {s['seed']}. A model of behaviour, not a measurement.",
            f"  if everything worked           {_pct(b['ceiling'])} reach their goal (the design's ceiling)",
            f"  with today's known defects      {_pct(b['high'])} (every unproven cell assumed to work)",
            f"  counting only what is proven    {_pct(b['low'])} (every unproven cell assumed broken)",
            f"  unproven cells swing the result by {100 * b['width']:.1f} points",
            f"  vouched journeys                {_pct(s['vouched']['share'])} of would-be finishers meet only proven cells",
            f"  decisions resting on a guess    {_pct(s['policy_sources']['prior'])} (prior, not Jev or observed)",
        ]
    bar = pk["bar"]
    if bar:
        n_fail = sum(g["result"] == "FAIL" for g in bar["gates"])
        n_unk = sum(g["result"] == "UNKNOWN" for g in bar["gates"])
        lines.append(f"LAB BAR  {bar['passed']} of {bar['total']} gates PASS, {n_fail} FAIL, {n_unk} UNKNOWN"
                     f"  ->  {'MET' if bar['met'] else 'NOT MET'}")
        for g in bar["gates"]:
            lines.append(f"  {g['result']:7} {g['id']}: {g['text']}"
                         + (f"  [{g['detail']}]" if g["detail"] and g["result"] != "PASS" else ""))
    for title, key, stop in (("PROVE NEXT", "proof", "stops_pessimistic"), ("FIX NEXT", "defects", "stops_optimistic")):
        rows = pk["queues"][key][:5]
        if rows:
            lines.append(f"{title}  (ship-blocking rank first, then customers at risk)")
            for r in rows:
                lines.append(f"  {r['cell']:28} {r['rank']:10} {r['status']:10} "
                             f"{r['at_risk']:>8,} at risk, first stop for {r[stop]:,}")
    if where:
        lines.append(f"Console  {where}")
    return lines


def _undo(cycle_dir, made):
    """Remove exactly the files and folders in `made` (what shapes recorded this cycle writing),
    newest first, then the cycle folder itself only if that leaves it empty."""
    root = os.path.abspath(cycle_dir) + os.sep
    for path in reversed(made):
        if not path.startswith(root):
            continue
        try:
            if os.path.isdir(path) and not os.path.islink(path):
                os.rmdir(path)
            else:
                os.remove(path)
        except OSError:
            pass
    try:
        os.rmdir(cycle_dir)
    except OSError:
        pass


def cmd_cycle(a):
    w = _world(a.world)
    bar_problems = gates.validate_bar(w.raw)
    if bar_problems:
        print("BAR NOT USABLE\n  - " + "\n  - ".join(bar_problems))
        return 1
    if not os.path.isfile(a.console):
        raise FileNotFoundError(f"the console page {a.console} does not exist; check --console")
    sd = _state_dir(a, w.product)
    led = proof.load(os.path.join(sd, "proof.json"), w.product)
    held = led.get("world_sha256")
    if held and w.sha256 and held != w.sha256:
        print("NOT RUN  the results in this state folder were recorded under another version of the "
              "map; ingest them again into a new --state folder for the changed map")
        return 2
    policy = _json(os.path.join(sd, "policy.json"), None)
    table = proof.statuses(led, a.commit or None)
    commit = a.commit or proof.latest_commit(led)
    result = sim.simulate(w, table, policy, journeys=a.journeys, seed=a.seed,
                          p_works=w.raw.get("p_works"), exemplars=a.exemplars)
    drift = None
    if a.surfaces:
        with open(a.surfaces, encoding="utf-8") as f:
            drift = gates.drift(w, [ln.strip() for ln in f if ln.strip()])
    bar = gates.evaluate(w, table, result, drift)
    runs = proof.reconcile_runs(led, _json(os.path.join(sd, "runs.json"), []))
    template = pack.read_console(a.console)
    pk = pack.build(w, table, result, bar, runs, label=a.label or w.raw.get("label", ""), commit=commit,
                    drift=drift, world_file=a.world)
    latest = os.path.join(sd, "latest.json")
    shapes.ready_to_save(latest)          # before the cycle folder or any file in it is made
    stamp = pk["generated_at"].replace(":", "").replace("-", "")[:15]
    out = pack.new_cycle_dir(sd, stamp, a.seed)
    with shapes.recording() as made:
        try:
            pack.place_frames(pk, out, embed=a.embed_frames)
            shapes.save(os.path.join(out, "sim.json"), result)
            shapes.save(os.path.join(out, "run-pack.json"), pk)
            pack.write_events(os.path.join(out, "events.jsonl"), pk)
            where = ""
            if template:
                where = os.path.join(out, "console.html")
                pack.write_console(template, pk, where)
            lines = summary_lines(w, pk, where)
            shapes.save_text(os.path.join(out, "summary.txt"), "\n".join(lines) + "\n")
            # Last: latest.json names this cycle only once every file in it is written.
            shapes.save(latest, {"cycle": out, "generated_at": pk["generated_at"], "commit": commit})
        except BaseException:
            # Before latest.json is published the cycle is nobody's; after it, it is a result and
            # stays whatever fails next. Only what this run made is removed, never the folder as
            # a whole: anything else in it is not ours to delete.
            if os.path.abspath(latest) not in made:
                _undo(out, made)
            raise
    print("\n".join(lines))
    return 0 if bar["met"] else 1


def cmd_ingest(a):
    w = _world(a.world)
    sd = _state_dir(a, w.product)
    ledger_path = os.path.join(sd, "proof.json")
    led = proof.load(ledger_path, w.product)
    led["product"] = w.product
    try:
        if a.kind == "records":
            n = proof.ingest_records(led, _json(a.source), default_ref=a.source, world=w)
            proof.save(led, ledger_path)
            print(f"RECORDED  {n} observation(s) from a document. They show as stale or as known "
                  f"failures; nothing from a document counts as proven.")
            return 0
        if not a.commit or not a.env:
            print("REFUSED  a run needs --commit (the exact commit it ran against) and --env (where it ran)")
            return 2
        if a.kind == "walkthrough":
            run = proof.ingest_walkthrough(led, w, a.source, a.commit, a.env)
        else:
            if not a.run:
                print("REFUSED  a Playwright report needs --run (an id for this run)")
                return 2
            run = proof.ingest_playwright(led, w, a.source, a.run, a.commit, a.env)
    except (proof.LedgerError, OSError, ValueError) as e:
        print(f"NOT INGESTED  {e}")
        return 1
    except (TypeError, AttributeError, KeyError) as e:
        # A source file shaped in a way the readers did not foresee: refused before the ledger
        # is written, never half-counted.
        print(f"NOT INGESTED  the file is not in the expected shape ({type(e).__name__}: {e})")
        return 1
    runs_path = os.path.join(sd, "runs.json")
    had_runs = os.path.exists(runs_path)
    old_runs = _json(runs_path, [])
    if not isinstance(old_runs, list) or not all(isinstance(r, dict) and "id" in r for r in old_runs):
        print(f"NOT INGESTED  {runs_path} is not a list of runs; fix or move it first")
        return 1
    runs = [r for r in old_runs if r["id"] != run["id"]] + [run]
    shapes.ready_to_save(runs_path, ledger_path)
    # The run list first, the ledger last: the ledger is the record. A run the ledger does not hold
    # shows only as unmeasured (proof.reconcile_runs), so the list may run ahead, never the ledger;
    # if the ledger cannot be saved the list is put back as it was.
    shapes.save(runs_path, runs[-12:])
    try:
        proof.save(led, ledger_path)
    except OSError as e:
        # Put the run list back, so a run the ledger already holds under this id keeps its record.
        try:
            if had_runs:
                shapes.save(runs_path, old_runs)
            else:
                os.remove(runs_path)
            print(f"NOT INGESTED  {e}; nothing was changed")
        except OSError as e2:
            print(f"NOT INGESTED  {e}; {runs_path} could not be put back ({e2}) and lists run "
                  f"{run['id']} as it was read this time, which shows as unmeasured until it is "
                  "ingested again")
        return 2
    tally = {}
    for st in run["steps"]:
        tally[st["result"]] = tally.get(st["result"], 0) + 1
    print(f"INGESTED  run {run['id']} ({run['kind']}, commit {a.commit[:12]}, {a.env}): "
          + ", ".join(f"{v} {k}" for k, v in sorted(tally.items()))
          + f"; {run['added']} new observation(s)")
    if run["unmapped"]:
        print(f"  {len(run['unmapped'])} result(s) name no cell on the map and were not counted: "
              + ", ".join(run["unmapped"][:10]))
    for msg in run["problems"][:10]:
        print(f"  rejected {msg}")
    return 0


def cmd_journey(a):
    w = _world(a.world)
    sd = _state_dir(a, w.product, create=False)
    table = proof.statuses(proof.load(os.path.join(sd, "proof.json"), w.product), a.commit or None)
    j = sim.replay(w, table, _json(os.path.join(sd, "policy.json"), None), a.seed, a.id, w.raw.get("p_works"))
    print(f"SIMULATED customer {j['id']} (seed {a.seed}): {j['persona']}"
          + (f", {', '.join(j['traits'])}" if j["traits"] else ""))
    for sc in sim.SCENARIOS:
        r = j["scenarios"][sc]
        print(f"  {sc:11} ends {r['end']} at {r['end_state']}"
              + (f", first stopped by {r['first_failed']}" if r["first_failed"] else ""))
    for st in j["scenarios"][a.scenario]["steps"]:
        print(f"    {st['state']:18} {st['option']:18} {st['status']:10} {'ok' if st['ok'] else 'STOPPED'}")
    return 0


def cmd_jev_plan(a):
    w = _world(a.world)
    sd = _state_dir(a, w.product, create=False)
    latest = _json(os.path.join(sd, "latest.json"), None)
    last_sim = _json(os.path.join(latest["cycle"], "sim.json"), None) if isinstance(latest, dict) \
        and isinstance(latest.get("cycle"), str) else None
    if a.top and not last_sim:
        print("  note: no cycle has run yet, so --top takes the first states in map order, not the busiest")
    p = jevplan.plan(w, a.out, a.repo_prefix.rstrip("/"), last_sim, a.top, a.usd_per_mtok)
    t = p["totals"]
    print(f"JEV PLAN  {t['states']} decision states, {t['cards']} cards, {t['questions']} questions")
    print(f"  estimated use  about {t['tokens_estimate']:,} tokens, US${t['usd_estimate']:.4f} "
          f"at US${t['usd_per_million_tokens']} per million (re-read the price before you send)")
    print(f"  budget to allow  US${t['usd_reserve_needed']:.2f} in reservations across the scout runs")
    print(f"  written  {a.out}/plan.json, {a.out}/manifest-proposal.json, {a.out}/cards/")
    if p["removed_stale_cards"]:
        print(f"  removed  {p['removed_stale_cards']} card(s) left by an earlier plan that this plan does not list")
    print("  nothing was sent. A human reviews the cards, commits the proposal into .jev-approved.json, "
          "and the estate's jev skill runs scout.")
    for msg in p["problems"]:
        print(f"  - {msg}")
    return 1 if p["problems"] else 0


def _save_report(path, report, saved_first=None):
    """Save a report for people after the command's main file. If it cannot be saved, say so and
    name what was already saved; the command then exits 2, never claiming it changed nothing."""
    try:
        shapes.save(path, report)
        return True
    except OSError as e:
        print(f"REPORT NOT SAVED  {e}" + (f"; {saved_first} was saved" if saved_first else ""))
        return False


def cmd_jev_ingest(a):
    w = _world(a.world)
    sd = _state_dir(a, w.product)
    policy_path = os.path.join(sd, "policy.json")
    try:
        cells, report = jevplan.ingest(w, _json(a.plan), [_json(x) for x in a.answers], a.max_spread)
        policy, kept = jevplan.merge_policy(_json(policy_path, None), w.product, cells)
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"NOT INGESTED  {e}")
        return 1
    report_path = os.path.join(sd, "jev-report.json")
    shapes.ready_to_save(policy_path, report_path)
    shapes.save(policy_path, policy)
    if not _save_report(report_path, report, policy_path):
        return 2
    print(f"JEV ANSWERS  {len(report['written'])} card(s) became policy, {len(report['unstable'])} unstable "
          f"(rotations disagreed), {len(report['unavailable'])} unavailable, "
          f"{len(report['does_not_fit'])} where Jev expects something the map does not offer")
    if kept:
        print(f"  {kept} cell(s) kept their observed behaviour; a Jev answer never replaces it")
    print(f"  actual spend reported by the runs  US${report['actual_usd']:.4f}")
    print("  advisory: these are Jev's readings of each persona. They steer the crowd; they prove nothing.")
    return 0


def cmd_calibrate(a):
    w = _world(a.world)
    sd = _state_dir(a, w.product)
    policy_path = os.path.join(sd, "policy.json")
    try:
        policy = _json(policy_path, None)
        report, writable = cal.calibrate(w, policy, cal.read_observed(a.observed), a.min_n)
    except ValueError as e:
        print(f"NOT CALIBRATED  {e}")
        return 1
    s = report["summary"]
    if not s["observations"]:
        print("CALIBRATION  no observations")
        return 1
    print(f"CALIBRATION  {s['observations']:,} observed decisions in {s['groups']} group(s)")
    print(f"  Brier score {s['brier']} against a know-nothing baseline of {s['baseline']} "
          f"(skill {s['skill']}; above 0 beats the baseline, 1 is perfect)")
    for g in report["groups"][:8]:
        print(f"  {g['persona']:12} {g['state']:16} n={g['n']:<5} gap {g['gap']:.2f}  "
              f"saw {g['observed']}  predicted {g['predicted']}")
    report_path = os.path.join(sd, "calibration.json")
    shapes.ready_to_save(*([policy_path] if a.write else []), report_path)
    if a.write:
        shapes.save(policy_path, cal.apply(policy, w.product, writable))
        print(f"  wrote {len(writable)} observed cell(s) to {policy_path}")
    else:
        print(f"  {len(writable)} group(s) have enough observations to replace a guess; add --write to apply")
    if not _save_report(report_path, report, policy_path if a.write else None):
        return 2
    return 0


def cmd_surfaces(a):
    for r in gates.next_routes(a.next):
        print(r)
    return 0


def cmd_selftest(a):
    from pglab import selftest
    return selftest.run(SAMPLE, CONSOLE)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="lab.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("world", help="path to the product's world.json")
        p.add_argument("--state", help="state folder (default ~/.local/state/proving-ground/<product>)")

    p = sub.add_parser("validate")
    p.add_argument("world")
    p.set_defaults(fn=cmd_validate)

    p = sub.add_parser("cycle")
    common(p)
    p.add_argument("--commit", default="", help="the commit being proven; passes on any other commit are stale")
    p.add_argument("--journeys", type=int, default=100000)
    p.add_argument("--seed", type=int, default=20261212)
    p.add_argument("--exemplars", type=int, default=30)
    p.add_argument("--surfaces", help="file listing the product's real surfaces, one per line")
    p.add_argument("--label", default="")
    p.add_argument("--console", default=CONSOLE, help="console template to fill")
    p.add_argument("--embed-frames", action="store_true", help="embed screenshots in the pack")
    p.set_defaults(fn=cmd_cycle)

    p = sub.add_parser("ingest")
    p.add_argument("kind", choices=("walkthrough", "playwright", "records"))
    p.add_argument("source", help="run folder, report file or records file")
    p.add_argument("--world", required=True)
    p.add_argument("--state")
    p.add_argument("--commit", default="")
    p.add_argument("--env", default="")
    p.add_argument("--run", default="")
    p.set_defaults(fn=cmd_ingest)

    p = sub.add_parser("journey")
    common(p)
    p.add_argument("--id", type=int, required=True)
    p.add_argument("--seed", type=int, default=20261212)
    p.add_argument("--commit", default="")
    p.add_argument("--scenario", choices=sim.SCENARIOS, default="pessimistic")
    p.set_defaults(fn=cmd_journey)

    p = sub.add_parser("jev-plan")
    common(p)
    p.add_argument("--out", required=True, help="folder to write cards, plan.json and the manifest proposal")
    p.add_argument("--repo-prefix", required=True, help="that folder's path inside the product repository")
    p.add_argument("--top", type=int, help="only the N busiest decision states")
    p.add_argument("--usd-per-mtok", type=float, default=0.042)
    p.set_defaults(fn=cmd_jev_plan)

    p = sub.add_parser("jev-ingest")
    common(p)
    p.add_argument("--plan", required=True)
    p.add_argument("--answers", nargs="+", required=True)
    p.add_argument("--max-spread", type=float, default=0.25)
    p.set_defaults(fn=cmd_jev_ingest)

    p = sub.add_parser("calibrate")
    common(p)
    p.add_argument("--observed", required=True)
    p.add_argument("--min-n", type=int, default=30)
    p.add_argument("--write", action="store_true")
    p.set_defaults(fn=cmd_calibrate)

    p = sub.add_parser("surfaces")
    p.add_argument("--next", required=True, help="a Next.js app directory")
    p.set_defaults(fn=cmd_surfaces)

    p = sub.add_parser("selftest")
    p.set_defaults(fn=cmd_selftest)

    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except (OSError, ValueError) as e:
        # One boundary for every command: an input file the tool cannot use (a damaged ledger,
        # policy or runs file, a missing file, a console page with no pack block) stops the command
        # with its reason and exit 2, never a traceback. LedgerError and WorldError are ValueErrors.
        print(f"NOT RUN  {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
