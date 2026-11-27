"""Done criterion C3: dry-run `conveyor status` over the seeded queue lists all 8 seeded branches
and writes latest.md, with the conveyor in dry-run mode."""
import subprocess
import sys
from pathlib import Path

K = Path(__file__).resolve().parent.parent / "scripts" / "conveyor.py"
LATEST = Path.home() / ".local/state/carsi-conveyor/latest.md"
SEEDED = ["fix/industry-faq-licence-v2", "feat/seo-app-ready-v2", "fix/ccw-venues-event-markup",
          "feat/review-request-email-v2", "fix/lms-admin-db-role-only", "feat/ecosystem-coming-soon",
          "feat/designations-live-v2", "fix/socials-connected-gamification-licence"]

mode = subprocess.run([sys.executable, str(K), "mode"], capture_output=True, text=True).stdout.strip()
if mode != "dry-run":
    sys.exit(f"mode is {mode!r}, not dry-run")
if LATEST.exists():
    LATEST.unlink()  # prove THIS run writes it
r = subprocess.run([sys.executable, str(K), "status"], capture_output=True, text=True)
if r.returncode != 0:
    sys.exit(f"status exit {r.returncode}: {r.stderr[-300:]}")
text = LATEST.read_text() if LATEST.exists() else ""
missing = [b for b in SEEDED if f"| {b} |" not in text or f"| {b} |" not in r.stdout]
if missing:
    sys.exit(f"missing from status/latest.md: {missing}")
if "mode dry-run" not in text:
    sys.exit("latest.md does not say mode dry-run")
print(f"ok: {len(SEEDED)} seeded branches in status and latest.md, mode dry-run")
