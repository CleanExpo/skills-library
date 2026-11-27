import json
import subprocess
import sys

thread, report, branch_note = sys.argv[1], sys.argv[2], sys.argv[3]
r = json.load(open(report))
lines = [f"Independent Codex review of {branch_note} at {r.get('head_sha')}: {r.get('verdict')}, "
         f"{len(r.get('blocking_findings', []))} blocking findings. Full report: {report} (read every reproduction).",
         'Fix all of them on the same branch under the same rules as your brief; prove each new test fails on its planted '
         'defect; re-run your full Done verify; reply DONE <branch> <head sha> with finding -> fix -> test -> mutation result.', '']
for i, b in enumerate(r.get('blocking_findings', []), 1):
    lines.append(f"{i}. {b.get('id') or b.get('title')} ({b.get('file')}:{b.get('line')}): {str(b.get('reproduction') or b.get('why_it_matters') or b.get('evidence') or '')[:600]}")
    lines.append(f"   Suggested fix: {str(b.get('suggested_fix'))[:400]}")
msg = '\n'.join(lines)
out = subprocess.run(['room-cli', 'thread', 'tell', thread, msg], capture_output=True, text=True)
if out.returncode != 0:
    out = subprocess.run(['room-cli', 'thread', 'queue', 'create', thread, msg], capture_output=True, text=True)
print(thread, out.returncode, out.stdout.strip()[-120:], out.stderr.strip()[-200:])
