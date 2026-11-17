#!/usr/bin/env python3
"""Ask Mission Control when it last heard this machine's heartbeat, and stamp a local file with that time.

The tick's watchdog reads a heartbeat FILE. The machine's own heartbeat log is written only on
failure, so its age proves nothing. The server's `last_seen` for this host is the real answer:
this script sets the modification time of `<OPS_DIR>/fleet-heartbeat.txt` to it. If the server
cannot be asked, or does not list the host, the file is left alone, so it grows stale and the
watchdog alerts. A failed read never looks like a fresh heartbeat.

The key comes from a wrapper command on stdout and goes to curl on stdin. It is never printed,
never an argument and never written to disk here.

  python3 fleet_probe.py --dir OPS_DIR --url BASE_URL --host HOSTNAME --key-cmd /path/to/wrapper
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

TIMEOUT = 20


def read_key(key_cmd: str) -> str:
    done = subprocess.run([key_cmd], capture_output=True, text=True, timeout=TIMEOUT)
    key = done.stdout.strip()
    if done.returncode != 0 or not key:
        raise RuntimeError(f"key wrapper failed (exit {done.returncode}): {done.stderr.strip()[:160]}")
    return key


def fetch_fleet(url: str, key: str) -> dict:
    config = (f'url = "{url.rstrip("/")}/api/mesh/fleet"\nheader = "X-Pi-CEO-Secret: {key}"\n'
              f'silent\nfail\nmax-time = {TIMEOUT}\n')
    done = subprocess.run(["/usr/bin/curl", "-K", "-"], input=config, capture_output=True,
                          text=True, timeout=TIMEOUT + 5)
    if done.returncode != 0:
        raise RuntimeError(f"fleet read failed (curl exit {done.returncode})")
    return json.loads(done.stdout)


def parse_time(text: str) -> datetime:
    stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def atomic_write(path: Path, text: str) -> None:
    handle, temp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    with os.fdopen(handle, "w") as out:
        out.write(text)
    os.replace(temp, path)


def stamp(ops_dir: Path, host: str, fleet: dict, now: datetime) -> dict:
    """Write fleet-machines.json; touch fleet-heartbeat.txt to the host's last_seen. Returns a summary."""
    machines = []
    for row in fleet.get("machines") or []:
        if not isinstance(row, dict) or not isinstance(row.get("last_seen"), str):
            continue
        try:
            seen = parse_time(row["last_seen"])
        except ValueError:
            continue
        machines.append({"host": str(row.get("host")), "status": str(row.get("status")),
                         "last_seen": seen.isoformat(), "age_seconds": int((now - seen).total_seconds())})
    summary = {"checked_at": now.isoformat(), "host": host, "host_found": False, "machines": machines}
    mine = [m for m in machines if m["host"] == host]  # exact name only; no case-folding
    if len(mine) == 1:
        summary["host_found"] = True
        beat = ops_dir / "fleet-heartbeat.txt"
        seen_at = parse_time(mine[0]["last_seen"]).timestamp()
        if not beat.exists():
            atomic_write(beat, "Modification time = Mission Control's last_seen for this machine.\n")
        os.utime(beat, (seen_at, seen_at))
    atomic_write(ops_dir / "fleet-machines.json", json.dumps(summary, indent=1) + "\n")
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--key-cmd", required=True)
    args = parser.parse_args(argv)
    ops_dir = Path(args.dir)
    ops_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    try:
        summary = stamp(ops_dir, args.host, fetch_fleet(args.url, read_key(args.key_cmd)), now)
    except Exception as exc:  # any failure leaves the heartbeat file untouched, and says so
        atomic_write(ops_dir / "fleet-machines.json", json.dumps(
            {"checked_at": now.isoformat(), "host": args.host, "host_found": False, "machines": [],
             "error": str(exc)[:200]}, indent=1) + "\n")
        print(f"fleet probe FAILED: {str(exc)[:200]}", file=sys.stderr)
        return 1
    if not summary["host_found"]:
        print(f"fleet probe: host {args.host!r} is not in Mission Control's list", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
