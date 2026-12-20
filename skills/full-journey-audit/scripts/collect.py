#!/usr/bin/env python3
"""Turn a lane's raw journey rows into the lane results file matrix.py judges.

Records who tested (lane, vendor, model), where (environment, base URL) and what (the
commit), so a pass can be tied to the exact live build.

Usage:
  collect.py --raw docs/journeys/results/raw-<lane>.jsonl --lane cursor --vendor cursor \
             --model <model the provider reported> --environment production \
             --sha <commit the base URL serves> --base-url https://... \
             --out docs/journeys/results/<lane>.json
"""
import argparse, json, datetime as dt, sys
from pathlib import Path
a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
for f in ("raw", "lane", "vendor", "model", "environment", "sha", "base-url", "out"):
    a.add_argument("--" + f, required=f not in ("model",))
x = a.parse_args()
rows = [json.loads(l) for l in Path(x.raw).read_text().splitlines() if l.strip()]
if not rows:
    print("no journey rows: nothing ran, which is not a pass", file=sys.stderr); sys.exit(1)
Path(x.out).write_text(json.dumps({"lane": x.lane, "vendor": x.vendor, "model": x.model, "environment": x.environment,
    "sha": x.sha, "base_url": x.base_url, "collected_at": dt.datetime.now(dt.timezone.utc).isoformat(), "journeys": rows}, indent=1))
print(f"{x.lane}: {len(rows)} rows, {sum(r['status']=='pass' for r in rows)} pass, {sum(r['status']=='fail' for r in rows)} fail")
