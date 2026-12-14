#!/usr/bin/env python3
"""The citation verifier decides whether a blocking finding may be discarded unread.

It shipped with NO test of its own, in the same delta that added a full suite elsewhere
precisely because untested enforcement is this estate's recurring failure. Two P1s were
living in it (Codex, 2026-08-08), one in each direction:

  P1 #3  FALSE REJECT — an added source line whose text begins `+++` was swallowed by a
         prefix-based header check. With a one-line file that emptied the index, so a
         genuine finding was rejected and, per this gate's contract, discarded unread.
  P1 #4  FALSE ACCEPT — `quoted in norm(line)` is an unbounded substring match, so the
         single character "a" anchored against `dangerous_call()` and passed as evidence.

Both directions are covered below, because a rejection tool that fails either way is
worse than none: one erases real findings, the other blesses fabricated ones.

Stdlib only, no pytest. Mirrors test_pr_release_gate.py's loader.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify_reviewer_citations.py"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


V = load("verify_reviewer_citations", SCRIPT)


def diff_for(path: str, added: list[str], removed: list[str] | None = None) -> str:
    body = "".join(f"-{l}\n" for l in (removed or [])) + "".join(f"+{l}\n" for l in added)
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -0,0 +1 @@\n{body}")


def run_cli(report: dict, diff: str) -> int:
    """Exercise the real entry point, not just the helpers — exit codes are the API."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        rp, dp = tmp / "r.json", tmp / "d.txt"
        rp.write_text(json.dumps(report))
        dp.write_text(diff)
        return subprocess.run([sys.executable, str(SCRIPT), str(rp), str(dp)],
                              capture_output=True, text=True).returncode


def finding(file: str, quoted: str) -> dict:
    return {"blocking_findings": [{"severity": "P1", "file": file, "quoted_line": quoted}]}


def t1_real_line_under_correct_file_is_accepted() -> None:
    """POSITIVE CONTROL. Without this, every 'rejected' result below is meaningless."""
    rc = run_cli(finding("x.py", "dangerous_call()"), diff_for("x.py", ["dangerous_call()"]))
    assert rc == 0, f"t1: a genuine citation was rejected (exit {rc})"


def t2_real_line_under_wrong_file_is_rejected() -> None:
    """The round-4 failure mode: a real line attributed to the wrong file."""
    diff = diff_for("x.py", ["dangerous_call()"]) + diff_for("other.py", ["harmless()"])
    rc = run_cli(finding("other.py", "dangerous_call()"), diff)
    assert rc == 2, "t2: a line quoted under the wrong file was accepted"


def t3_removed_line_is_rejected() -> None:
    """The round-7 failure mode: quoting a `-` line, i.e. the branch's own fix."""
    diff = diff_for("x.py", ["safe_call()"], removed=["dangerous_call()"])
    rc = run_cli(finding("x.py", "dangerous_call()"), diff)
    assert rc == 2, "t3: a REMOVED line anchored a finding about the head"


def t4_absent_line_is_rejected() -> None:
    rc = run_cli(finding("x.py", "never_written_anywhere()"), diff_for("x.py", ["dangerous_call()"]))
    assert rc == 2, "t4: a line that appears nowhere was accepted"


def t5_added_line_beginning_with_plusplusplus_is_indexed() -> None:
    """P1 #3 — FALSE REJECT direction.

    Source text `+++dangerous_call()` is encoded in the hunk as `++++dangerous_call()`.
    A prefix-based header check swallowed it and emptied the file's index entirely.
    """
    idx = V.diff_index(diff_for("x.py", ["+++dangerous_call()"]))
    assert idx.get("x.py"), "t5: the file's index came back EMPTY — real added lines were discarded"
    assert any("dangerous_call" in l for l in idx["x.py"]), (
        "t5: an added source line beginning with +++ was skipped as a diff header")
    rc = run_cli(finding("x.py", "+++dangerous_call()"), diff_for("x.py", ["+++dangerous_call()"]))
    assert rc == 0, "t5: a genuine finding was rejected because its line looked like a header"


def t6_one_character_quote_does_not_anchor() -> None:
    """P1 #4 — FALSE ACCEPT direction. A fragment is not evidence."""
    # Assert on the real CLI first. Probing V.anchors() first would raise
    # AttributeError on any build that lacks it, reddening this test for the wrong
    # reason and hiding whether the DEFECT is present.
    rc = run_cli(finding("y.py", "a"), diff_for("y.py", ["dangerous_call()"]))
    assert rc == 2, "t6: a one-character quoted_line passed the gate"
    lines = V.diff_index(diff_for("y.py", ["dangerous_call()"]))["y.py"]
    assert not V.anchors(V.norm("a"), lines), "t6: a one-character quote anchored"


def t7_short_exact_quotes_still_anchor() -> None:
    """The length floor must not break legitimate short lines quoted in FULL.

    Guards against fixing the false-accept by creating a false-reject.
    """
    # Via the CLI, so this is meaningful on any build — including one with no
    # anchors() helper, where it should still PASS rather than error.
    rc = run_cli(finding("z.py", "pass"), diff_for("z.py", ["pass"]))
    assert rc == 0, "t7: a short but EXACT whole-line quote was refused"


def t8_unparsed_diff_header_does_not_fold_into_previous_file() -> None:
    """A `diff --git` we cannot parse must end the previous file, not extend it.

    Otherwise the unparsed file's lines are attributed to its predecessor — the
    false-ACCEPT direction for a rejection tool.
    """
    diff = (diff_for("alpha.py", ["ALPHA_ONLY"])
            + 'diff --git "a/has space.py" "b/has space.py"\n'
              '--- "a/has space.py"\n+++ "b/has space.py"\n@@ -0,0 +1 @@\n+BETA_LEAKED\n')
    idx = V.diff_index(diff)
    assert not any("BETA_LEAKED" in l for l in idx.get("alpha.py", [])), (
        "t8: a spaced-path file's lines folded into the previous file's index")


def t9_short_but_specific_expression_anchors() -> None:
    """P1 #5 — the length cliff was the wrong instrument.

    A 12-character floor rejected `os.system(` (10 chars) — about as specific a citation
    as a reviewer can give about a dangerous call. Rejected findings are discarded
    unread, so this erased real P0/P1s. Specificity, not length: a fragment must name
    something.
    """
    diff = diff_for("app.py", ["result = os.system(user_input)"])
    lines = V.diff_index(diff)["app.py"]
    assert V.anchors(V.norm("os.system("), lines), (
        "t9: a unique 10-character expression was refused by a length rule")
    rc = run_cli(finding("app.py", "os.system("), diff)
    assert rc == 0, "t9: the gate rejected a genuine, specific citation"


def t10_fragment_naming_nothing_still_rejected() -> None:
    """The specificity rule must not re-open the false-accept it replaced."""
    diff = diff_for("app.py", ["result = os.system(user_input)"])
    lines = V.diff_index(diff)["app.py"]
    for junk in ("a", "}", "()", "  ", "= "):
        assert not V.anchors(V.norm(junk), lines), (
            f"t10: fragment {junk!r} anchored — it names nothing")


def t11_combined_diff_is_indexed_under_its_own_file() -> None:
    """P1 #6 — `diff --cc` sections folded into the previous file.

    A combined hunk uses one marker column PER PARENT (`@@@` = 2), so parsing it as an
    ordinary hunk shifted every line and left beta.py's content attributed to alpha.py
    while beta.py was absent entirely.
    """
    diff = (diff_for("alpha.py", ["ALPHA_ONLY"])
            + "diff --cc beta.py\nindex 1111111,2222222..3333333\n--- a/beta.py\n"
              "+++ b/beta.py\n@@@ -1,1 -1,1 +1,1 @@@\n++BETA_COMBINED\n")
    idx = V.diff_index(diff)
    assert "beta.py" in idx, "t11: the combined-diff file was not indexed at all"
    assert any("BETA_COMBINED" in l for l in idx["beta.py"]), (
        "t11: combined-diff content was not captured under its own file")
    assert not any("BETA" in l for l in idx.get("alpha.py", [])), (
        "t11: combined-diff content folded into the previous file")


def t12_quoted_path_file_can_anchor_a_genuine_finding() -> None:
    """P1 #7 — quoted paths could not anchor ANYTHING.

    Dropping the previous file on an unparsable header stopped misattribution but made
    every space-containing path unanchorable: a real finding in such a file was rejected
    "file does not appear in the diff". Fixing a false-accept by creating a total
    false-reject is not a fix.
    """
    diff = ('diff --git "a/has space.py" "b/has space.py"\n'
            '--- "a/has space.py"\n+++ "b/has space.py"\n@@ -0,0 +1 @@\n+dangerous_call()\n')
    idx = V.diff_index(diff)
    assert "has space.py" in idx, f"t12: quoted path not indexed; got {list(idx)}"
    rc = run_cli(finding("has space.py", "dangerous_call()"), diff)
    assert rc == 0, "t12: a genuine finding in a space-containing path was rejected"


def t13_mid_identifier_fragments_are_rejected() -> None:
    """P1 (review 2026-08-09) — the identifier rule checked SHAPE, not boundaries.

    "a" was killed by requiring an identifier of 3+ characters, but any three-letter
    slice of a longer identifier still satisfied that rule and the unbounded substring
    test. Against `dangerous_call()` the fabricated quotes "dan", "ger" and "call" each
    returned exit 0 — a reviewer could invent a citation from thin air and have it
    accepted as mechanically anchored.
    """
    diff = diff_for("app.py", ["    dangerous_call()"])
    for fabricated in ("dan", "ger", "call"):
        assert run_cli(finding("app.py", fabricated), diff) == 2, (
            f"t13: fabricated mid-identifier fragment {fabricated!r} anchored against "
            "dangerous_call()")


def t14_boundary_respecting_fragments_still_anchor() -> None:
    """The boundary rule must not become the previous round's false-reject.

    Fixing a false-accept by rejecting genuine specific citations is the failure this
    file exists to prevent — `os.system(`, a whole identifier, and a leading fragment
    that ends on a boundary are all legitimate evidence.
    """
    diff = diff_for("app.py", ['    os.system("rm -rf /")', "    dangerous_call()"])
    for genuine in ('os.system(', "dangerous_call", "system", "dangerous_call()"):
        assert run_cli(finding("app.py", genuine), diff) == 0, (
            f"t14: genuine citation {genuine!r} was rejected")


def t15_non_ascii_quoted_path_can_anchor_a_genuine_finding() -> None:
    """P1 (review 2026-08-09) — C-quoted UTF-8 paths were decoded to mojibake.

    Git escapes each non-ASCII BYTE as a three-digit octal. Decoding those with
    `unicode_escape` produced Latin-1 code points, so `caf\\303\\251.py` indexed as
    `cafÃ©.py`, never matched the real path, and a genuine finding on that file was
    rejected unread — the false-REJECT direction, which erases real findings.
    """
    quoted = 'caf\\303\\251.py'
    diff = (f'diff --git "a/{quoted}" "b/{quoted}"\n--- "a/{quoted}"\n+++ "b/{quoted}"\n'
            '@@ -0,0 +1 @@\n+    dangerous_call()\n')
    idx = V.diff_index(diff)
    assert "café.py" in idx, f"t15: non-ASCII path not indexed as itself; got {list(idx)}"
    assert run_cli(finding("café.py", "dangerous_call()"), diff) == 0, (
        "t15: a genuine finding under a non-ASCII path was rejected")


def t16_combining_mark_does_not_open_a_boundary() -> None:
    """P1 (review 2026-08-09) — `\\w` does not match a combining mark.

    In the decomposed form of `café_call` the fabricated fragment `cafe` is followed
    by U+0301, which `\\w` calls a non-word character — so the fragment looked like it
    ended on a token boundary and the CLI accepted it. Reopening the exact
    false-accept t13 closes, through a valid non-ASCII identifier.
    """
    decomposed = "café_call"
    assert decomposed.isidentifier(), "t16: fixture is not a real identifier"
    diff = diff_for("app.py", [f"    result = {decomposed}(user_input)"])
    assert run_cli(finding("app.py", "cafe"), diff) == 2, (
        "t16: a fragment ending just before a combining mark anchored")
    assert run_cli(finding("app.py", decomposed), diff) == 0, (
        "t16: the genuine whole identifier was rejected")


def t17_all_non_ascii_identifier_anchors() -> None:
    """P1 (review 2026-08-09) — the specificity rule was ASCII-only.

    `[A-Za-z_][A-Za-z0-9_]{2,}` found no identifier in `危险调用`, so a complete,
    specific citation was reported as naming nothing and the blocker was discarded
    unread. The false-REJECT direction: it erases real findings.
    """
    diff = diff_for("app.py", ["    result = 危险调用(user_input)"])
    assert run_cli(finding("app.py", "危险调用"), diff) == 0, (
        "t17: a genuine all-non-ASCII identifier citation was rejected")


def t18_mid_identifier_fragment_of_a_unicode_identifier_is_rejected() -> None:
    """Widening the alphabet must not widen the false-accept surface with it.

    Recognising Unicode identifiers is only safe if the boundary rule speaks the same
    alphabet — otherwise a slice of a CJK identifier becomes the new "dan".
    """
    diff = diff_for("app.py", ["    result = 危险调用(user_input)"])
    assert run_cli(finding("app.py", "危险调"), diff) == 2, (
        "t18: a mid-identifier slice of a Unicode identifier anchored")


def t19_zero_width_joiners_do_not_open_a_boundary() -> None:
    """P1 (review 2026-08-09) — ZWNJ/ZWJ are IdentifierPart in JavaScript.

    `\\w` does not match U+200C or U+200D, so `dangerous` sitting immediately before one
    inside a real JS identifier looked like it ended on a boundary and the CLI accepted
    the fabricated fragment. Same class as the combining-mark hole, different code
    point — which is why the boundary alphabet, not a list of known cases, is what got
    fixed.
    """
    for joiner in ("‌", "‍"):
        diff = diff_for("app.js", [f"    dangerous{joiner}_call(userInput)"])
        assert run_cli(finding("app.js", "dangerous"), diff) == 2, (
            f"t19: fragment anchored across U+{ord(joiner):04X}")


def t20_canonically_equivalent_spellings_match() -> None:
    """P1 (review 2026-08-09) — matching was not canonically normalised.

    A reviewer quoting the NFC spelling of `café_call` was rejected against a diff line
    holding the canonically equivalent NFD spelling. The two are the same text by
    Unicode's own definition; rejecting one discards a real blocker unread. Both
    directions are covered, because the model may emit either form.
    """
    import unicodedata
    nfc, nfd = unicodedata.normalize("NFC", "café_call"), unicodedata.normalize("NFD", "café_call")
    assert nfc != nfd, "t20: fixture is not actually a normalisation pair"
    for quoted, source in ((nfc, nfd), (nfd, nfc)):
        diff = diff_for("app.py", [f"    result = {source}(user_input)"])
        assert run_cli(finding("app.py", quoted), diff) == 0, (
            "t20: a canonically equivalent spelling was rejected")


def t21_short_component_member_calls_anchor() -> None:
    """P1 (review 2026-08-09) — the specificity rule was a length cliff again.

    Requiring one 3+ character identifier COMPONENT rejected `fs.rm(`, `db.tx(` and
    `io.cp(` — exact, complete member calls that name precisely what a reviewer means.
    This is the third time this rule has produced a false reject (12-character floor,
    then 3-character component); the boundary rule now carries the load and this only
    kills degenerate quotes.
    """
    diff = diff_for("app.js", ["    await fs.rm(target)", "    db.tx(run)", "    io.cp(a, b)"])
    for genuine in ("fs.rm(", "db.tx(", "io.cp("):
        assert run_cli(finding("app.js", genuine), diff) == 0, (
            f"t21: the legitimate member call {genuine!r} was rejected")
    # `1.2` is deliberately NOT in this list: a numeric literal is a legitimate thing
    # to cite, and the rule that used to reject it is the same rule that rejected
    # `>= 3` (see t24).
    for degenerate in ("a", "}", "()", "  ", "(("):
        assert run_cli(finding("app.js", degenerate), diff) == 2, (
            f"t21: the degenerate quote {degenerate!r} anchored")


def t22_every_unicode_identifier_continuation_closes_the_boundary() -> None:
    """P1 (review 2026-08-09) — enumerating the exceptions kept losing.

    Three rounds, three code points the hand-written alphabet had not thought of:
    U+0301, then ZWNJ/ZWJ, then U+00B7 MIDDLE DOT and U+203F UNDERTIE. Each is a valid
    identifier continuation, so a fragment ending in front of one is NOT at a token
    boundary. The rule now asks Unicode's own ID_Continue judgement instead of listing
    characters, and this test pins the classes that broke it.
    """
    for cont in ("́", "‌", "‍", "·", "‿", "0", "_"):
        diff = diff_for("app.js", [f"    dangerous{cont}_call(userInput)"])
        assert run_cli(finding("app.js", "dangerous"), diff) == 2, (
            f"t22: fragment anchored across U+{ord(cont):04X}, a valid identifier "
            "continuation")


def t23_non_identifying_fragments_are_rejected() -> None:
    """A quote that matches most of the file identifies none of it.

    This test replaces a length-based one. Six rounds of review pulled the length floor
    both ways until the demands became unsatisfiable together — `> 5` had to be
    accepted and `s =` rejected, and they are the same length. The rule now measures
    whether the quote singles out a line, which is what those floors were reaching for.

    `s =` is no longer asserted here: against a one-line fixture it identifies that
    line, and whether it SUPPORTS the finding built on it is the sufficiency question
    tracked in #29, not something a substring test decides.
    """
    diff = diff_for("app.py", ["    alpha()", "    beta()", "    gamma()",
                               "    delta()", "    epsilon()"])
    assert run_cli(finding("app.py", "()"), diff) == 2, (
        "t23: a fragment matching every line was accepted as evidence about one")
    assert run_cli(finding("app.py", "a"), diff) == 2, (
        "t23: a single character was accepted")
    assert run_cli(finding("app.py", "gamma()"), diff) == 0, (
        "t23: a fragment that singles out one line was rejected")


def t24_operator_and_threshold_citations_anchor() -> None:
    """P1 (review 2026-08-09) — the letter requirement discarded operator citations.

    A reviewer alleging that a numeric threshold is wrong quotes the threshold. Under
    the previous rule `>= 3` contained no letter and was rejected unread, which is the
    false-REJECT direction on exactly the kind of finding this gate exists to carry.
    """
    diff = diff_for("app.py", ["    return len(ident) >= 3 and bool(x)",
                               "    if retries > 5:"])
    # `> 5` is included deliberately. An earlier revision of this test asserted it was
    # correctly rejected for being two non-whitespace characters; review 2026-08-09
    # showed that was a false reject of exactly the citation a reviewer would give for
    # a changed retry limit, and the assertion was wrong, not the finding.
    for genuine in (">= 3", "len(ident)", "retries > 5", "> 5"):
        assert run_cli(finding("app.py", genuine), diff) == 0, (
            f"t24: the operator citation {genuine!r} was discarded")


def t25_dollar_sign_is_an_identifier_part() -> None:
    """`$` is IdentifierPart in JavaScript, so it does not open a token boundary.

    Raised as a P2 in review 2026-08-09 — reachable only via a synthetic diff, since
    this repository has no dollar-sign identifiers. Fixed here anyway: it is one
    character in the same alphabet the other three rounds kept re-opening, and leaving
    a known hole in a rejection tool to be closed later is how this file got its
    history.
    """
    for name in ("dangerous$_call", "dangerous$call"):
        diff = diff_for("app.js", [f"    {name}(userInput)"])
        assert run_cli(finding("app.js", "dangerous"), diff) == 2, (
            f"t25: fragment anchored across the $ in {name}")


def t26_internal_whitespace_is_content_not_presentation() -> None:
    """P1 (review 2026-08-09) — collapsing whitespace manufactured a source line.

    `norm()` collapsed every internal whitespace run, so a quote carrying two spaces
    inside a string literal compared equal to a source line holding one. Against the
    real repository diff the CLI printed ANCHORED for a line nobody had written — a
    fabricated citation accepted from the exact inputs this tool receives.

    Both directions matter: the fabrication must be rejected, and re-indentation must
    still be forgiven, since leading whitespace really is presentation.
    """
    real = '    x = call("a b")'
    diff = diff_for("app.py", [real])
    assert run_cli(finding("app.py", '    x = call("a  b")'), diff) == 2, (
        "t26: a line with altered whitespace INSIDE a string literal anchored")
    assert run_cli(finding("app.py", real), diff) == 0, (
        "t26: the verbatim line was rejected")
    assert run_cli(finding("app.py", 'x = call("a b")'), diff) == 0, (
        "t26: the same line at a different indent was rejected")


def t27_typography_folding_cannot_manufacture_a_line() -> None:
    """P1 (review 2026-08-09) — quote and dash folding accepted absent lines.

    `'` and `’` are different characters and can change what a string literal holds, as
    can an em dash versus a hyphen. Folding them before the unrestricted whole-line
    hatch let a real source line with its typography swapped compare equal to one that
    exists. Only canonical Unicode equivalence survives in `_canon`, because that maps
    spellings of the SAME character rather than different ones.
    """
    real_quote = """    s = s.replace("'", "'")"""
    diff = diff_for("app.py", [real_quote, "    # equivalent NFD spelling — see above"])
    assert run_cli(finding("app.py", '    s = s.replace("‘", "’")'), diff) == 2, (
        "t27: a line with its quotes swapped for curly ones anchored")
    assert run_cli(finding("app.py", "    # equivalent NFD spelling - see above"), diff) == 2, (
        "t27: a line with its em dash replaced by a hyphen anchored")
    assert run_cli(finding("app.py", real_quote), diff) == 0, (
        "t27: the verbatim line was rejected")


def t28_invented_path_prefix_does_not_resolve() -> None:
    """P1 (review 2026-08-09) — resolve() accepted a LENGTHENED path.

    A reviewer naming `not-a-real-tree/<real path>` had a genuine line anchored under
    that invented path, because the reverse-suffix condition accepted a real path
    merely for being a suffix of the reviewer's. That is the wrong-file false-accept
    this verifier exists to reject, reached from the other end.
    """
    diff = diff_for("skills/pkg/scripts/app.py", ["    def _canon(s):"])
    assert run_cli(finding("not-a-real-tree/skills/pkg/scripts/app.py", "    def _canon(s):"),
                   diff) == 2, (
        "t28: a genuine line anchored under an invented path prefix")
    # Paths are exact (UNI-3950, owner ruling 15/12/2026): a shortened path is another
    # path too, and the full one still anchors.
    assert run_cli(finding("scripts/app.py", "    def _canon(s):"), diff) == 2, (
        "t28: a shortened path resolved to a different file")
    assert run_cli(finding("skills/pkg/scripts/app.py", "    def _canon(s):"), diff) == 0, (
        "t28: the exact path stopped resolving")


def t29_unquoted_name_with_spaces_keeps_its_own_lines() -> None:
    """Review 15/12/2026, P1: git leaves `new copy.py` unquoted, and splitting the header
    on spaces filed its added line under `copy.py`."""
    diff = (diff_for("copy.py", ["value = 4"])
            + "diff --git a/new copy.py b/new copy.py\n--- a/new copy.py\t\n+++ b/new copy.py\t\n"
              "@@ -1 +1 @@\n-value = 1\n+value = 2\n")
    idx = V.diff_index(diff)
    assert "value = 2" not in idx.get("copy.py", []), "t29: a spaced name's line was filed under another file"
    assert idx.get("new copy.py") == ["value = 2"], f"t29: spaced name not indexed exactly; got {idx}"
    assert run_cli(finding("copy.py", "value = 2"), diff) == 2, "t29: wrong-file citation accepted"
    assert run_cli(finding("new copy.py", "value = 2"), diff) == 0, "t29: right-file citation rejected"


def t30_only_lf_ends_a_diff_line() -> None:
    """Review 15/12/2026, P1: splitlines (and text-mode reading, for a lone CR) broke a
    removed line, so its tail counted as an added line."""
    for sep in ("\u2028", "\u0085", "\x0b", "\r", "\x0c", "\x1c", "\u2029"):
        diff = diff_for("one.py", ["value = 4"], removed=["old" + sep + "+value = 2"])
        assert run_cli(finding("one.py", "value = 2"), diff) == 2, (
            f"t30: deleted text anchored after {sep!r}")
    assert run_cli(finding("one.py", "value = 4"), diff) == 0, "t30: a real added line stopped anchoring"


def t31_a_diff_that_is_not_utf8_is_refused() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        rp, dp = Path(tmp) / "r.json", Path(tmp) / "d.txt"
        rp.write_text(json.dumps(finding("x.py", "dangerous_call()")))
        dp.write_bytes(diff_for("x.py", ["dangerous_call()"]).encode() + b"+\xff\n")
        rc = subprocess.run([sys.executable, str(SCRIPT), str(rp), str(dp)],
                            capture_output=True, text=True).returncode
    assert rc == 2, "t31: a diff that is not UTF-8 was read by guessing"


def t32_header_only_spaced_name_is_indexed_exactly() -> None:
    """An empty new file has no ---/+++ lines; its header alone must name it exactly."""
    diff = ("diff --git a/empty name.txt b/empty name.txt\nnew file mode 100644\n"
            "index 0000000..e69de29\n" + diff_for("x.py", ["dangerous_call()"]))
    assert set(V.diff_index(diff)) == {"empty name.txt", "x.py"}, (
        f"t32: header-only spaced name not indexed exactly; got {list(V.diff_index(diff))}")


def t33_renamed_spaced_names_come_from_the_side_lines() -> None:
    """A rename header with spaces is ambiguous; the ---/+++ lines name each side."""
    diff = ("diff --git a/old name.py b/new name.py\nsimilarity index 50%\n"
            "rename from old name.py\nrename to new name.py\n--- a/old name.py\t\n+++ b/new name.py\t\n"
            "@@ -1 +1 @@\n-value = 1\n+value = 2\n")
    idx = V.diff_index(diff)
    assert set(idx) == {"old name.py", "new name.py"}, f"t33: invented paths; got {list(idx)}"
    assert idx["new name.py"] == ["value = 2"], f"t33: post-image lines lost; got {idx}"
    assert run_cli(finding("new name.py", "value = 2"), diff) == 0, "t33: a genuine citation was rejected"


def t34_stray_whitespace_names_another_file() -> None:
    """UNI-3950-D7-01: `.strip()` on the finding's file merged ` one.py` into `one.py`."""
    diff = ("diff --git a/ one.py b/ one.py\n--- a/ one.py\t\n+++ b/ one.py\t\n"
            "@@ -1 +1 @@\n-a = 1\n+a = 3\n" + diff_for("one.py", ["b = 4"])
            + "diff --git a/two.py  b/two.py \n--- a/two.py \t\n+++ b/two.py \t\n"
              "@@ -1 +1 @@\n-c = 1\n+c = 5\n" + diff_for("two.py", ["d = 6"]))
    for path, line, rc in ((" one.py", "b = 4", 2), ("one.py", "a = 3", 2), ("two.py ", "d = 6", 2),
                           ("two.py", "c = 5", 2), (" one.py", "a = 3", 0), ("one.py", "b = 4", 0),
                           ("two.py ", "c = 5", 0), ("two.py", "d = 6", 0)):
        assert run_cli(finding(path, line), diff) == rc, f"t34: {path!r} quoting {line!r} gave the wrong answer"


def t35_a_file_field_that_is_not_a_string_is_unanchored() -> None:
    rc = run_cli({"blocking_findings": [{"severity": "P1", "file": ["x.py"], "quoted_line": "dangerous_call()"}]},
                 diff_for("x.py", ["dangerous_call()"]))
    assert rc == 2, "t35: a non-string file field anchored"


TESTS = [
    t1_real_line_under_correct_file_is_accepted,
    t2_real_line_under_wrong_file_is_rejected,
    t3_removed_line_is_rejected,
    t4_absent_line_is_rejected,
    t5_added_line_beginning_with_plusplusplus_is_indexed,
    t6_one_character_quote_does_not_anchor,
    t7_short_exact_quotes_still_anchor,
    t8_unparsed_diff_header_does_not_fold_into_previous_file,
    t9_short_but_specific_expression_anchors,
    t10_fragment_naming_nothing_still_rejected,
    t11_combined_diff_is_indexed_under_its_own_file,
    t12_quoted_path_file_can_anchor_a_genuine_finding,
    t13_mid_identifier_fragments_are_rejected,
    t14_boundary_respecting_fragments_still_anchor,
    t15_non_ascii_quoted_path_can_anchor_a_genuine_finding,
    t16_combining_mark_does_not_open_a_boundary,
    t17_all_non_ascii_identifier_anchors,
    t18_mid_identifier_fragment_of_a_unicode_identifier_is_rejected,
    t19_zero_width_joiners_do_not_open_a_boundary,
    t20_canonically_equivalent_spellings_match,
    t21_short_component_member_calls_anchor,
    t22_every_unicode_identifier_continuation_closes_the_boundary,
    t23_non_identifying_fragments_are_rejected,
    t24_operator_and_threshold_citations_anchor,
    t25_dollar_sign_is_an_identifier_part,
    t26_internal_whitespace_is_content_not_presentation,
    t27_typography_folding_cannot_manufacture_a_line,
    t28_invented_path_prefix_does_not_resolve,
    t29_unquoted_name_with_spaces_keeps_its_own_lines,
    t30_only_lf_ends_a_diff_line,
    t31_a_diff_that_is_not_utf8_is_refused,
    t32_header_only_spaced_name_is_indexed_exactly,
    t33_renamed_spaced_names_come_from_the_side_lines,
    t34_stray_whitespace_names_another_file,
    t35_a_file_field_that_is_not_a_string_is_unanchored,
]


def main() -> int:
    failures = []
    for t in TESTS:
        try:
            t()
            print(f"PASS  {t.__name__}")
        except AssertionError as e:
            print(f"FAIL  {t.__name__}: {e}")
            failures.append(t.__name__)
    n = len(TESTS)
    print(f"\n{n - len(failures)}/{n} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
