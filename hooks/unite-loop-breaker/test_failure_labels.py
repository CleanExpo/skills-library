"""A failure label never comes from a bare number or from part of a longer word (UNI-3636).

`auth` used to hold bare `401|403` and was searched anywhere, so `git worktree list` was labelled
an authentication failure because of commit b1401993b (29/11/2026). `pg-duplicate` held bare
`42710`: the same kind. The rule is tested for every class, not for those two.

UNITE_GUARD_PY selects another guard.py, so the same tests can be watched failing on the old one.
"""
from __future__ import annotations

import importlib.util
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD = Path(os.environ.get("UNITE_GUARD_PY") or HERE / "plugin" / "scripts" / "guard.py")

# Normal output of commands that did nothing wrong. No line is a failure of any class.
LISTING = """D:/RestoreAssist  841f8388d (detached HEAD)
D:/ra-wt-8675  b1401993b [fix/ra-8675-generate-route-no-prices]
D:/ra-wt-8676  403aa01c9 [fix/licence-modal-copy]
D:/ra-wt-8677  9f401b403c427101d2e3f4a5b6c7d8e9f0a1b2c3 [main]
D:/ra-wt-8678  4014034 [feat/seats]
session 1b2c403d-4010-4271-a403-401f42710abc
"""

# Real text per class. Each must keep its label.
REAL = {
    "auth": [
        "gh: HTTP 403: Resource not accessible by integration",
        "gh: Not Found (HTTP 401)",
        "HTTP 401: Bad credentials (https://api.github.com/graphql)",
        "HTTP/1.1 401 Unauthorized",
        "HTTP/2 403",
        "fatal: unable to access 'https://github.com/x/y/': The requested URL returned error: 403",
        "Request failed with status code 401",
        "status: 403",
        '{"message":"Forbidden","status":"403"}',
        '{"statusCode":401}',
        "npm ERR! code E401",
        "npm error code E403",
        "401 Unauthorized",
        '"message": "401: Unauthorized"',
        "The remote server returned an error: (403) Forbidden.",
        "Server returned 403 - Forbidden",
        "http_status: 403",
        "Error (403 Forbidden)",
        "urllib.error.HTTPError: HTTP Error 403: Forbidden",
        "To get started with GitHub CLI, please run:  gh auth login",
        "run `gh auth refresh -s workflow` to add the scope",
        "git@github.com: Permission denied (publickey).",
        "remote: Permission denied to bot.",
        "fatal: Authentication failed for 'https://github.com/x/y/'",
        "You are not authorized to perform this action",
    ],
    "pg-duplicate": [
        'ERROR: type "seat" already exists (SQLSTATE 42710)',
        "ERROR:  42710: duplicate object",
        '{"code":"42710"}',
        'relation "reports" already exists',
    ],
    "gate-receipt": ["release gate refused", "PR_RELEASE_GATE_BLOCKED: no receipt", "receipt is stale",
                     "receipt missing"],
    "shell-substitution": ["Shell substitution around a git/gh command is rejected"],
    "branch-protection": ["GH006: Protected branch update failed", "Pull request is not mergeable",
                          "required status check is expected",
                          "remote: error: 3 of 3 required status checks are expected."],
    "ci-red": ["Some checks were not successful", "3 checks failed", "\u274c build", "\u274cbuild"],
    "merge-conflict": ["CONFLICT (content): Merge conflict in lib/env.ts",
                       "Automatic merge failed; fix conflicts",
                       "This branch has merge conflicts that must be resolved"],
    "no-upstream": ["fatal: The current branch x has no upstream branch",
                    "git push --set-upstream origin x",
                    " ! [rejected]        main -> main (non-fast-forward)"],
    "test-fail": ["===== 2 failed, 5 passed in 0.41s =====", "FAILED tests/test_x.py::test_a",
                  "AssertionError: 1 != 2"],
    "build-fail": ["Build failed", "TypeError: x is not a function", "pkg.mod.TypeError: bad", "> tsc --noEmit", "compilation failed",
                   "Found 3 type errors", "2 compilation errors"],
}

# The same letters inside a longer word.
INSIDE_WORDS = [
    "unprotected branches are listed here", "the release gateway is up", "gh authors listed",
    "run etsc --help", "fetch firstly", "gh authentic", "12 prototypeerrors", "the uncompilation failedness",
    "set-upstreams", "unauthentication failedover", "conflict insight",
    "403-forbidden", "branch 401-unauthorized", "assertionerror.md", "tests failed-list.txt",
]


# Names: a path, a branch, a version, a URL or a file, with {} where the failure words stand.
NAMES = ["docs/{}.md", "{}.md", "{}-notes.txt", "fix-{}", "feature/{}", "feature/{}-copy", "release/v1.{}", "{}/index.ts",
         "lib/{}/index.ts", "C:\\work\\{}\\a.log", "https://example.com/{}", "https://example.com/?{}", "a@{}", "v2.{}.1",
         "pkg-{}@1.2.3", "refs/heads/{}", "old.{}.bak", "{}_notes", "my_{}"]
CODE_WORDS = ["403-forbidden", "401-unauthorized", "403_forbidden", "status=403", "code=401", "error=403", "http-403",
              "error-401", "403:forbidden", "sqlstate-42710", "code=42710", "e403"]


def names_text():
    """(text, trigger) for every real text of every class, written as a name."""
    for label, texts in REAL.items():
        for text in texts:
            for joiner in "-_.":
                slug = joiner.join(re.findall(r"[a-z0-9=]+", text.lower()))
                for name in NAMES:
                    yield name.format(slug)
    for slug in [*CODE_WORDS, "pr_release_gate", "tsc", "typeerror", "assertionerror", "set-upstream"]:
        for name in NAMES:
            yield name.format(slug)


def load(path):
    spec = importlib.util.spec_from_file_location("guard_under_test_%d" % abs(hash(str(path))), str(path))
    mod = importlib.util.module_from_spec(spec)
    old = os.environ.get("CLAUDE_PLUGIN_DATA")
    with tempfile.TemporaryDirectory() as t:  # no real ledger folder is ever resolved
        os.environ["CLAUDE_PLUGIN_DATA"] = t
        try:
            spec.loader.exec_module(mod)
        finally:
            if old is None:
                del os.environ["CLAUDE_PLUGIN_DATA"]
            else:
                os.environ["CLAUDE_PLUGIN_DATA"] = old
    return mod


def numbers_text():
    """Every number from 100 to 9999, and around each longer code, where ordinary output puts them."""
    shown = ["docs/x.md:%d: forbidden words", "x.md:%d:forbidden", "%d:forbidden", "%d:    forbidden", "%6d\tforbidden",
             "b1401993b (A Name 2026-11-29 12:00:00 +1000 %d) forbidden", "Exit code %d", "x.md:%d: unauthorized",
             "@@ -%d,7 +1,7 @@ forbidden"]  # line numbers and exit codes, as grep, cat -n, blame, diff and the harness print them
    return "\n".join([s % n for s in shown for n in (401, 403, 42710)] + ["%d files, #%d, line %d, v%d, a%db, f%dc0de, %d-%d, 1.%d.2" % ((n,) * 9)
                     for n in [*range(100, 10000), *range(42700, 42720)]])


def problems(mod):
    """Every broken rule as a line of text. Empty means the classifier is right."""
    bad = []

    def want(label, text, why):
        got = mod.classify(text)
        if got != label:
            bad.append("%s: %r -> %s, wanted %s" % (why, text[:70], got, label))

    want("unknown", LISTING, "normal listing")
    for line in LISTING.splitlines():
        want("unknown", line, "normal line")
    want("unknown", numbers_text(), "bare numbers")
    for text in INSIDE_WORDS:
        want("unknown", text, "inside a longer word")
    for text in names_text():
        want("unknown", text, "inside a name")
        want("unknown", "Exit code 1\nfile: %s changed" % text, "inside a name in a line")
    for label, texts in REAL.items():
        for text in texts:
            want(label, text, "real text")
            want(label, "Exit code 1\n" + LISTING + text + "\n" + LISTING, "real text among hashes")
    return bad


class FailureLabels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guard = load(GUARD)

    def test_a_normal_listing_with_hashes_holding_401_and_403_is_not_auth(self):
        self.assertEqual(self.guard.classify(LISTING), "unknown")

    def test_no_class_takes_its_label_from_a_bare_number(self):
        self.assertEqual(self.guard.classify(numbers_text()), "unknown")

    def test_no_class_matches_inside_a_longer_word(self):
        for text in INSIDE_WORDS:
            with self.subTest(text=text):
                self.assertEqual(self.guard.classify(text), "unknown")

    def test_no_class_matches_inside_a_name(self):
        found = {}
        for text in names_text():
            for line in (text, "Exit code 1\nfile: %s changed" % text):
                label = self.guard.classify(line)
                if label != "unknown":
                    found.setdefault(label, []).append(text)
        self.assertEqual({k: (len(v), v[:6]) for k, v in found.items()}, {})

    def test_the_failure_hook_does_not_label_a_file_called_403_forbidden(self):
        for name in ("docs/403-forbidden.md", "release/v1.403-forbidden", "feature/401-unauthorized"):
            got = self.guard.outcome({"hook_event_name": "PostToolUseFailure", "error": "Exit code 1\nfile: " + name},
                                     "git push origin main")
            self.assertEqual((got[0], got[2]), (True, "unknown"), name)

    def test_real_text_keeps_its_label(self):
        for label, texts in REAL.items():
            for text in texts:
                with self.subTest(text=text):
                    self.assertEqual(self.guard.classify(text), label)
                    self.assertEqual(self.guard.classify("Exit code 1\n" + LISTING + text), label)

    def test_every_class_has_real_text_here(self):
        # A class added without an example would be outside every check above.
        self.assertEqual({entry[0] for entry in self.guard.CLASSES}, set(REAL))

    def test_the_failure_hook_records_unknown_for_hashes_and_auth_for_a_403(self):
        def label(error):
            return self.guard.outcome({"hook_event_name": "PostToolUseFailure", "error": error}, "git x")[2]
        self.assertEqual(label("Exit code 1\n" + LISTING), "unknown")
        self.assertEqual(label("Exit code 1\n" + LISTING + "gh: HTTP 403: Forbidden"), "auth")


class MutantsAreCaught(unittest.TestCase):
    """The checks above must be able to fail: each mutant of guard.py breaks at least one."""

    MUTANTS = (  # (label, anchor, replacement); each anchor must occur exactly once
        ("no left boundary", 'START = r"', 'START = "" and r"'),
        ("no right boundary", 'END = r"', 'END = "" and r"'),
        ("a word may start inside a path", r'(?<![\w/\\?&])', r'(?<![\w?&])'),
        ("an exit code is a code", '(?<!exit )code', 'code'),
        ("a line number before a word", r'(?<!\w[-.@#~+:])', r'(?<!\w[-.@#~+])'),
        ("a blame line number", r'(?:%s|\(%s\))', r'(?:%s|%s\))'),
        ("any space after a line number", r'(?::|,| -)? (?:unau', r'(?::|,| -)?\s+(?:unau'),
        ("a word may start inside a URL query", r'(?<![\w/\\?&])', r'(?<![\w/\\])'),
        ("a word may follow a hyphen or a dot", r'(?<!\w[-.@#~+:])', ''),
        ("a name may carry on after a hyphen or a dot", r'|[-.@#~+]\w)"', ')"'),
        ("a name may carry on after a slash", r'END = r"(?![\w/\\]', r'END = r"(?![\w]'),
        ("a line pattern has no right boundary", '["^(?:%s)" % p + END for p in lines]', '["^(?:%s)" % p for p in lines]'),
        ("a hyphen joins a code to its reason", r'(?::|,| -)? (?:unau', r'(?::|,| -)?[ -](?:unau'),
        ("any name that begins with the gate's", '(?:_blocked|_heavy_lock_held)?', '[a-z_]*'),
        ("auth codes dropped", 'codes=("401", "403")', "codes=()"),
        ("pg code dropped", 'codes=("42710",)', "codes=()"),
        ("code context dropped", "    parts += [CODE % c for c in codes]", "    parts += list(codes)"),
        ("reason after the code dropped", "    parts += [REASON % (c, c) for c in codes]", "    parts += []"),
    )

    def test_each_mutant_is_caught(self):
        source = GUARD.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            for i, (label, anchor, replacement) in enumerate(self.MUTANTS):
                with self.subTest(mutant=label):
                    self.assertEqual(source.count(anchor), 1, "anchor must occur exactly once")
                    text = source.replace(anchor, replacement)
                    path = Path(tmp) / ("guard_%d.py" % i)
                    path.write_text(text, encoding="utf-8")
                    self.assertNotEqual(problems(load(path)), [], "this mutant passed every check")

    def test_the_unmutated_guard_has_no_problems(self):
        self.assertEqual(problems(load(GUARD)), [])


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    unittest.main()
