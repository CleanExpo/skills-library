"""The run pack and the event stream: what the console and Mission Control read.

One pack is one snapshot of the lab for one product at one commit: the map, the evidence for
every cell, the simulation, the bar and any recorded runs. Every number in it carries a label
saying what kind of thing it is, because a simulated figure must never be read as a measured
one:

  VERIFIED    observed on the real product by a run whose evidence file is named
  RECORDED    written down in a document or seen on an earlier commit; not re-run
  SIMULATED   produced by the crowd model
  ASSUMED     a prior or a stated probability nobody has measured
  UNMEASURED  a recorded step that measured nothing, or whose result the ledger did not take in

A recorded step's label is always worked out by `step_label` from its result and commit; it is
never stamped.
"""
from __future__ import annotations

import base64
import json
import os

from . import proof as _proof
from . import shapes

SCHEMA = "proving-ground.pack/1"
EVENT_VERSION = 1


def new_cycle_dir(state_dir, stamp, seed):
    """Make the folder a cycle is written into. Returns (partial, final).

    A cycle is written into the hidden folder cycles/.<name>.partial, created exclusively, and
    moved to cycles/<name> by publish_cycle only when every file is in it. A cycle that fails
    leaves its partial folder where it is for a person to inspect; the tool never deletes it, and
    no reader treats a name starting with "." as a cycle.

    The name is <stamp>-<seed>; a second cycle in the same second with the same seed gets -2, -3
    and so on, and a name whose partial folder was left behind is not used again.
    """
    base = os.path.join(state_dir, "cycles")
    os.makedirs(base, exist_ok=True)
    n = 1
    while True:
        name = f"{stamp}-{seed}" if n == 1 else f"{stamp}-{seed}-{n}"
        final = os.path.join(base, name)
        partial = os.path.join(base, f".{name}.partial")
        if not os.path.lexists(final):
            try:
                os.mkdir(partial)
                return partial, final
            except FileExistsError:
                pass
        n += 1


def publish_cycle(partial, final):
    """Give a finished cycle its public name in one step. Refuses a name already taken."""
    if os.path.lexists(final):
        raise FileExistsError(f"{final} already exists; the cycle was not published")
    os.rename(partial, final)


def step_label(run, step, pack_commit):
    """The one rule for a recorded step's label.

    VERIFIED    measured (pass, fail or gap) by a run on the pack's commit
    RECORDED    measured, but by a run on another commit
    UNMEASURED  nothing was measured, or the ledger did not take the step in (no cell, no time)
    A step counts only if the ingest that read it set `admitted`: a label is never stronger than
    what the ledger holds.
    """
    if step.get("admitted") is not True or step.get("result") not in _proof.MEASURED:
        return "UNMEASURED"
    return "VERIFIED" if run.get("commit") and run.get("commit") == pack_commit else "RECORDED"


def build(world, table, sim, bar, runs, label="", commit="", drift=None, world_file=""):
    """Assemble the pack dict."""
    states = {}
    for s, sid in enumerate(world.state_ids):
        states[sid] = {
            "title": world.titles[s], "section": world.sections[s], "end": world.end_kind[s],
            "by": "world" if world.by_world[s] else "persona",
            "options": {op.id: {"label": op.label, "to": world.state_ids[op.to],
                                "on_fail": world.state_ids[op.on_fail], "kind": op.kind,
                                "rank": op.rank, "impact": op.impact, "prove": op.prove,
                                "consequence": op.consequence}
                        for op in world.options[s]},
        }
    cells = {}
    traffic = (sim or {}).get("cells", {})
    for cell, op in world.cells.items():
        if not op.prove:
            continue
        ev = table.get(cell, {})
        tr = traffic.get(cell, {})
        cells[cell] = {
            "status": ev.get("status", "untested"), "passes": ev.get("passes", 0), "fails": ev.get("fails", 0),
            "last": ev.get("last", ""), "env": ev.get("env", ""), "basis": ev.get("basis", ""),
            "commit": ev.get("commit", ""), "note": ev.get("note", ""), "refs": ev.get("refs", []),
            "rank": op.rank, "kind": op.kind, "tests": op.tests,
            "journeys": tr.get("journeys", 0), "share": tr.get("share", 0.0), "at_risk": tr.get("at_risk", 0),
            "stops_optimistic": tr.get("stops_optimistic", 0), "stops_pessimistic": tr.get("stops_pessimistic", 0),
        }
    # a recorded step belongs to the first persona whose journey can reach its screen
    reach = {}
    for p in world.personas:
        for x in world.reach(p.start, weighted_only=False):
            reach.setdefault(world.state_ids[x], p.id)
    for run in runs or []:
        for st in run["steps"]:
            if st.get("persona") not in world.pidx:
                st["persona"] = reach.get(st["cell"].split("/")[0], "") if st.get("cell") else ""
    for run in runs or []:
        for st in run["steps"]:
            if not st.get("admitted") and st.get("result") != "unmeasured":
                # A run saved before ingest recorded admission: nothing shows it was taken in.
                _proof.refuse(st, "saved without a record that the ledger took it in")
            st["label"] = step_label(run, st, commit)
    counts = {}
    for c in cells.values():
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    pack = {
        "schema": SCHEMA, "generated_at": shapes.utc_now(), "product": world.product, "title": world.title,
        "label": label, "commit": commit, "world_sha256": world.sha256, "world_file": world_file,
        # how to start each kind of run again, as the product itself documents it
        "rerun": dict(world.raw.get("evidence", {}).get("rerun", {})),
        "personas": {p.id: {"name": p.name, "label": p.label, "start": world.state_ids[p.start],
                            "share": round(p.share, 6)} for p in world.personas},
        "states": states, "cells": cells, "counts": counts,
        "bar": bar, "drift": drift, "runs": runs or [],
        "sim": None,
    }
    if sim:
        pack["sim"] = {k: sim[k] for k in ("journeys", "seed", "p_works", "scenarios", "band", "vouched",
                                           "personas", "states", "policy_sources", "exemplars", "label")}
        pack["queues"] = {"proof": sim["proof_queue"][:60], "defects": sim["defect_queue"][:60]}
    else:
        pack["queues"] = {"proof": [], "defects": []}
    return pack


def events(pack):
    """The pack as an ordered list of events, the shape Mission Control ingests."""
    v = EVENT_VERSION
    out = [{"v": v, "type": "snapshot", "at": pack["generated_at"], "product": pack["product"],
            "commit": pack["commit"], "label": pack["label"], "counts": pack["counts"]}]
    for run in pack["runs"]:
        out.append({"v": v, "type": "run", "run": run["id"], "kind": run["kind"], "lane": run["lane"],
                    "commit": run["commit"], "env": run["env"], "sha256": run["sha256"],
                    "steps": len(run["steps"]), "unmapped": len(run["unmapped"])})
        for st in run["steps"]:
            out.append({"v": v, "type": "step", "run": run["id"], "lane": run["lane"], "cell": st["cell"],
                        "key": st["key"], "title": st["title"], "outcome": st["outcome"],
                        "admitted": bool(st.get("admitted")), "refused": st.get("refused", ""),
                        "result": st["result"], "at": st["at"], "ms": st["ms"], "frame": st["frame"],
                        "label": step_label(run, st, pack["commit"])})
    if pack["sim"]:
        out.append({"v": v, "type": "sim", "at": pack["generated_at"], "journeys": pack["sim"]["journeys"],
                    "seed": pack["sim"]["seed"], "band": pack["sim"]["band"],
                    "vouched": pack["sim"]["vouched"]["share"], "label": "SIMULATED"})
    for name, queue in pack["queues"].items():
        for row in queue[:20]:
            out.append({"v": v, "type": "finding", "queue": name, "cell": row["cell"], "rank": row["rank"],
                        "status": row["status"], "at_risk": row["at_risk"], "label": "SIMULATED"})
    if pack["bar"]:
        for g in pack["bar"]["gates"]:
            out.append({"v": v, "type": "gate", "id": g["id"], "result": g["result"], "value": g["value"],
                        "need": g["need"]})
        out.append({"v": v, "type": "bar", "passed": pack["bar"]["passed"], "total": pack["bar"]["total"],
                    "met": pack["bar"]["met"]})
    return out


def write_events(path, pack):
    shapes.save_text(path, "".join(json.dumps(e, sort_keys=True) + "\n" for e in events(pack)))


_IMAGE_KINDS = ((b"\x89PNG\r\n\x1a\n", ".png", "image/png"), (b"\xff\xd8\xff", ".jpg", "image/jpeg"),
                (b"GIF87a", ".gif", "image/gif"), (b"GIF89a", ".gif", "image/gif"))


def _image_kind(path):
    """(extension, MIME type) read from the file's own bytes, or None if it is not an image."""
    with open(path, "rb") as f:
        head = f.read(12)
    for magic, ext, mime in _IMAGE_KINDS:
        if head.startswith(magic):
            return ext, mime
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None


def _contained_image(src_root, frame):
    """(real path, extension, MIME) if `frame` is an image inside the run's own folder, else None.

    The run's record names its screenshots, and a record is input, not trust: a path outside
    the run folder (absolute, `..`, or through a link) or a file that is not an image never
    reaches the pack. This is the one place a frame is admitted; every reader goes through it.
    """
    root = os.path.realpath(src_root)
    full = os.path.realpath(frame if os.path.isabs(frame) else os.path.join(root, frame))
    if not full.startswith(root + os.sep) or not os.path.isfile(full):
        return None
    try:
        kind = _image_kind(full)
    except OSError:
        return None
    return (full,) + kind if kind else None


def place_frames(pack, out_dir, embed=False, max_embed_bytes=6_000_000):
    """Copy each recorded step's screenshot beside the console, or embed it as a data URI.

    A frame is used only if it is an image file inside the run's own folder. A placed copy is
    named by position alone, frames/<run index>/<step index><ext>, with the extension read from
    the image's bytes: no part of a destination name comes from the record, so two runs or two
    steps can never write to the same file. Returns the number of frames placed.
    """
    placed = spent = 0
    for ri, run in enumerate(pack["runs"]):
        if not run.get("source"):
            for st in run["steps"]:
                st["frame"] = ""
            continue
        src_root = run["source"] if os.path.isdir(run["source"]) else os.path.dirname(run["source"])
        for n, st in enumerate(run["steps"]):
            if not isinstance(st.get("frame"), str) or not st["frame"]:
                st["frame"] = ""
                continue
            hit = _contained_image(src_root, st["frame"])
            if not hit:
                st["frame"] = ""
                continue
            src, ext, mime = hit
            if embed:
                size = os.path.getsize(src)
                if spent + size > max_embed_bytes:
                    st["frame"] = ""
                    continue
                spent += size
                with open(src, "rb") as f:
                    st["frame"] = f"data:{mime};base64," + base64.b64encode(f.read()).decode("ascii")
            else:
                rel = os.path.join("frames", f"{ri:02d}", f"{n:03d}{ext}")
                dst = os.path.join(out_dir, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if os.path.abspath(src) != os.path.abspath(dst):
                    with open(src, "rb") as f:
                        shapes.save_bytes(dst, f.read())
                st["frame"] = rel.replace(os.sep, "/")
            placed += 1
    return placed


MARK_OPEN = '<script id="pack" type="application/json">'
MARK_CLOSE = "</script>"


def read_console(template_path):
    """Read a console template and check it has the pack block, before anything is written."""
    with open(template_path, encoding="utf-8") as f:
        html = f.read()
    a = html.find(MARK_OPEN)
    b = html.find(MARK_CLOSE, a)
    if a < 0 or b < 0:
        raise ValueError(f"{template_path} has no {MARK_OPEN} block to fill")
    return html, a, b


def write_console(template, pack, out_path):
    """Write a console page with this pack embedded, so it opens from a double-click. `template`
    is what read_console returned."""
    html, a, b = template
    blob = json.dumps(pack, separators=(",", ":")).replace("</", "<\\/").replace("<!--", "\\u003c!--")
    shapes.save_text(out_path, html[:a + len(MARK_OPEN)] + blob + html[b:])
