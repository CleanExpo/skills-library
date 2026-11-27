"""Done criterion C4: exactly one loop with this name exists, it is disabled, and it runs loop_tick.sh.
Reads `room-cli automation list --json` on stdin; a failed or empty read fails (never a pass)."""
import json
import subprocess
import sys

name = sys.argv[1]
rows = json.load(sys.stdin)
rows = rows.get("automations", rows) if isinstance(rows, dict) else rows
if not rows:
    sys.exit("no loops listed: the read proves nothing")
match = [a for a in rows if a.get("name") == name]
if len(match) != 1:
    sys.exit(f"expected one loop named {name}, found {len(match)}")
a = match[0]
if a.get("enabled") is not False:
    sys.exit(f"{a['id']} is enabled")
show = subprocess.run(["room-cli", "automation", "show", a["id"], "--project", "proj_rtfid74dbw"],
                      capture_output=True, text=True)
if "*/15 * * * *" not in show.stdout or "loop_tick.sh" not in show.stdout or "Mode:      script" not in show.stdout:
    sys.exit("loop does not run loop_tick.sh as a script every 15 minutes:\n" + show.stdout)
print(f"ok {a['id']} disabled, script loop_tick.sh, every 15 min")
