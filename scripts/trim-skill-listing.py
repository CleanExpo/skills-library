#!/usr/bin/env python3
"""Keep the model-visible skill listing inside its character budget.

The problem it solves
---------------------
Claude Code caps the skill listing sent to the model:

    budget_chars = context_window_tokens * 4 * skillListingBudgetFraction

Default fraction is 0.01, so a 1M-token window allows 40,000 chars. Over that,
Claude Code truncates descriptions and logs a warning nobody reads. Bundled
skills keep their FULL entry; the leftover is divided among everything else -
so the estate's own skills are the ones that get cut, and a skill whose
description is cut cannot be routed to. Silent capability loss, not an error.

The fix
-------
skills/index.md is the router: it maps an intent to a canonical entry point,
and "the entry point dispatches its own sub-skills - never invoke sub-skills
directly". A sub-skill therefore does not need a model-visible description.
This marks every estate skill that index.md does NOT name as "name-only":
still listed, still invocable by an entry point, but costing its name instead
of its full description.

Bundled and plugin skills are never touched - Claude Code already protects
them, and they are meant to be model-discovered by description.

Recomputes from index.md every run, so it stays correct as skills are added.

Usage:  trim-skill-listing.py            # report only
        trim-skill-listing.py --apply    # write settings.json
        trim-skill-listing.py --revert   # remove the overrides this wrote
"""
import json
import os
import re
import shutil
import sys

HOME = os.path.expanduser("~")
SETTINGS = os.path.join(HOME, ".claude", "settings.json")
SKILLS = os.path.join(HOME, ".claude", "skills")
ROUTER = os.path.join(SKILLS, "index.md")
PLUGINS = os.path.join(HOME, ".claude", "plugins")
DESC_CAP = 1536
MODE = "name-only"


def router_names():
    """Entry points the router names, taken from its backticked identifiers."""
    with open(ROUTER, encoding="utf-8", errors="replace") as fh:
        txt = fh.read()
    return {m.group(1) for m in re.finditer(r"`([a-z0-9][a-z0-9:_-]{2,60})`", txt)}


def scan(root):
    out = []
    for dirpath, _dirs, files in os.walk(root):
        if "SKILL.md" not in files:
            continue
        try:
            with open(os.path.join(dirpath, "SKILL.md"), encoding="utf-8",
                      errors="replace") as fh:
                t = fh.read(20000)
        except OSError:
            continue
        de = re.search(r"^description:\s*(.+?)$", t, re.M)
        if not de:
            continue
        nm = re.search(r"^name:\s*(.+?)$", t, re.M)
        wh = re.search(r"^whenToUse:\s*(.+?)$", t, re.M)
        name = (nm.group(1).strip() if nm else os.path.basename(dirpath)).strip('"\'')
        desc = de.group(1).strip().strip('"\'')
        if wh:
            desc += " - " + wh.group(1).strip().strip('"\'')
        if len(desc) > DESC_CAP:
            desc = desc[:DESC_CAP - 1] + "…"
        out.append((name, len("- " + name + ": " + desc), len("- " + name)))
    return out


def write_settings(settings):
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2)
        fh.write("\n")
    with open(tmp, encoding="utf-8") as fh:      # prove it re-parses
        json.load(fh)
    shutil.copy2(SETTINGS, SETTINGS + ".bak-skill-trim")
    os.replace(tmp, SETTINGS)


def main(argv):
    apply_it = "--apply" in argv
    revert = "--revert" in argv

    with open(SETTINGS, encoding="utf-8") as fh:
        settings = json.load(fh)

    if revert:
        removed = len(settings.pop("skillOverrides", {}))
        write_settings(settings)
        print("removed %d skillOverrides entries" % removed)
        return 0

    routed = router_names()
    estate = scan(SKILLS)
    bundled = scan(PLUGINS) if os.path.isdir(PLUGINS) else []

    targets = sorted({n for n, _f, _s in estate if n not in routed})
    total = sum(f for _n, f, _s in estate + bundled) + max(0, len(estate + bundled) - 1)
    saved = sum(f - s for n, f, s in estate if n not in routed)

    frac = settings.get("skillListingBudgetFraction", 0.01)
    print("router entry points     : %d" % len(routed))
    print("estate skills           : %d  (%d not named by the router)"
          % (len(estate), len(targets)))
    print("bundled/plugin skills   : %d  (never touched)" % len(bundled))
    print("listing now             : %d chars" % total)
    print("listing after trim      : %d chars" % (total - saved))
    for win in (1_000_000, 200_000):
        budget = int(win * 4 * frac)
        verdict = "FITS" if (total - saved) <= budget else "still over"
        print("  %-8s window, fraction %-5s -> budget %-7d  %s"
              % ("%dk" % (win // 1000), frac, budget, verdict))

    if not apply_it:
        print("\nreport only. re-run with --apply to write settings.json")
        return 0

    settings["skillOverrides"] = {n: MODE for n in targets}
    write_settings(settings)
    print("\napplied: %d skills set to %s" % (len(targets), MODE))
    print("revert : trim-skill-listing.py --revert")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as exc:
        sys.stderr.write("trim-skill-listing: %s\n" % exc)
        sys.exit(1)
