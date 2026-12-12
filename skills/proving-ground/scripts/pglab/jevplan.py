"""Jev's seat in the lab: decision cards out, answers in.

Jev is asked one kind of question: "this person, at this screen, with these options and what
each one leads to. Which do they take?" Code writes every word of the card from the reviewed
world file, so no model-written text is sent. Code also owns what each option leads to; Jev
only chooses among options it is shown.

This module never calls Jev and never edits `.jev-approved.json`. It writes cards and a
manifest *proposal* for a human to review and commit, and it reads the JSON the estate's
`jev_platform scout` command prints. See references/jev.md.

Known Jev behaviour this module is built around (docs.typesafe.ai, read 12/12/2026):
  - a choice leans toward the option listed first, so every card is asked once per rotation
    of the option order and the answers are averaged;
  - the same call can return different numbers, so a card whose rotations disagree by more
    than `max_spread` is reported as unstable and its prior is kept.
"""
from __future__ import annotations

import hashlib
import json
import os
import re

from . import shapes
from .sim import POLICY_SCHEMA, check_policy

SCHEMA = "proving-ground.jev-plan/1"
QUESTION = ("The content describes one person at one screen of a product, and what each "
            "option leads to. Which option does this person take next?")
FLOOR = 0.01                   # a Jev answer never gives an option less than this before renormalising
MAX_TEMPLATE_CHARS = 1000      # jev_platform.ask.MAX_TEMPLATE_CHARS
MAX_QUESTIONS = 8              # jev_platform.ask.MAX_QUESTIONS
MAX_SCOUT_FILES = 255          # jev_platform.scout.MAX_SCOUT_FILES
RESERVE_USD = 0.002688         # jev_platform reserves this per attempt (64,000 tokens at the list price)
# Text the estate's boundary refuses even when approved. Checked here so a plan fails early.
_REFUSED = re.compile(r"\biicrc\b|standards australia", re.I)
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")
_SAFE_CARD = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*\.md$")


def _slug(text):
    return _SAFE.sub("-", text).strip("-") or "all"


def _refuse_link(root, *parts):
    """Refuse a link anywhere on the way from root to a card folder. A link planted where a card
    folder belongs would carry the cards to wherever it points."""
    path = root
    for part in parts:
        path = os.path.join(path, part)
        if os.path.islink(path):
            raise ValueError(f"{path} is a link, not a folder; the plan does not write through links. "
                             "Remove the link or choose another --out folder")
    return path


def _real_folder(root, *parts):
    """Make (if needed) and return a folder inside root, refusing a link on the way."""
    path = _refuse_link(root, *parts)
    os.makedirs(path, exist_ok=True)
    return path


def _earlier_cards(out_dir, plan_path):
    """The card files the PREVIOUS plan in this folder listed, as {path: folder}. Only what that
    plan.json says the tool wrote is ever a candidate for removal: if it is missing, unreadable or
    not a plan of this tool, nothing is. Names are rebuilt from the last two parts of each listed
    path, and anything that is not a plain <folder>/<name>.md of the tool's own spelling is ignored."""
    try:
        earlier = shapes.load_json_bytes(plan_path)[0]
    except (OSError, ValueError):
        return {}
    if not isinstance(earlier, dict) or earlier.get("schema") != SCHEMA:
        return {}
    found = {}
    for st in shapes.items(earlier.get("states")):
        for card in shapes.items(st.get("cards")):
            path = card.get("path")
            parts = path.split("/") if isinstance(path, str) else []
            if len(parts) >= 2 and _slug(parts[-2]) == parts[-2] and parts[-2] not in (".", "..") \
                    and _SAFE_CARD.match(parts[-1]):
                found[os.path.join(out_dir, "cards", parts[-2], parts[-1])] = os.path.join(out_dir, "cards", parts[-2])
    return found


def _remove_earlier_cards(earlier, keep):
    """Remove the earlier plan's cards that the new plan does not write again, then each folder
    that held them if it is now empty. Nothing else is touched. Returns how many cards went."""
    removed = 0
    for path in earlier:
        if path in keep:
            continue
        try:
            if os.path.isfile(path) or os.path.islink(path):
                os.remove(path)
                removed += 1
        except OSError:
            pass
    for folder in {f for f in earlier.values()}:
        try:
            os.rmdir(folder)                 # fails, harmlessly, unless it is empty
        except OSError:
            pass
    return removed


def decision_states(world, sim=None, top=None):
    """States where a person chooses among two or more options, busiest first."""
    out = []
    for s, row in enumerate(world.options):
        if world.by_world[s] or sum(op.weight > 0 for op in row) < 2:
            continue
        traffic = (sim or {}).get("states", {}).get(world.state_ids[s], {}).get("journeys", 0)
        out.append((-traffic, s))
    out.sort()
    return [s for _, s in out][:top]


def _sigs(world, p, s):
    """Every combination of the trait values that matter at state s, for persona p."""
    combos = [[]]
    for a in world.rel_axes[s]:
        live = [v for v, cum, prev in zip(world.axis_values[a], world.personas[p].axis_cum[a],
                                          [0.0] + world.personas[p].axis_cum[a][:-1]) if cum > prev]
        combos = [c + [(a, v)] for c in combos for v in live]
    return combos


def card_text(world, p, s, pairs):
    """The card Jev reads. Built only from the world file; deterministic."""
    per = world.personas[p]
    lines = [f"PERSON: {per.label}."]
    if per.about:
        lines.append(per.about.strip())
    for a, v in pairs:
        lines.append(f"- {world.phrases.get(v, f'{world.axes[a]}: {v}')}")
    lines += ["", f"SCREEN: {world.titles[s]}."]
    if world.context[s]:
        lines.append(world.context[s].strip())
    lines += ["", "OPTIONS, AND WHAT EACH LEADS TO (worked out from the product's rules):"]
    for op in world.options[s]:
        if op.weight <= 0:
            continue
        leads = op.consequence.strip() or f"Next: {world.titles[op.to]}."
        lines.append(f"- {op.id}: {op.label}. {leads}")
    return "\n".join(lines) + "\n"


def templates(world, s):
    """One choice template per rotation of the option order. Returns (ids, questions, orders)."""
    opts = [op for op in world.options[s] if op.weight > 0]
    ids, qs, orders = [], {}, []
    for r in range(min(len(opts), MAX_QUESTIONS)):
        order = opts[r:] + opts[:r]
        tid = f"pg-{_slug(world.state_ids[s])}-r{r}"
        q = {"type": "choice", "question": QUESTION, "state": ["content"],
             "options": {op.id: op.label for op in order}}
        ids.append(tid)
        qs[tid] = q
        orders.append([op.id for op in order])
    return ids, qs, orders


def plan(world, out_dir, repo_prefix, sim=None, top=None, usd_per_mtok=0.042):
    """Write cards and a manifest proposal under out_dir. Returns the plan dict.

    repo_prefix is out_dir as it will be named inside the product repository, for example
    "proving-ground/jev". Paths in the plan and the proposal use it.
    """
    os.makedirs(out_dir, exist_ok=True)
    # Every card folder is checked before anything is read, written or removed, so a refused plan
    # leaves the folder exactly as it was.
    _refuse_link(out_dir, "cards")
    for s_ in decision_states(world, sim, top):
        _refuse_link(out_dir, "cards", _slug(world.state_ids[s_]))
    plan_path, manifest_path = os.path.join(out_dir, "plan.json"), os.path.join(out_dir, "manifest-proposal.json")
    shapes.ready_to_save(plan_path, manifest_path)     # before the first card is written
    # The plan is saved last and is what jev-ingest reads. An earlier plan in this folder stops
    # matching once the first card is rewritten, so it goes first: a run that stops partway
    # leaves no plan, never an old plan beside new cards.
    earlier = _earlier_cards(out_dir, plan_path)         # read before the plan goes
    if os.path.lexists(plan_path):
        os.remove(plan_path)
    problems, files, questions, states, written = [], {}, {}, [], set()
    chars = 0
    slug_owner = {}
    for s in decision_states(world, sim, top):
        sid = world.state_ids[s]
        # A card's folder, its glob and its question ids are named from the state's slug. Two
        # states with one slug would write over each other's cards, so the second is refused.
        if _slug(sid) in slug_owner:
            problems.append(f"{sid}: shares the same file name '{_slug(sid)}' with state "
                            f"{slug_owner[_slug(sid)]}; rename one in the world file")
            continue
        slug_owner[_slug(sid)] = sid
        ids, qs, orders = templates(world, s)
        for tid, q in qs.items():
            sent = json.dumps({"type": "choice", "instructions": q["question"], "criteria": q["options"]})
            if len(sent) > MAX_TEMPLATE_CHARS:
                problems.append(f"{sid}: question {tid} is {len(sent)} characters; the limit is "
                                f"{MAX_TEMPLATE_CHARS}. Shorten the option labels.")
            if _REFUSED.search(sent):
                problems.append(f"{sid}: question {tid} contains text the Jev boundary refuses")
        questions.update(qs)
        cards = []
        for p in range(len(world.personas)):
            if s not in world.reach(world.personas[p].start, weighted_only=True):
                continue
            for pairs in _sigs(world, p, s):
                values_by_axis = dict(pairs)
                sig = world.sig(s, values_by_axis)
                name = f"{world.personas[p].id}__{_slug(sig)}.md"
                rel = f"{repo_prefix}/cards/{_slug(sid)}/{name}"
                text = card_text(world, p, s, pairs)
                if rel in files:
                    problems.append(f"{rel}: two cards would share the same file name; "
                                    f"rename a persona, an axis or a value in the world file")
                    continue
                if _REFUSED.search(text):
                    problems.append(f"{rel}: contains text the Jev boundary refuses (a standards body's name)")
                full = os.path.join(_real_folder(out_dir, "cards", _slug(sid)), name)
                shapes.save_text(full, text)
                written.add(full)
                files[rel] = hashlib.sha256(text.encode("utf-8")).hexdigest()
                chars += len(text) + sum(len(json.dumps(q)) for q in qs.values())
                cards.append({"path": rel, "persona": world.personas[p].id, "sig": sig,
                              "key": world.policy_key(p, s, values_by_axis)})
        if len(cards) > MAX_SCOUT_FILES:
            problems.append(f"{sid}: {len(cards)} cards; one scout run takes at most {MAX_SCOUT_FILES}")
        states.append({"state": sid, "glob": f"{repo_prefix}/cards/{_slug(sid)}/*.md", "templates": ids,
                       "orders": orders, "cards": cards,
                       "max_usd": round(len(cards) * RESERVE_USD + 0.01, 4)})
    removed = _remove_earlier_cards(earlier, written)
    n_cards = sum(len(st["cards"]) for st in states)
    tokens = int(chars / 3) + 1                       # deliberately high: about 4 characters a token
    out = {
        "schema": SCHEMA, "product": world.product, "world_sha256": world.sha256,
        "made": shapes.utc_now(),
        "states": states, "problems": problems, "removed_stale_cards": removed,
        "totals": {
            "states": len(states), "cards": n_cards,
            "questions": sum(len(st["cards"]) * len(st["templates"]) for st in states),
            "tokens_estimate": tokens,
            "usd_per_million_tokens": usd_per_mtok,
            "usd_estimate": round(tokens * usd_per_mtok / 1e6, 6),
            "usd_reserve_needed": round(n_cards * RESERVE_USD, 4),
        },
    }
    shapes.save(manifest_path, {"files": files, "questions": questions}, sort_keys=True)
    shapes.save(plan_path, out)     # last: jev-ingest reads the plan, so it exists only once complete
    return out


def ingest(world, plan_doc, answer_docs, max_spread=0.25):
    """Turn scout outputs into policy cells. Returns (policy cells, report).

    answer_docs are the parsed JSON objects `jev_platform scout` printed. A card becomes a
    policy cell only if every rotation answered and the rotations agree within max_spread.
    """
    if not isinstance(plan_doc, dict) or plan_doc.get("product") != world.product \
            or (world.sha256 and plan_doc.get("world_sha256") != world.sha256):
        raise ValueError("the plan was made for another product or another version of the map; "
                         "make a new plan from this map")
    if not isinstance(answer_docs, list) or not all(isinstance(d, dict) and isinstance(d.get("results", []), list)
                                                     and all(isinstance(r, dict) for r in d.get("results", []))
                                                     for d in answer_docs):
        raise ValueError("each answers file must be an object whose results are a list of objects")
    seen_paths = set()
    by_path, order_of = {}, {}
    for st in plan_doc["states"]:
        if st.get("state") not in world.sidx or not set(st["orders"][0]) <= \
                {op.id for op in world.options[world.sidx[st["state"]]]}:
            raise ValueError(f"the plan asks about {st.get('state')!r} options the map does not have; "
                             "make a new plan from this map")
        for tid, order in zip(st["templates"], st["orders"]):
            order_of[tid] = order
        for card in st["cards"]:
            by_path[card["path"]] = (card, st)
    cells, report = {}, {"written": [], "unstable": [], "unavailable": [], "does_not_fit": [],
                         "unknown_paths": [], "actual_usd": 0.0}
    now = shapes.utc_now()
    for doc in answer_docs:
        usd = doc.get("actual_usd", 0)
        if usd is None:
            usd = 0
        if not shapes.nonneg(usd):
            raise ValueError(f"actual_usd must be a spend of 0 or more, not {usd!r}")
        report["actual_usd"] += float(usd)
        for res in doc.get("results", []):
            if res.get("path") in seen_paths:
                raise ValueError(f"card {res.get('path')!r} is answered twice across the answers files; "
                                 "give each card's answer once")
            seen_paths.add(res.get("path"))
            hit = by_path.get(res.get("path"))
            if not hit:
                report["unknown_paths"].append(res.get("path"))
                continue
            card, st = hit
            answers = res.get("answers")
            if not isinstance(answers, dict) or set(answers) != set(st["templates"]):
                report["unavailable"].append({"key": card["key"], "reason": res.get("unavailable", "incomplete")})
                continue
            ids = st["orders"][0]
            vectors, others = [], []
            usable = all(isinstance(answers[tid], dict) and isinstance(answers[tid].get("probabilities", {}), dict)
                         and all(shapes.share(v) for v in answers[tid].get("probabilities", {}).values())
                         for tid in st["templates"])
            if not usable:
                report["unavailable"].append({"key": card["key"],
                                              "reason": "a rotation gave a probability that is not a share from 0 to 1"})
                continue
            for tid in st["templates"]:
                probs = answers[tid].get("probabilities", {})
                kept = [max(0.0, float(probs.get(i, 0.0))) for i in ids]
                total = sum(kept)
                others.append(max(0.0, float(probs.get("other", 0.0))))
                vectors.append([k / total for k in kept] if total > 0 else None)
            if any(v is None for v in vectors):
                report["unavailable"].append({"key": card["key"], "reason": "a rotation gave no usable probabilities"})
                continue
            other = sum(others) / len(others)
            spread = max(max(v[i] for v in vectors) - min(v[i] for v in vectors) for i in range(len(ids)))
            tops = {max(range(len(ids)), key=lambda i: v[i]) for v in vectors}
            mean = [sum(v[i] for v in vectors) / len(vectors) for i in range(len(ids))]
            row = {"key": card["key"], "spread": round(spread, 4), "flips": len(tops) > 1, "other": round(other, 4)}
            if other > 0.5:
                report["does_not_fit"].append(row)   # Jev expects something the map does not offer
                continue
            if spread > max_spread:
                report["unstable"].append(row)
                continue
            floored = [max(m, FLOOR) for m in mean]
            total = sum(floored)
            probs = {op.id: 0.0 for op in world.options[world.sidx[st["state"]]]}   # options never asked stay at 0
            probs.update({i: round(f / total, 6) for i, f in zip(ids, floored)})
            cells[card["key"]] = {
                "p": probs,
                "source": "jev", "n": len(vectors), "spread": round(spread, 4), "other": round(other, 4),
                "model": str(res.get("model", "unknown")), "at": now,
                "note": "advisory: Jev's reading of this person, not observed behaviour",
            }
            report["written"].append(row)
    return cells, report


def merge_policy(policy, product, cells):
    """Add cells to a policy document, never overwriting observed behaviour with a Jev answer."""
    policy = check_policy(policy, product) or {"schema": POLICY_SCHEMA, "product": product, "cells": {}}
    kept = 0
    for key, cell in cells.items():
        if policy["cells"].get(key, {}).get("source") == "observed" and cell["source"] != "observed":
            kept += 1
            continue
        policy["cells"][key] = cell
    return policy, kept
