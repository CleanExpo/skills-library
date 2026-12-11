"""UNI-3880: the push hook re-ran a repo's tests on the wrong Node.

Unite-Group declares `engines.node: ">=24.14.1 <25"`. The gate read every `>=` spec as a bare
floor, dropped the `<25` ceiling, and so judged the MacBook's default Node 26 a match. It never
switched to the installed Node 24, and 36 vitest tests failed under Node 26's built-in
`localStorage`. `.nvmrc`, the file most repos use to pin Node, was not read at all.

These tests pin the rule: a range is every comparator ANDed, `.nvmrc` is a declaration, an
installed matching Node is put first on PATH, and with none installed the gate refuses rather
than run on whatever Node is on PATH.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pr_release_gate as gate  # noqa: E402

UNITE_GROUP_RANGE = ">=24.14.1 <25"


def _repo(tmp: str, engines: str | None = None, nvmrc: str | None = None) -> Path:
    root = Path(tmp)
    manifest: dict = {"name": "x"}
    if engines is not None:
        manifest["engines"] = {"node": engines}
    (root / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    if nvmrc is not None:
        (root / ".nvmrc").write_text(nvmrc, encoding="utf-8")
    return root


class RangeIsEveryComparatorAnded(unittest.TestCase):
    def test_an_upper_bound_refuses_a_newer_major(self):
        self.assertFalse(gate.node_requirement_met(UNITE_GROUP_RANGE, 26))
        self.assertFalse(gate.node_requirement_met(UNITE_GROUP_RANGE, 25))

    def test_the_range_admits_its_own_major_and_refuses_an_older_one(self):
        self.assertTrue(gate.node_requirement_met(UNITE_GROUP_RANGE, 24))
        self.assertTrue(gate.node_requirement_met(UNITE_GROUP_RANGE, (24, 14, 1)))
        self.assertFalse(gate.node_requirement_met(UNITE_GROUP_RANGE, (24, 10, 0)),
                         "a known patch below the floor was admitted")
        self.assertFalse(gate.node_requirement_met(UNITE_GROUP_RANGE, 23))

    def test_existing_spellings_keep_their_meaning(self):
        self.assertTrue(gate.node_requirement_met(">=22", 26))
        self.assertTrue(gate.node_requirement_met("20.x || 22.x", 22))
        self.assertFalse(gate.node_requirement_met("20.x || 22.x", 24))
        self.assertTrue(gate.node_requirement_met("22.14.0", (22, 20, 1)))
        self.assertTrue(gate.node_requirement_met("^20.11.0", (20, 12, 0)))
        self.assertFalse(gate.node_requirement_met("^20.11.0", (22, 0, 0)))


class NvmrcIsADeclaration(unittest.TestCase):
    def test_nvmrc_pins_the_major(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(tmp, nvmrc="v24.14.1\n")
            problems = gate.node_version_problems(root, 26)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn(".nvmrc", problems[0])
            self.assertEqual(gate.node_version_problems(root, 24), [])

    def test_an_nvmrc_alias_is_not_read_as_any_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(tmp, nvmrc="lts/iron\n")
            self.assertEqual(gate.declared_node_requirements(root), [])


class EnsureNodeUsesThePinnedNode(unittest.TestCase):
    """Repo pinned to 24, PATH Node 26: the reported failure, end to end through ensure_node."""

    def setUp(self):
        self._path = os.environ.get("PATH", "")
        self.addCleanup(os.environ.__setitem__, "PATH", self._path)

    def test_path_node_26_is_replaced_by_the_installed_24(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(tmp, engines=UNITE_GROUP_RANGE)
            bin24, bin26 = Path(tmp) / "v24" / "bin", Path(tmp) / "v26" / "bin"
            installed = [((26, 13, 1), bin26), ((24, 14, 1), bin24)]
            with mock.patch.object(gate, "running_node_version", return_value=(26, 13, 1)), \
                    mock.patch.object(gate, "installed_nodes", return_value=installed):
                chosen = gate.ensure_node(root)
            self.assertEqual(chosen, bin24)
            self.assertTrue(os.environ["PATH"].startswith(str(bin24) + os.pathsep))

    def test_no_matching_install_refuses_instead_of_using_path_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(tmp, engines=UNITE_GROUP_RANGE)
            installed = [((26, 13, 1), Path(tmp) / "v26" / "bin")]
            with mock.patch.object(gate, "running_node_version", return_value=(26, 13, 1)), \
                    mock.patch.object(gate, "installed_nodes", return_value=installed):
                with self.assertRaises(ValueError) as caught:
                    gate.ensure_node(root)
            self.assertIn("NODE VERSION MISMATCH", str(caught.exception))
            self.assertIn("<25", str(caught.exception))

    def test_a_matching_path_node_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _repo(tmp, engines=UNITE_GROUP_RANGE)
            with mock.patch.object(gate, "running_node_version", return_value=(24, 14, 1)), \
                    mock.patch.object(gate, "installed_nodes", side_effect=AssertionError):
                self.assertIsNone(gate.ensure_node(root))
            self.assertEqual(os.environ["PATH"], self._path)


if __name__ == "__main__":
    unittest.main()
