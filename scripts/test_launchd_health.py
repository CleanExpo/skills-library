import os
import plistlib
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import launchd_health as lh

HDR = "PID\tStatus\tLabel\n"
NO_OVERRIDES = "disabled services = {\n}\n"


def fake(list_text, disabled_text=NO_OVERRIDES, fail=None):
    def runner(args):
        if fail and args[0] == fail:
            raise lh.LaunchctlError("boom")
        return list_text if args[0] == "list" else disabled_text
    return runner


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)

    def plist(self, label, **extra):
        with open(os.path.join(self.d.name, label + ".plist"), "wb") as f:
            plistlib.dump({"Label": label, **extra}, f)

    def run_main(self, runner):
        return lh.main(["--dir", self.d.name, "--json"], runner=runner)

    def test_all_loaded_exit_0(self):
        self.plist("com.unite.a")
        self.plist("com.apple.ignored")
        self.assertEqual(self.run_main(fake(HDR + "123\t0\tcom.unite.a\n")), 0)

    def test_missing_exit_1_names_it(self):
        self.plist("com.unite.a")
        self.plist("com.unite.estate-watch")
        code, res = lh.check(self.d.name, lh.DEFAULT_PREFIXES, HDR + "-\t0\tcom.unite.a\n", NO_OVERRIDES)
        self.assertEqual(code, 1)
        self.assertEqual(res["not_loaded"], ["com.unite.estate-watch"])
        self.assertEqual(self.run_main(fake(HDR + "-\t0\tcom.unite.a\n")), 1)

    def test_disabled_override_skipped(self):
        self.plist("com.unite.off")
        dis = 'disabled services = {\n\t"com.unite.off" => disabled\n}\n'
        self.assertEqual(self.run_main(fake(HDR, dis)), 0)

    def test_plist_disabled_skipped_but_override_enabled_wins(self):
        self.plist("com.unite.off", Disabled=True)
        self.assertEqual(self.run_main(fake(HDR)), 0)
        en = 'disabled services = {\n\t"com.unite.off" => enabled\n}\n'
        self.assertEqual(self.run_main(fake(HDR, en)), 1)

    def test_launchctl_error_exit_2(self):
        self.plist("com.unite.a")
        self.assertEqual(self.run_main(fake(HDR, fail="list")), 2)
        self.assertEqual(self.run_main(fake(HDR, fail="print-disabled")), 2)
        self.assertEqual(self.run_main(fake("garbage output")), 2)

    def test_malformed_plist_reported_not_crashed(self):
        with open(os.path.join(self.d.name, "com.unite.bad.plist"), "wb") as f:
            f.write(b"<not a plist")
        code, res = lh.check(self.d.name, lh.DEFAULT_PREFIXES, HDR, NO_OVERRIDES)
        self.assertEqual(code, 1)
        self.assertEqual(len(res["malformed"]), 1)

    def test_nonzero_exit_is_warning_only(self):
        self.plist("com.unite.a")
        code, res = lh.check(self.d.name, lh.DEFAULT_PREFIXES, HDR + "-\t78\tcom.unite.a\n", NO_OVERRIDES)
        self.assertEqual(code, 0)
        self.assertEqual(res["warnings"][0]["last_exit_status"], 78)


if __name__ == "__main__":
    unittest.main()
