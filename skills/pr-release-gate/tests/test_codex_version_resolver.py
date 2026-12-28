"""The codex lane launches a codex new enough for the review model (UNI-4048).

17/12/2026: a run whose PATH put /opt/homebrew/bin (codex-cli 0.163.0) before ~/.local/bin
(0.177.4) lost two verdict rounds. independent_review.py launched the first `codex` on PATH,
and that copy refused the review model ("The 'gpt-6.3-astra' model is not supported when using
Codex with a ChatGPT account"). The lane must pick a copy by version, launch it by absolute path,
and, when no copy is new enough, be unavailable with every copy and its version named.

Each case builds fake `codex` programs in a temp folder with a space in its path (UNI-4023) and
replaces both PATH and the known install folders, so a real codex on this machine is never seen.
"""
from __future__ import annotations

import contextlib
import io
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import independent_review as review  # noqa: E402
import lane_registry  # noqa: E402

OLD, NEW = "0.163.0", "0.177.4"


def _scratch_root() -> str | None:
    """A temp root outside any git repository; None means the system default. A folder the
    runner assigned through TMPDIR wins, because it may be the only one it can write."""
    if os.environ.get("TMPDIR"):
        return None
    mini = Path("/Volumes/Mini Mini 2T Storage/hot/tmp")
    return str(mini) if mini.is_dir() else None


@unittest.skipIf(os.name == "nt", "the fake codex programs are POSIX shell scripts")
class CodexVersionResolverTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="codex version ", dir=_scratch_root())
        self.root = Path(self._tmp.name)
        self.old_dir = self._fake("homebrew bin", OLD)
        self.new_dir = self._fake("local bin", NEW)
        self._saved = (os.environ.get("PATH"), getattr(review, "CODEX_KNOWN_DIRS", None),
                       review.CODEX_REVIEW_MODEL)
        # No known install folders: only what each case puts on PATH exists.
        review.CODEX_KNOWN_DIRS = ()

    def tearDown(self):
        path, known, model = self._saved
        os.environ["PATH"] = path or ""
        if known is not None:
            review.CODEX_KNOWN_DIRS = known
        review.CODEX_REVIEW_MODEL = model
        self._tmp.cleanup()

    def _fake(self, folder: str, version: str) -> Path:
        d = self.root / folder
        d.mkdir()
        exe = d / "codex"
        exe.write_text(f'#!/bin/sh\necho "codex-cli {version}"\n')
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        return d

    def _path(self, *dirs: Path) -> str:
        # Only the fakes' folders: they name /bin/sh in full and use nothing but its builtins.
        return os.pathsep.join(str(d) for d in dirs)

    def test_old_first_on_path_the_newer_copy_is_chosen(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            exe, why = review.resolve_codex("gpt-6.3-astra",
                                            path=self._path(self.old_dir, self.new_dir))
        self.assertEqual(exe, str(self.new_dir / "codex"))
        self.assertTrue(os.path.isabs(exe))
        self.assertIn(NEW, why)
        # The choice is announced on stderr with the path and version.
        self.assertIn(str(self.new_dir / "codex"), err.getvalue())
        self.assertIn(NEW, err.getvalue())

    def test_only_an_old_copy_is_unavailable_and_names_it(self):
        exe, why = review.resolve_codex("gpt-6.3-astra", path=self._path(self.old_dir))
        self.assertIsNone(exe)
        self.assertEqual(why, "no codex confirmed new enough for review model gpt-6.3-astra (needs >= 0.177.3); "
                              f"found: {self.old_dir / 'codex'} = {OLD}")

    def test_unknown_model_takes_the_first_copy(self):
        exe, _ = review.resolve_codex("some-future-model",
                                      path=self._path(self.old_dir, self.new_dir))
        self.assertEqual(exe, str(self.old_dir / "codex"))

    def test_unreadable_version_is_never_chosen(self):
        broken = self.root / "broken bin"
        broken.mkdir()
        exe = broken / "codex"
        exe.write_text('#!/bin/sh\necho "no version here"\nexit 0\n')
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        got, why = review.resolve_codex("gpt-6.3-astra", path=self._path(broken))
        self.assertIsNone(got)
        self.assertIn("unreadable", why)

    def test_only_one_exact_codex_version_line_is_read(self):
        """A launcher's banner must not pass for the codex version. Each output is tried alone (the
        lane is unavailable) and before a good copy (the good copy is found)."""
        outputs = {
            "banner then an old codex": "Node 22.12.0\\ncodex-cli 0.163.0\\n",
            "banner on the same line": "Node 22.12.0 codex-cli 0.177.4\\n",
            "banner alone": "Node 22.12.0\\n",
            "two codex versions": "codex-cli 0.177.4\\ncodex-cli 0.163.0\\n",
            "a pre-release": "codex-cli 0.177.3-alpha.1\\n",
            "four numbers": "codex-cli 0.177.4.1\\n",
            "a byte that is not text": "\\377\\n",
            "a number too long to read": "codex-cli " + "9" * 5000 + ".0.0\\n",
        }
        for i, (name, text) in enumerate(outputs.items()):
            with self.subTest(name):
                odd = self._fake(f"odd bin {i}", OLD)
                (odd / "codex").write_text(f"#!/bin/sh\nprintf '{text}'\n", encoding="utf-8")
                got, why = review.resolve_codex("gpt-6.3-astra", path=self._path(odd))
                self.assertIsNone(got, why)
                self.assertIn(str(odd / "codex"), why)
                got, _ = review.resolve_codex("gpt-6.3-astra", path=self._path(odd, self.new_dir))
                self.assertEqual(got, str(self.new_dir / "codex"))

    def test_a_banner_does_not_hide_a_good_version(self):
        wrapped = self._fake("wrapped bin", NEW)
        (wrapped / "codex").write_text(f"#!/bin/sh\nprintf 'Node 22.12.0\\ncodex-cli {NEW}\\n'\n", encoding="utf-8")
        got, why = review.resolve_codex("gpt-6.3-astra", path=self._path(wrapped))
        self.assertEqual(got, str(wrapped / "codex"))
        self.assertIn(f"codex {NEW} at", why)

    def test_a_version_on_stderr_is_not_read(self):
        noisy = self._fake("noisy bin", NEW)
        (noisy / "codex").write_text(f"#!/bin/sh\necho 'codex-cli {NEW}' >&2\n", encoding="utf-8")
        got, why = review.resolve_codex("gpt-6.3-astra", path=self._path(noisy))
        self.assertIsNone(got)
        self.assertIn("unreadable", why)

    def test_two_digit_patch_compares_as_a_number(self):
        later = self.root / "later bin"
        later.mkdir()
        exe = later / "codex"
        exe.write_text('#!/bin/sh\necho "codex-cli 0.177.10"\n')
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        got, _ = review.resolve_codex("gpt-6.3-astra", path=self._path(later))
        self.assertEqual(got, str(exe))

    def test_lane_listing_does_not_call_an_old_codex_ok(self):
        """The lane listing (`--list`) used to say "PATH ok" for any codex on PATH. With only
        the old copy it must say the lane is unavailable and name the version it found."""
        os.environ["PATH"] = self._path(self.old_dir)
        review.CODEX_REVIEW_MODEL = "gpt-6.3-astra"
        got = review._probe_credential(lane_registry.lane("codex"))
        self.assertEqual(got, "no codex confirmed new enough for review model gpt-6.3-astra (needs >= 0.177.3); "
                              f"found: {self.old_dir / 'codex'} = {OLD}")

    def test_lane_listing_names_the_copy_it_will_start(self):
        os.environ["PATH"] = ""
        review.CODEX_KNOWN_DIRS = (str(self.new_dir),)
        review.CODEX_REVIEW_MODEL = "gpt-6.3-astra"
        got = review._probe_credential(lane_registry.lane("codex"))
        self.assertEqual(got, f"ok: codex {NEW} at {self.new_dir / 'codex'} "
                              "(review model gpt-6.3-astra needs >= 0.177.3)")

    def test_preflight_refuses_before_launching_an_old_codex(self):
        """The codex lane's first step stops on an old copy and names it, so the chain moves
        to the next lane instead of spending a round on a refused model."""
        os.environ["PATH"] = self._path(self.old_dir)
        review.CODEX_REVIEW_MODEL = "gpt-6.3-astra"
        work = self.root / "work"
        work.mkdir()
        why = review._codex_tmp_preflight(work, self.root / "out" / "report.json")
        self.assertIsInstance(why, str)
        self.assertIn(OLD, why)
        self.assertIn(str(self.old_dir / "codex"), why)

    def test_the_lane_itself_never_launches_an_old_codex(self):
        """lane_codex looks codex up again after the preflight, so it needs the same answer."""
        os.environ["PATH"] = self._path(self.old_dir)
        review.CODEX_REVIEW_MODEL = "gpt-6.3-astra"
        ok, why = review.lane_codex("brief", self.root / "work", self.root / "out" / "report.json", "a" * 40, "b" * 40)
        self.assertFalse(ok)
        self.assertIn(f"{self.old_dir / 'codex'} = {OLD}", why)

    def test_the_minimum_itself_is_new_enough(self):
        exact = self._fake("exact bin", "0.177.3")
        got, _ = review.resolve_codex("gpt-6.3-astra", path=self._path(exact))
        self.assertEqual(got, str(exact / "codex"))

    def test_a_version_from_a_failing_command_is_not_trusted(self):
        failing = self._fake("failing bin", NEW)
        with open(failing / "codex", "a", encoding="utf-8") as fh:
            fh.write("exit 1\n")
        got, why = review.resolve_codex("gpt-6.3-astra", path=self._path(failing))
        self.assertIsNone(got)
        self.assertIn("unreadable (exit 1", why)

    def test_the_default_review_model_has_a_minimum(self):
        """A new default model without a line in the table would bring the first-on-PATH fault back."""
        code = "import independent_review as r; print(r.CODEX_REVIEW_MODEL in r.CODEX_MIN_VERSION)"
        env = {k: v for k, v in os.environ.items() if k != "CODEX_REVIEW_MODEL"}
        got = subprocess.run([sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True,
                             cwd=str(HERE.parent / "scripts"))
        self.assertEqual(got.stdout.strip(), "True", got.stderr)

    def test_the_known_install_folders(self):
        want = [str(Path(p).expanduser()) for p in
                ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "~/.npm-global/bin")]
        self.assertEqual(list(self._saved[1])[:4], want)

    def test_a_copy_on_path_wins_over_a_known_folder(self):
        other = self._fake("known bin", "0.180.0")
        review.CODEX_KNOWN_DIRS = (str(other),)
        got, _ = review.resolve_codex("gpt-6.3-astra", path=self._path(self.new_dir))
        self.assertEqual(got, str(self.new_dir / "codex"))

    def test_a_relative_path_entry_gives_an_absolute_program(self):
        """The lane starts codex from another folder, so a relative program would not be found."""
        got, _ = review.resolve_codex("gpt-6.3-astra", path=os.path.relpath(self.new_dir))
        self.assertTrue(got and os.path.isabs(got), got)

    def test_a_copy_that_hangs_does_not_stop_the_search(self):
        hung = self._fake("hung bin", NEW)
        (hung / "codex").write_text("#!/bin/sh\nexec /bin/sleep 20\n", encoding="utf-8")
        started = time.monotonic()
        got, _ = review.resolve_codex("gpt-6.3-astra", path=self._path(hung, self.new_dir))
        self.assertEqual(got, str(self.new_dir / "codex"))
        self.assertLess(time.monotonic() - started, 15)

    def test_a_known_install_folder_is_searched_after_path(self):
        review.CODEX_KNOWN_DIRS = (str(self.new_dir),)
        got, _ = review.resolve_codex("gpt-6.3-astra", path=self._path(self.old_dir))
        self.assertEqual(got, str(self.new_dir / "codex"))


if __name__ == "__main__":
    unittest.main()
