"""Locked tests for full-journey-audit scripts. Run: python3 -m unittest discover -s tests (from the skill folder)."""
import json, subprocess, sys, tempfile, unittest
from pathlib import Path
HERE = Path(__file__).parent; SCRIPTS = HERE.parent / "scripts"

def inv():
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "i.json"
        subprocess.run([sys.executable, SCRIPTS / "inventory.py", HERE / "fixture-app", "--out", out], check=True, capture_output=True)
        return json.loads(out.read_text())

def gate(rows, files=()):
    with tempfile.TemporaryDirectory() as d:
        for f in files:
            (Path(d) / f).parent.mkdir(parents=True, exist_ok=True); (Path(d) / f).write_text("x")
        m = Path(d) / "m.json"; m.write_text(json.dumps({"app": "t", "rows": rows}))
        return subprocess.run([sys.executable, SCRIPTS / "matrix.py", m], capture_output=True, text=True)

GOOD = {"id": "J-01", "journey": "home -> save", "linear": "T-1", "viewports": ["desktop", "tablet", "mobile"],
        "claude": {"result": "pass", "evidence": "e/c.txt", "model": "claude-opus-5-5"},
        "cursor": {"result": "pass", "evidence": "e/x.txt", "model": "grok-4.7-high"},
        "prod": {"result": "pass", "evidence": "e/p.png"}}
FILES = ("e/c.txt", "e/x.txt", "e/p.png")

class Inventory(unittest.TestCase):
    def test_pages_and_api_found(self):
        k = {(r["kind"], r["route"]) for r in inv()["rows"]}
        for p in ("/", "/dashboard", "/settings"):
            self.assertIn(("page", p), k)
        self.assertIn(("api", "/api/save"), k)
    def test_orphan_link_to_missing_page(self):
        self.assertIn(("orphan_link", "/billing"), {(r["kind"], r["route"]) for r in inv()["rows"]})
    def test_unlinked_page(self):
        k = {(r["kind"], r["route"]) for r in inv()["rows"]}
        self.assertNotIn(("unlinked_page", "/about"), k)      # linked from a nav array (href: '/about')
        self.assertNotIn(("unlinked_page", "/settings"), k)   # reached by router.push
    def test_page_with_no_way_in_is_unlinked(self):
        (HERE / "fixture-app/app/lonely").mkdir(exist_ok=True)
        (HERE / "fixture-app/app/lonely/page.tsx").write_text("export default function L(){return null}")
        self.assertIn(("unlinked_page", "/lonely"), {(r["kind"], r["route"]) for r in inv()["rows"]})
    def test_public_static_file_not_orphan(self):
        self.assertNotIn(("orphan_link", "/pack.json"), {(r["kind"], r["route"]) for r in inv()["rows"]})
    def test_placeholders_and_dead_links(self):
        s = inv()["summary"]
        self.assertGreaterEqual(s.get("placeholder", 0), 2); self.assertEqual(s.get("dead_link"), 1)
    def test_form_and_integration(self):
        rows = inv()["rows"]
        self.assertTrue(any(r["kind"] == "form" for r in rows))
        self.assertTrue(any(r["kind"] == "integration" and r["details"] == "stripe" for r in rows))

    def test_input_placeholder_attr_is_not_a_placeholder(self):
        self.assertFalse(any(r["kind"] == "placeholder" and "contact" in r["file"] for r in inv()["rows"]))
    def test_test_files_ignored(self):
        self.assertFalse(any(".test." in r["file"] for r in inv()["rows"]))
    def test_template_links_not_orphans(self):
        self.assertFalse(any(r["kind"] == "orphan_link" and "industries" in r["route"] for r in inv()["rows"]))

    def test_link_to_route_handler_not_orphan(self):
        self.assertNotIn(("orphan_link", "/feed.xml"), {(r["kind"], r["route"]) for r in inv()["rows"]})

class Gate(unittest.TestCase):
    def test_all_proven_passes(self):
        self.assertEqual(gate([GOOD], FILES).returncode, 0)
    def test_self_approval_fails(self):
        r = dict(GOOD, cursor={"result": "pass", "evidence": "e/x.txt", "model": "claude-sonnet-5-5"})
        p = gate([r], FILES); self.assertEqual(p.returncode, 1); self.assertIn("self-approval", p.stdout)
    def test_auto_or_unnamed_model_fails(self):
        for m in ("auto", "", None):
            r = dict(GOOD, cursor={"result": "pass", "evidence": "e/x.txt", "model": m})
            p = gate([r], FILES); self.assertEqual(p.returncode, 1, m); self.assertIn("model not named", p.stdout)
    def test_missing_evidence_file_fails(self):
        self.assertEqual(gate([GOOD], FILES[:2]).returncode, 1)
    def test_missing_mobile_fails(self):
        self.assertEqual(gate([dict(GOOD, viewports=["desktop", "tablet"])], FILES).returncode, 1)
    def test_unresolved_disagreement_fails(self):
        self.assertEqual(gate([dict(GOOD, disagreements=[{"topic": "x"}])], FILES).returncode, 1)
    def test_blocked_with_owner_counts(self):
        self.assertEqual(gate([GOOD, {"id": "J-02", "blocked": {"reason": "live card charge", "owner": "Phill"}}], FILES).returncode, 0)
    def test_empty_matrix_fails(self):
        self.assertEqual(gate([]).returncode, 1)

if __name__ == "__main__":
    unittest.main()
