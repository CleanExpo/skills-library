"""Locked tests for inventory.py (added 21/12/2026 from skills-library PR 471, where each was seen to fail first)."""
import json, subprocess, sys, tempfile, unittest
from pathlib import Path
HERE = Path(__file__).parent; SCRIPTS = HERE

def inv():
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "i.json"
        subprocess.run([sys.executable, SCRIPTS / "inventory.py", HERE / "fixture-app", "--out", out], check=True, capture_output=True)
        return json.loads(out.read_text())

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

