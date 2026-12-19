#!/usr/bin/env python3
"""Detect launchd jobs that are installed (plist present) but not loaded.

Exit 0: every expected job is loaded. Exit 1: at least one job is installed but
not loaded, or a plist is unreadable. Exit 2: launchctl or the plist folder could
not be read (fail closed; never report clean on a read failure).
Installed, loaded jobs whose last exit status is non-zero are warnings only.
"""
import argparse
import json
import os
import plistlib
import re
import subprocess
import sys

DEFAULT_PREFIXES = ["com.unite.", "com.cleanexpo.", "in.unitegroup.", "com.unitegroup.", "com.unite-group."]
DEFAULT_DIR = os.path.expanduser("~/Library/LaunchAgents")


class LaunchctlError(Exception):
    pass


def run_launchctl(args):
    try:
        p = subprocess.run(["launchctl"] + args, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        raise LaunchctlError(f"launchctl {' '.join(args)}: {e}")
    if p.returncode != 0:
        raise LaunchctlError(f"launchctl {' '.join(args)} exited {p.returncode}: {p.stderr.strip()}")
    return p.stdout


def parse_list(text):
    """Return {label: last_exit_status_or_None}. Raises on unrecognised output."""
    lines = text.splitlines()
    if not lines or not re.match(r"^PID\s+Status\s+Label\s*$", lines[0].strip()):
        raise LaunchctlError("unrecognised `launchctl list` output (no header)")
    out = {}
    for ln in lines[1:]:
        parts = ln.split(None, 2)
        if not parts:
            continue
        if len(parts) != 3:
            raise LaunchctlError(f"not a launchd row in `launchctl list`: {ln!r}")
        status = int(parts[1]) if re.fullmatch(r"-?\d+", parts[1]) else None
        out[parts[2].strip()] = status
    return out


def parse_disabled(text):
    """Return {label: True(disabled)/False(enabled)} from print-disabled output."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2 or lines[0] != "disabled services = {" or lines[-1] != "}":
        raise LaunchctlError("unrecognised `launchctl print-disabled` output")
    out = {}
    for ln in lines[1:-1]:
        m = re.fullmatch(r'"([^"]+)"\s*=>\s*(enabled|disabled)', ln)
        if not m:
            raise LaunchctlError(f"unrecognised `launchctl print-disabled` entry: {ln!r}")
        out[m.group(1)] = m.group(2) == "disabled"
    return out


def scan_plists(plist_dir, prefixes):
    """Return (jobs, malformed). jobs: [{label, path, plist_disabled}]."""
    jobs, malformed, seen = [], [], set()
    for name in sorted(os.listdir(plist_dir)):
        if not name.endswith(".plist"):
            continue
        path = os.path.join(plist_dir, name)
        try:
            with open(path, "rb") as f:
                data = plistlib.load(f)
            if "Label" not in data and not any(name.startswith(p) for p in prefixes):
                continue            # readable, not ours: some vendors leave an empty plist behind
            label = data["Label"]
            if not isinstance(label, str):
                raise ValueError("Label is not a string")
        except Exception as e:  # unreadable: its label is unknown, so any file name counts
            malformed.append({"path": path, "error": f"{type(e).__name__}: {e}"})
            continue
        if label not in seen and any(label.startswith(p) for p in prefixes):
            seen.add(label)
            jobs.append({"label": label, "path": path, "plist_disabled": bool(data.get("Disabled"))})
    return jobs, malformed


def check(plist_dir, prefixes, list_text, disabled_text):
    loaded = parse_list(list_text)
    overrides = parse_disabled(disabled_text)
    jobs, malformed = scan_plists(plist_dir, prefixes)
    ok, missing, skipped, warnings = [], [], [], []
    for j in jobs:
        label = j["label"]
        disabled = overrides.get(label, j["plist_disabled"])
        if disabled:
            skipped.append(label)
        elif label in loaded:
            ok.append(label)
            if loaded[label] not in (0, None):
                warnings.append({"label": label, "last_exit_status": loaded[label]})
        else:
            missing.append(label)
    code = 1 if (missing or malformed) else 0
    return code, {"loaded": ok, "not_loaded": missing, "skipped_disabled": skipped,
                  "malformed": malformed, "warnings": warnings}


def label_prefix(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("a label prefix cannot be empty (it would match every job)")
    return value


def main(argv=None, runner=run_launchctl):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", default=DEFAULT_DIR)
    ap.add_argument("--prefix", action="append", type=label_prefix, help="label prefix (repeatable); default set if omitted")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    prefixes = a.prefix or DEFAULT_PREFIXES
    try:
        list_text = runner(["list"])
        disabled_text = runner(["print-disabled", f"gui/{os.getuid()}"])
        code, res = check(a.dir, prefixes, list_text, disabled_text)
    except (LaunchctlError, OSError) as e:
        res = {"error": str(e)}
        code = 2
    if a.json:
        print(json.dumps({"exit": code, **res}, indent=2))
    elif code == 2:
        print(f"UNKNOWN: cannot read launchd state: {res['error']}")
    else:
        for l in res["not_loaded"]:
            print(f"FAIL installed-but-not-loaded: {l}")
        for m in res["malformed"]:
            print(f"FAIL malformed plist: {m['path']} ({m['error']})")
        for w in res["warnings"]:
            print(f"WARN {w['label']} last exit status {w['last_exit_status']}")
        print(f"{len(res['loaded'])} loaded, {len(res['not_loaded'])} not loaded, "
              f"{len(res['skipped_disabled'])} disabled-skipped, {len(res['malformed'])} malformed")
    return code


if __name__ == "__main__":
    sys.exit(main())
