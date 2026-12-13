"""The world model: a product's Decision Map as data.

A world is a graph. Each state is a screen or task. Each option is something a person (or the
outside world) can do there. An option that needs the product to respond correctly is a
*cell*, written `state/option`. A cell is the unit of proof: it is proven, broken or unknown.

The file format is JSON so that it needs nothing beyond the standard library and reviews as a
normal diff. See references/world-model.md for the authoring guide.
"""
from __future__ import annotations

import math
import re

from . import proof, shapes

SCHEMA = "proving-ground.world/1"
# gauntlet-ship's ship-blocking ranks 1 to 4, then everything else (polish).
RANKS = ("exposed", "legal", "core", "undetected", "other")
KINDS = ("intended", "deviation", "exit", "fault")
IMPACTS = ("blocks", "degrades")
END_KINDS = ("goal", "lost", "blocked")
BLOCKED = "end:blocked"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
_OPT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class WorldError(ValueError):
    """The world file cannot be used. `problems` lists every reason found."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems[:6]) + (" ..." if len(self.problems) > 6 else ""))


def load(path):
    """Read a world file. Returns (raw dict, sha256 of the bytes on disk)."""
    try:
        return shapes.load_json_bytes(path)
    except ValueError as e:
        raise WorldError([f"{path}: {e}"])


def _surfaces(state):
    s = state.get("surface", [])
    return [s] if isinstance(s, str) else list(s) if isinstance(s, list) else []


def validate(raw):
    """Check a raw world. Returns (errors, warnings); an empty errors list means usable."""
    err, warn = [], []
    key_owner = {}
    if not isinstance(raw, dict):
        return ["the world file is not a JSON object"], warn
    if raw.get("schema") != SCHEMA:
        err.append(f'schema must be "{SCHEMA}"')
    if not isinstance(raw.get("product"), str) or not _ID.match(raw.get("product", "")):
        err.append("product must be a short id (letters, digits, - _ . :)")
    states = raw.get("states")
    personas = raw.get("personas")
    if not isinstance(states, dict) or not states:
        return err + ["states must be a non-empty object"], warn
    if not isinstance(personas, dict) or not personas:
        return err + ["personas must be a non-empty object"], warn

    # ---- traits -----------------------------------------------------------------
    traits = raw.get("traits", {})
    value_axis = {}
    if not isinstance(traits, dict):
        err.append("traits must be an object of axis -> {value: share}")
        traits = {}
    for axis, values in traits.items():
        if not isinstance(values, dict) or not values:
            err.append(f"traits.{axis} must be a non-empty object")
            continue
        if not all(shapes.nonneg(v) for v in values.values()) or sum(values.values()) <= 0:
            err.append(f"traits.{axis}: shares must be numbers >= 0 with a positive total")
        for v in values:
            if v in value_axis:
                err.append(f'trait value "{v}" appears in both {value_axis[v]} and {axis}; values must be unique')
            value_axis[v] = axis
    tags = set(value_axis)
    for pid, p in personas.items():
        if isinstance(p, dict):
            fixed = p.get("fixed", [])
            tags.update(t for t in (fixed if isinstance(fixed, list) else []) if isinstance(t, str))

    # ---- states and options ------------------------------------------------------
    ids = set(states) | {BLOCKED}
    goals = 0
    for sid, st in states.items():
        if not _ID.match(sid):
            err.append(f'state id "{sid}" has characters outside letters, digits, - _ . :')
        if not isinstance(st, dict) or not shapes.text(st.get("title")):
            err.append(f"state {sid}: needs a title")
            continue
        if "end" in st:
            if st["end"] not in END_KINDS:
                err.append(f"state {sid}: end must be one of {', '.join(END_KINDS)}")
            if st.get("options"):
                err.append(f"state {sid}: an end state has no options")
            goals += st["end"] == "goal"
            continue
        by = st.get("by", "persona")
        if by not in ("persona", "world"):
            err.append(f'state {sid}: by must be "persona" or "world"')
        opts = st.get("options")
        if not isinstance(opts, dict) or not opts:
            err.append(f"state {sid}: needs at least one option, or an end")
            continue
        total, largest = 0.0, 0.0
        for oid, o in opts.items():
            where = f"{sid}/{oid}"
            if not _OPT.match(oid):
                err.append(f"{where}: option id has characters outside letters, digits, - _ .")
            if not isinstance(o, dict):
                err.append(f"{where}: must be an object")
                continue
            if not shapes.text(o.get("label")):
                err.append(f"{where}: needs a label saying what the person does")
            if o.get("to") not in ids:
                err.append(f'{where}: to "{o.get("to")}" is not a state')
            if o.get("on_fail", BLOCKED) not in ids:
                err.append(f'{where}: on_fail "{o.get("on_fail")}" is not a state')
            w = o.get("weight", 1)
            if not shapes.nonneg(w):
                err.append(f"{where}: weight must be a number >= 0")
            else:
                total += w
            kind = o.get("kind", "intended")
            if kind not in KINDS:
                err.append(f"{where}: kind must be one of {', '.join(KINDS)}")
            elif by == "world" and kind not in ("intended", "fault"):
                err.append(f"{where}: in a by:world state an option is what happens, so kind is intended or fault")
            elif by == "persona" and kind == "fault":
                err.append(f"{where}: a fault is something the world does; put it in a by:world state")
            if not isinstance(o.get("keys", []), list) or not all(isinstance(k, str) for k in o.get("keys", [])):
                err.append(f"{where}: keys must be a list of evidence keys")
            else:
                for k in o.get("keys", []):
                    if k in key_owner and key_owner[k] != where:
                        err.append(f"{where}: evidence key {k!r} is already listed by {key_owner[k]}; "
                                   "one key, one cell, or a result could prove the wrong cell")
                    key_owner.setdefault(k, where)
                    if not k or k != k.strip():
                        err.append(f"{where}: evidence key {k!r} is blank or has spaces at an end, "
                                   "so no result could ever reach it")
            if o.get("rank", "other") not in RANKS:
                err.append(f"{where}: rank must be one of {', '.join(RANKS)}")
            if o.get("impact", "blocks") not in IMPACTS:
                err.append(f"{where}: impact must be one of {', '.join(IMPACTS)}")
            if "prove" in o and not isinstance(o["prove"], bool):
                err.append(f"{where}: prove must be true or false")
            bias = o.get("bias", {})
            if not isinstance(bias, dict):
                err.append(f"{where}: bias must be an object of trait -> multiplier")
            else:
                for t, m in bias.items():
                    if t not in tags:
                        err.append(f'{where}: bias names "{t}", which is no trait value or fixed tag')
                    if not shapes.nonneg(m):
                        err.append(f"{where}: bias multiplier for {t} must be a number >= 0")
                # The most this option can weigh: its weight times every bias above 1. A sum or
                # product of numbers from the file must stay a number, or the crowd is built on
                # infinity; the simulator refuses such a total too (sim._Tables.build).
                if shapes.nonneg(w) and w > 0 and all(shapes.nonneg(m) for m in bias.values()):
                    largest += w * math.prod(m for m in bias.values() if m > 1)
        if not math.isfinite(largest):
            err.append(f"state {sid}: its weights times their biases can grow too large to add up; "
                       "use smaller weights and biases")
        if total <= 0:
            err.append(f"state {sid}: every option has weight 0, so nobody can leave it")
    if goals == 0:
        err.append('no state has "end": "goal"; a world needs at least one goal')

    # ---- personas ------------------------------------------------------------------
    share = 0.0
    for pid, p in personas.items():
        if not _OPT.match(pid) or "|" in pid:
            err.append(f'persona id "{pid}" has characters outside letters, digits, - _ .')
        if not isinstance(p, dict) or not isinstance(p.get("label"), str):
            err.append(f"persona {pid}: needs a label")
            continue
        fixed = p.get("fixed", [])
        if not isinstance(fixed, list) or not all(shapes.text(t) for t in fixed):
            err.append(f"persona {pid}: fixed must be a list of text tags")
        start = p.get("start")
        first = states.get(start) if isinstance(start, str) else None
        if not isinstance(first, dict) or "end" in first:
            err.append(f'persona {pid}: start "{start}" must be a state that is not an end')
        if not shapes.nonneg(p.get("share", 1)):
            err.append(f"persona {pid}: share must be a number >= 0")
        else:
            share += p.get("share", 1)
        over = p.get("traits", {})
        if not isinstance(over, dict):
            err.append(f"persona {pid}: traits must be an object")
            over = {}
        for axis, values in over.items():
            if axis not in traits:
                err.append(f'persona {pid}: trait axis "{axis}" is not declared in traits')
            elif not isinstance(values, dict) or set(values) - set(traits[axis]):
                err.append(f"persona {pid}: traits.{axis} may only reweight the declared values")
            elif not all(shapes.nonneg(v) for v in values.values()) or sum(values.values()) <= 0:
                err.append(f"persona {pid}: traits.{axis} shares must be >= 0 with a positive total")
    if share <= 0:
        err.append("persona shares add up to 0")
    if err:
        return err, warn

    # ---- shape of the graph ----------------------------------------------------------
    def edges(sid, with_fail):
        out = set()
        for o in states.get(sid, {}).get("options", {}).values():
            if o.get("weight", 1) > 0:
                out.add(o["to"])
                if with_fail:
                    out.add(o.get("on_fail", BLOCKED))
        return out

    def walk(start, with_fail):
        seen, todo = set(), [start]
        while todo:
            s = todo.pop()
            if s not in seen:
                seen.add(s)
                todo.extend(edges(s, with_fail))
        return seen

    reached = set()
    for pid, p in personas.items():
        reached |= walk(p["start"], True)
        if not any(states.get(s, {}).get("end") == "goal" for s in walk(p["start"], False)):
            err.append(f"persona {pid}: no goal can be reached from {p['start']}")
    for sid in states:
        if sid not in reached:
            warn.append(f"state {sid} cannot be reached by any persona")
    # every reachable state must have a way to some end (a trap would hang every journey)
    can_end = {s for s, st in states.items() if "end" in st} | {BLOCKED}
    grew = True
    while grew:
        grew = False
        for sid in states:
            if sid not in can_end and edges(sid, False) & can_end:
                can_end.add(sid)
                grew = True
    for sid in sorted(reached - can_end):
        err.append(f"state {sid}: no path from here reaches any end state")
    cells = {f"{sid}/{oid}" for sid, st in states.items() for oid in st.get("options") or {}}
    for k, where in key_owner.items():
        own_state, own_opt = where.split("/", 1)
        # A key may repeat its own state's name when that state has no other `ok` cell the
        # name would imply, or its own cell's name; any other match is a second meaning.
        own_name = (k == own_state and (own_opt == "ok" or f"{k}/ok" not in cells)) or k == where
        if not own_name and (k in states or k in cells):
            err.append(f"{where}: evidence key {k!r} is also a state or cell name, so a result "
                       "could reach two cells; use a key that names nothing else")
    ev = raw.get("evidence", {})
    if not isinstance(ev, dict):
        err.append("evidence must be an object")
    elif "outcomes" in ev:
        oc = ev["outcomes"]
        if not isinstance(oc, dict) or not oc or not all(
                isinstance(a, str) and b in proof.RESULTS for a, b in oc.items()):
            err.append("evidence.outcomes must map each outcome word to pass, fail, gap or unmeasured")
    return err, warn


class Option:
    __slots__ = ("id", "cell", "label", "to", "on_fail", "kind", "rank", "impact", "prove",
                 "weight", "bias", "consequence", "tests")


class Persona:
    __slots__ = ("id", "name", "label", "about", "start", "share", "fixed", "axis_cum")


class World:
    """A validated world, compiled into arrays the simulator can walk quickly."""

    def __init__(self, raw, sha256=""):
        errors, self.warnings = validate(raw)
        if errors:
            raise WorldError(errors)
        self.raw, self.sha256 = raw, sha256
        self.product = raw["product"]
        self.title = raw.get("title", raw["product"])
        states = dict(raw["states"])
        states.setdefault(BLOCKED, {"title": "Stopped by the product", "end": "blocked"})
        self.state_ids = list(states)
        self.sidx = {s: i for i, s in enumerate(self.state_ids)}
        self.titles = [states[s]["title"] for s in self.state_ids]
        self.end_kind = [states[s].get("end") for s in self.state_ids]
        self.by_world = [states[s].get("by", "persona") == "world" for s in self.state_ids]
        self.sections = [states[s].get("section", "") for s in self.state_ids]
        self.surfaces = [_surfaces(states[s]) for s in self.state_ids]
        self.context = [states[s].get("context", "") for s in self.state_ids]

        traits = raw.get("traits", {})
        self.axes = list(traits)
        self.axis_values = [list(traits[a]) for a in self.axes]
        self.radix = [len(v) for v in self.axis_values]
        self.phrases = raw.get("phrases", {})

        self.options, self.cells = [], {}
        for sid in self.state_ids:
            row = []
            for oid, o in states[sid].get("options", {}).items():
                op = Option()
                op.id, op.cell, op.label = oid, f"{sid}/{oid}", o["label"]
                op.to, op.on_fail = self.sidx[o["to"]], self.sidx[o.get("on_fail", BLOCKED)]
                op.kind, op.rank = o.get("kind", "intended"), o.get("rank", "other")
                op.impact = o.get("impact", "blocks")
                op.prove = o.get("prove", op.kind != "exit")
                op.weight, op.bias = float(o.get("weight", 1)), dict(o.get("bias", {}))
                op.consequence = o.get("consequence", "")
                op.tests = list(o.get("tests", []))
                row.append(op)
                self.cells[op.cell] = op
            self.options.append(row)

        # axes that matter at each state: any axis one of whose values biases an option there
        value_axis = {v: a for a, vals in enumerate(self.axis_values) for v in vals}
        self.rel_axes = []
        for row in self.options:
            rel = sorted({value_axis[t] for op in row for t in op.bias if t in value_axis})
            self.rel_axes.append(rel)

        self.personas = []
        total = sum(p.get("share", 1) for p in raw["personas"].values())
        for pid, p in raw["personas"].items():
            per = Persona()
            per.id, per.label, per.about = pid, p["label"], p.get("about", "")
            per.name = p.get("name", pid)
            per.start, per.share = self.sidx[p["start"]], p.get("share", 1) / total
            per.fixed = frozenset(p.get("fixed", []))
            per.axis_cum = []
            for a, axis in enumerate(self.axes):
                shares = dict(traits[axis])
                shares.update(p.get("traits", {}).get(axis, {}))
                vals = [shares.get(v, 0) for v in self.axis_values[a]]
                tot = sum(vals) or 1.0
                run, cum = 0.0, []
                for v in vals:
                    run += v / tot
                    cum.append(run)
                cum[-1] = 1.0
                per.axis_cum.append(cum)
            self.personas.append(per)
        self.pidx = {p.id: i for i, p in enumerate(self.personas)}

    # ---- helpers ---------------------------------------------------------------------
    def proof_cells(self):
        """Cells that need the product to do something, in file order."""
        return [op.cell for row in self.options for op in row if op.prove]

    def decode(self, full):
        """Mixed-radix trait code -> list of value names, one per axis."""
        out = []
        for a in range(len(self.axes) - 1, -1, -1):
            full, v = divmod(full, self.radix[a])
            out.append(self.axis_values[a][v])
        return out[::-1]

    def all_codes(self):
        n = 1
        for r in self.radix:
            n *= r
        return range(n)

    def sig(self, s, values):
        """The part of a person's traits that matters at state s, as stable text."""
        return ",".join(f"{self.axes[a]}={values[a]}" for a in self.rel_axes[s])

    def key(self, p, s, sig):
        """The one spelling of a policy cell's key: persona, state and the traits that matter."""
        return f"{self.personas[p].id}|{self.state_ids[s]}|{sig}"

    def policy_key(self, p, s, values):
        return self.key(p, s, self.sig(s, values))

    def reach(self, start, weighted_only):
        """Every state a person starting at `start` can come to, by an option or by a failure.
        `weighted_only` leaves out options nobody ever takes (weight 0)."""
        seen, todo = set(), [start]
        while todo:
            s = todo.pop()
            if s not in seen:
                seen.add(s)
                for op in self.options[s]:
                    if op.weight > 0 or not weighted_only:
                        todo.extend((op.to, op.on_fail))
        return seen

    def prior(self, p, s, values):
        """Prior option weights for persona p with these trait values at state s."""
        tags = set(values) | self.personas[p].fixed
        out = []
        for op in self.options[s]:
            w = op.weight
            for t, m in op.bias.items():
                if t in tags:
                    w *= m
            out.append(w)
        return out


def compile_file(path):
    raw, digest = load(path)
    return World(raw, digest)
