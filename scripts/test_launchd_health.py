import contextlib
import io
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

    def test_unreadable_rows_exit_2_never_clean(self):
        self.plist("com.unite.off", Disabled=True)      # skipped, so nothing else would turn the run red
        for rows in ("garbage\n", "123\t0\n"):
            self.assertEqual(self.run_main(fake(HDR + rows)), 2, rows)
        for text in ("disabled services = garbage", 'disabled services = {\n\t"com.unite.a" => maybe\n}\n',
                     "disabled services = {\n"):
            self.assertEqual(self.run_main(fake(HDR, text)), 2, text)

    def test_unreadable_plist_is_reported_whatever_its_file_name(self):
        with open(os.path.join(self.d.name, "estate-watch.plist"), "wb") as f:
            f.write(b"<not a plist")
        self.assertEqual(self.run_main(fake(HDR)), 1)

    def test_another_vendors_plist_without_a_label_is_ignored_but_ours_is_reported(self):
        # com.google.keystone.agent.plist is an empty dictionary on this Mini
        def empty(name):
            with open(os.path.join(self.d.name, name), "wb") as f:
                plistlib.dump({}, f)
        empty("com.google.keystone.agent.plist")
        self.assertEqual(self.run_main(fake(HDR)), 0)
        empty("com.unite.a.plist")
        self.assertEqual(self.run_main(fake(HDR)), 1)

    def test_integer_disabled_is_disabled(self):
        self.plist("com.unite.off", Disabled=1)
        self.assertEqual(self.run_main(fake(HDR)), 0)

    def test_one_label_in_two_plists_counts_once(self):
        for name in ("a.plist", "b.plist"):
            with open(os.path.join(self.d.name, name), "wb") as f:
                plistlib.dump({"Label": "com.unite.x"}, f)
        _, res = lh.check(self.d.name, lh.DEFAULT_PREFIXES, HDR, NO_OVERRIDES)
        self.assertEqual(res["not_loaded"], ["com.unite.x"])

    def test_empty_prefix_is_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
            lh.main(["--dir", self.d.name, "--prefix", " "], runner=fake(HDR))
        self.assertEqual(e.exception.code, 2)

    def test_missing_plist_folder_is_unknown_and_named(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = lh.main(["--dir", self.d.name + "/none"], runner=fake(HDR))
        self.assertEqual(code, 2)
        self.assertIn("/none", out.getvalue())


if __name__ == "__main__":
    unittest.main()
