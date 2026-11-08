"""`${{ a == 'x' && b || format(...) }}` in the CI mirror (RA-7805 blocker).

The mirror used to refuse every expression that was not a bare context name,
a `name || 'literal'` or `a || b`. RestoreAssist's rls-isolation.yml uses
`github.event_name == 'workflow_dispatch' && inputs.base_ref || format('origin/{0}', ...)`,
so every migration-touching change was Unrunnable on macOS.

Invariants: GitHub's value-returning `&&`/`||` and falsy rules; short-circuit
(an unreachable operand is never resolved); anything unsupported or
unresolvable still raises Unrunnable, never an empty or true guess.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402


def tearDownModule():
    mirror.discard_scratch()
    if _ROOT is not None:
        shutil.rmtree(_ROOT, ignore_errors=True)


_ROOT = None


def _root() -> Path:
    global _ROOT
    if _ROOT is None:
        _ROOT = Path(tempfile.mkdtemp(prefix="ci-mirror-expr-"))
        subprocess.run(["git", "init", "-q", str(_ROOT)], check=True)
    return _ROOT


def _ctx():
    return mirror.Ctx(_root(), "basesha", "headsha", "feat/x", "main")


def ev(expr: str) -> str:
    return _ctx().sub("${{ " + expr + " }}")


class RealWorkflowExpression(unittest.TestCase):
    EXPR = ("github.event_name == 'workflow_dispatch' && inputs.base_ref || "
            "format('origin/{0}', github.event.pull_request.base.ref)")

    def test_pull_request_takes_format_branch(self):
        self.assertEqual(ev(self.EXPR), "origin/main")

    def test_dispatch_branch_needs_inputs_so_is_unrunnable(self):
        c = _ctx()
        c.values["github.event_name"] = "workflow_dispatch"
        with self.assertRaises(mirror.Unrunnable):
            c.sub("${{ " + self.EXPR + " }}")

    def test_inputs_present_and_dispatch_returns_input_value(self):
        c = _ctx()
        c.values["github.event_name"] = "workflow_dispatch"
        c.values["inputs.base_ref"] = "origin/dev"
        self.assertEqual(c.sub("${{ " + self.EXPR + " }}"), "origin/dev")

    def test_dispatch_with_empty_input_falls_through_to_format(self):
        c = _ctx()
        c.values["github.event_name"] = "workflow_dispatch"
        c.values["inputs.base_ref"] = ""
        self.assertEqual(c.sub("${{ " + self.EXPR + " }}"), "origin/main")


class Semantics(unittest.TestCase):
    def test_equality_is_case_insensitive_for_strings(self):
        self.assertEqual(ev("github.event_name == 'PULL_REQUEST' && 'y' || 'n'"), "y")

    def test_not_equal(self):
        self.assertEqual(ev("github.event_name != 'push' && 'y' || 'n'"), "y")

    def test_and_returns_last_operand_when_all_truthy(self):
        self.assertEqual(ev("'a' && 'b'"), "b")

    def test_and_returns_first_falsy(self):
        self.assertEqual(ev("'' && 'b' || 'c'"), "c")

    def test_or_returns_first_truthy(self):
        self.assertEqual(ev("'' || 'x' || 'y'"), "x")

    def test_and_binds_tighter_than_or(self):
        self.assertEqual(ev("'a' || 'b' && 'c'"), "a")
        self.assertEqual(ev("'' || 'b' && 'c'"), "c")

    def test_boolean_result_renders_lowercase(self):
        self.assertEqual(ev("github.event_name == 'pull_request'"), "true")
        self.assertEqual(ev("github.event_name == 'push'"), "false")

    def test_null_renders_empty_and_is_falsy(self):
        self.assertEqual(ev("(null) || (null)"), "")
        self.assertEqual(ev("(null) || 'z'"), "z")

    def test_not_operator_and_parentheses(self):
        self.assertEqual(ev("!(github.event_name == 'push') && 'y' || 'n'"), "y")

    def test_short_circuit_never_resolves_unreachable_operand(self):
        # `inputs.zzz` has no value here; it must not be looked up.
        self.assertEqual(ev("'x' || inputs.zzz"), "x")
        self.assertEqual(ev("github.event_name == 'push' && inputs.zzz || 'ok'"), "ok")

    def test_format_escapes_and_multiple_args(self):
        self.assertEqual(ev("format('{{{0}-{1}', 'a', github.event_name)"),
                         "{a-pull_request")

    def test_format_in_literal_with_quote_escape(self):
        self.assertEqual(ev("format('it''s {0}', 'ok')"), "it's ok")

    def test_string_with_operator_characters_is_data(self):
        self.assertEqual(ev("'a||b' == 'a||b' && 'ok'"), "ok")


class UnsupportedStillRefuses(unittest.TestCase):
    def check_refuses(self, expr):
        with self.assertRaises(mirror.Unrunnable, msg=expr):
            ev(expr)

    def test_unknown_function(self):
        self.check_refuses("toJSON(github.event_name)")
        self.check_refuses("contains(github.ref, 'x')")

    def test_unresolvable_context_is_not_empty(self):
        self.check_refuses("inputs.nothing_here == 'x'")
        self.check_refuses("github.event_name == 'push' || inputs.nothing_here")

    def test_format_index_out_of_range(self):
        self.check_refuses("format('{1}', 'a')")

    def test_close_braces_inside_a_string_cut_the_expression_so_refuse(self):
        # EXPR ends an expression at the first `}}`; the truncated text must not parse.
        self.check_refuses("format('{{0}}', 'a')")

    def test_format_bad_placeholder(self):
        self.check_refuses("format('{x}', 'a')")
        self.check_refuses("format('{0', 'a')")

    def test_comparison_operators_and_numbers_not_supported(self):
        self.check_refuses("github.run_number > 3")
        self.check_refuses("1 == 1")

    def test_syntax_errors(self):
        self.check_refuses("'a' &&")
        self.check_refuses("== 'a'")
        self.check_refuses("('a'")
        self.check_refuses("'a' 'b'")
        self.check_refuses("'unterminated")
        self.check_refuses("a[0]")
        self.check_refuses("github.*")

    def test_secrets_and_vars_still_refused(self):
        self.check_refuses("github.event_name == 'push' && secrets.X || 'n'")
        self.check_refuses("vars.FOO == 'x' && 'a' || 'b'")


class ExistingBehaviourUnchanged(unittest.TestCase):
    def test_bare_name(self):
        self.assertEqual(ev("github.sha"), "headsha")

    def test_name_or_literal(self):
        self.assertEqual(ev("env.NOPE || 'dflt'"), "dflt")

    def test_two_names(self):
        self.assertEqual(ev("env.NOPE || github.sha"), "headsha")

    def test_unknown_bare_name_raises(self):
        with self.assertRaises(mirror.Unrunnable):
            ev("github.nonexistent_thing")

    def test_secret_fallback_literal(self):
        self.assertEqual(ev("secrets.X || 'lit'"), "lit")


if __name__ == "__main__":
    unittest.main()
