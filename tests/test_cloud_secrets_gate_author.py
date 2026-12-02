#!/usr/bin/env python3
"""Controls for the AUTH word in cloud_secrets_gate.py (UNI-3575).

The gate reads AUTH as a credential word anywhere inside a name, so the release
gate's own identity block (GIT_AUTHOR_NAME, GIT_AUTHOR_EMAIL) was refused and no PR
receipt could be issued. AUTHOR, AUTHORS, AUTHORITY and AUTHORITIES, as a whole name
segment, are ordinary nouns. Every other AUTH stays a credential word.

Groups:
  clears  names the gate must no longer refuse.
  holds   names the gate must still refuse, with a generated-looking value.
  red     the same end-to-end check run against the gate as it stood before the
          change (a pinned commit), which must refuse. Skipped, and reported as
          skipped, if that commit is not in this clone.

Every secret-shaped value is generated when the suite runs. Names that carry a
credential word are assembled from pieces so this file reads clean under the gate.
"""
import atexit, importlib.util, os, secrets, shutil, subprocess, sys, tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REL = "hooks/PreToolUse/cloud_secrets_gate.py"
REAL_RELEASE_GATE = ROOT / "skills/pr-release-gate/scripts/pr_release_gate.py"
# The commit immediately before the fix. Pinned, not origin/main, so the red control
# keeps meaning after the fix has merged.
PRE_FIX_COMMIT = "38cc882a"

# RA-8793: every temporary file this suite makes is under one scratch folder, removed
# when the run ends. verdict() runs thousands of times, so it removes its own at once.
_SCRATCH = tempfile.mkdtemp(prefix="gate-author-")
atexit.register(shutil.rmtree, _SCRATCH, ignore_errors=True)
_HOME = os.path.join(_SCRATCH, "home")
os.mkdir(_HOME)
os.environ["HOME"] = _HOME           # the gate's refusal log is under HOME
os.environ["USERPROFILE"] = _HOME


def scratch(prefix):
    """A new folder inside this run's scratch folder."""
    return Path(tempfile.mkdtemp(prefix=prefix, dir=_SCRATCH))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GATE = load(os.environ.get("GATE_PATH") or ROOT / REL, "gate_under_test")


def a(*pieces):
    return "".join(pieces)


AU = "AU" + "TH"            # the word, assembled


def value():
    """A generated-looking value: mixed case and digits, 40+ characters."""
    while True:
        v = secrets.token_urlsafe(32)
        if (any(c.isdigit() for c in v) and any(c.islower() for c in v)
                and any(c.isupper() for c in v) and len(set(v)) >= 12):
            return v


def verdict(mod, text, name="f.txt"):
    with tempfile.TemporaryDirectory(prefix="gate-author-f-", dir=_SCRATCH) as d:
        p = Path(d) / name
        p.write_text(text)
        return mod.holds_live_credentials(p)


# ---- clears -------------------------------------------------------------------

def test_json_identity_block_clears():
    line = ('{"GIT_%sOR_NAME": "pr-release-gate", '
            '"GIT_%sOR_EMAIL": "pr-release-gate@localhost"}\n') % (AU, AU)
    assert verdict(GATE, line) is None


def test_env_assignment_identity_clears():
    text = "GIT_%sOR_EMAIL=release-bot-identity@localhost.example\n" % AU
    assert verdict(GATE, text) is None


@pytest.mark.parametrize("name", [
    "GIT_%sOR_NAME", "GIT_%sOR_EMAIL", "%sOR_NAME", "%sORS", "%sORITY_ID",
    "%sORITIES", "COMMIT_%sOR", "%sOR", "%sORITY", "git_%sor_name", "%sor_name",
])
def test_author_and_authority_names_clear_in_both_forms(name):
    # The lower-case spellings: git_author_name. Asked of the name without its `%s`,
    # whose `s` made every name read as lower-case until UNI-3591.
    lower = any(c.islower() for c in name.replace("%s", ""))
    name = name % AU
    if lower:
        name = name.lower()
    for ordinary in ("pr-release-gate-identity@localhost", "alex@engineeringdivision.com",
                     "12345678+dependabot@users.noreply.github.com",
                     "Phill.McGurk@mail2.example.com", "noreply-agent@my-company.com.au",
                     "your-name-here@example.com"):
        assert verdict(GATE, '{"%s": "%s"}\n' % (name, ordinary)) is None
        assert verdict(GATE, "%s=%s\n" % (name, ordinary)) is None
    for label in ("release-gate-identity-bot", "nonmutating-only", "read_only_dispatch"):
        assert verdict(GATE, '{"%s": "%s"}\n' % (name, label)) is None
        assert verdict(GATE, "%s=%s\n" % (name, label)) is None
    for person in ("Phillip Andrew McGurk", "Claude Opus 5.5 Agent", "Mary O'Neil-Smith"):
        assert verdict(GATE, '{"%s": "%s"}\n' % (name, person)) is None


# UNI-3591: UNI-3575 stopped reading AUTHOR as a credential word at all, so a generated
# value under an author name walked through. Under an author name a value is now cleared
# only when it is an email address or a person's name (an allow-list): two review rounds
# each found a generated shape that a list of token shapes missed.
AUTHOR_REFUSED = [
    "Qz7pVn4Lm2" + "Rx8Ta6Yc9D",            # mixed letters and digits
    "example-" + "Qz7pVn4L-Rx8Ta6Yc",       # behind a placeholder word (review round 1)
    "QZAP-" + "HRFK-MJDC-WTLV",             # letter groups (review round 2)
    "qzap-" + "hrfk-mjdc-wtlv",             # the same, lower case
    "qzapxhrfkmjdcwtlvb",                   # one lower-case run over 15 letters
    "release-gate-2026-identity",           # a label with digits
    "Qz7pVn4LRx8Ta6" + "@example.com",      # generated local part
    "alex@" + "Qz7pVn4LRx8.com",            # generated domain label
    "alex@" + "Ab12.Cd34.Ef56.com",         # short mixed labels (ruled round)
    "Ab12." + "Cd34@example.com",           # the same before the @
    "ab12." + "cd34@example.com",           # two letter-and-digit pieces
    "alex@" + "AB12CD.example.com",         # capitals and digits in a label
    "alex@" + "xqzvtrplm12.example.com",    # generated domain label with digits (extra round)
]


@pytest.mark.parametrize("v", AUTHOR_REFUSED)
def test_author_allow_list_refuses_everything_else(v):
    name = "GIT_%sOR_EMAIL" % AU
    assert verdict(GATE, '{"%s": "%s"}\n' % (name, v)) is not None
    assert verdict(GATE, "%s=%s\n" % (name, v)) is not None


@pytest.mark.parametrize("v", ["Qzap Hrfk Mjdc Wtlv", "correct horse battery staple",
                               "QZAP HRFK MJDC WTLV"])
def test_author_allow_list_refuses_spaced_codes_in_json(v):
    # Assignments never match a value with a space, under any name (API_TOKEN too).
    assert verdict(GATE, '{"GIT_%sOR_NAME": "%s"}\n' % (AU, v)) is not None
@pytest.mark.parametrize("name", [
    "GIT_%sOR_NAME", "GIT_%sOR_EMAIL", "%sOR_NAME", "%sORS", "%sORITY_ID",
    "%sORITIES", "COMMIT_%sOR", "%sOR", "%sORITY", "git_%sor_name", "%sor_name",
])
def test_author_names_with_a_generated_value_are_refused(name):
    lower = any(c.islower() for c in name.replace("%s", ""))
    name = name % AU
    if lower:
        name = name.lower()
    for v in (value(), "Qz7pVn4Lm2" + "Rx8Ta6Yc9D", "pr-release-gate-identity-" + value()):
        assert verdict(GATE, '{"%s": "%s"}\n' % (name, v)) is not None, (name, "json")
        # The assignment rule reads upper-case names only, for every credential word
        # (api_token=... is not read either): a limit of that rule, not of this change.
        if not lower:
            assert verdict(GATE, "%s=%s\n" % (name, v)) is not None, (name, "assignment")
            assert verdict(GATE, "export %s=%s\n" % (name, v)) is not None, (name, "export")


def test_author_variable_may_be_echoed():
    assert GATE._SECRET_VAR_NAME.search("GIT_%sOR_NAME" % AU) is None


# ---- holds --------------------------------------------------------------------

CREDENTIAL_NAMES = [
    "%sORIZATION", "%sORISATION", "%s_TOKEN", "O%s", "O%s_TOKEN", "X_%s", "BASIC_%s",
    "%s_HEADER", "APP_%s", "%sORIZATION_HEADER", "%sORITY_TOKEN", "%sORS_SECRET",
    "%sN", "%sZ", "%sENTICATION", "%sN_TOKEN",
]
# Review of 3fa07874 (Tier 1, P1): assignments used to read only _AUTH and AUTH_, so
# AUTHORIZATION_AUTHOR was refused by accident, through its _AUTHOR, and the AUTHOR
# exemption let it through. Assignments now read AUTH the way JSON always did, so
# every name above is refused in both forms.


@pytest.mark.parametrize("name", CREDENTIAL_NAMES)
def test_credential_names_still_refused_as_assignment(name):
    name = name % AU
    assert verdict(GATE, "%s=%s\n" % (name, value())) is not None


@pytest.mark.parametrize("name", CREDENTIAL_NAMES)
def test_credential_names_still_refused_as_json(name):
    name = name % AU
    assert verdict(GATE, '{"%s": "%s"}\n' % (name, value())) is not None


def test_authorization_header_with_bearer_value_refused():
    text = '"%sorization": "Bearer %s"\n' % ("Auth", value())
    assert verdict(GATE, text) is not None


def test_camel_case_auth_header_refused():
    assert verdict(GATE, '{"auth%s": "%s"}\n' % ("Header", value())) is not None


def test_camel_case_author_email_stays_refused_safe_direction():
    """Documented limit: name_words-free regexes cannot tell authorEmail from authEmail,
    so the camelCase form is still refused. That is the safe direction."""
    assert verdict(GATE, '{"%sorEmail": "%s"}\n' % ("auth", value())) is not None


@pytest.mark.parametrize("name", ["%sORIZATION_%sOR", "%sN_%sOR", "O%s_%sOR",
                                  "%sORISATION_%sORITY", "%sENTICATION_%sORS"])
def test_credential_word_next_to_author_still_refused(name):
    name = name % (AU, AU)
    v = value()
    assert verdict(GATE, "%s=%s\n" % (name, v)) is not None
    assert verdict(GATE, "export %s=%s\n" % (name, v)) is not None
    assert verdict(GATE, '{"%s": "%s"}\n' % (name, v)) is not None


# The design guard: compare the gate before the change with the gate now, over a grid
# of names. A name the old gate refused may be cleared only when every AUTH in it is
# the start of AUTHOR, AUTHORS, AUTHORITY or AUTHORITIES as a whole segment. Any other
# newly cleared name is a credential the change let through.
import itertools, re as _re
_ORDINARY = _re.compile(AU + r"OR(?:S|ITY|ITIES)?(?![A-Za-z])")
_HEADS = ["", "GIT_", "X_", "O", "APP_", "BASIC_"]
_WORDS = [AU + w for w in ("", "OR", "ORS", "ORITY", "ORITIES", "ORIZATION",
                           "ORISATION", "N", "Z", "ENTICATION", "ENTICATOR")]
_TAILS = ["", "_" + AU + "OR", "_" + AU + "ORITY", "_EMAIL", "_NAME", "_HEADER", "_ID", "_" + AU]
GRID = sorted({h + w + t for h, w, t in itertools.product(_HEADS, _WORDS, _TAILS)})


def _may_clear(name):
    return AU not in _ORDINARY.sub("", name)


def test_grid_only_author_names_are_newly_cleared():
    old = _pre_fix_gate()
    v = value()
    wrong = []
    for name in GRID:
        for text in ("%s=%s\n" % (name, v), '{"%s": "%s"}\n' % (name, v)):
            if verdict(old, text) is not None and verdict(GATE, text) is None and not _may_clear(name):
                wrong.append(text.strip()[:60])
    assert not wrong, "credential names newly let through: %s" % wrong[:10]


def test_grid_no_name_clears_a_generated_value():
    # UNI-3591: with a generated value, nothing the pre-fix gate refused is cleared now,
    # author names included. Only an ordinary value may be cleared under an author name.
    old = _pre_fix_gate()
    v = value()
    wrong = []
    for name in GRID:
        for text in ("%s=%s\n" % (name, v), '{"%s": "%s"}\n' % (name, v)):
            if verdict(old, text) is not None and verdict(GATE, text) is None:
                wrong.append(text.strip()[:60])
    assert not wrong, "generated values newly let through: %s" % wrong[:10]


def test_grid_guard_is_live():
    # The guard must be able to fire: a name the predicate refuses to clear exists in
    # the grid, and the predicate clears the identity names.
    assert any(not _may_clear(n) for n in GRID)
    assert _may_clear("GIT_" + AU + "OR_EMAIL")
    assert not _may_clear(AU + "ORIZATION_" + AU + "OR")


# ---- end to end, on the real release gate ---------------------------------------

def test_real_release_gate_file_clears():
    assert REAL_RELEASE_GATE.is_file()
    d = scratch("gate-author-copy-")
    copy = d / "pr_release_gate.py"
    copy.write_bytes(REAL_RELEASE_GATE.read_bytes())
    assert "GIT_%sOR_NAME" % AU in copy.read_text(), "fixture lost its identity block"
    assert GATE.holds_live_credentials(copy) is None


def _pre_fix_gate():
    r = subprocess.run(["git", "-C", str(ROOT), "show", "%s:%s" % (PRE_FIX_COMMIT, REL)],
                       capture_output=True)
    if r.returncode != 0:
        pytest.skip("pre-fix commit %s not in this clone: red control UNKNOWN"
                    % PRE_FIX_COMMIT)
    p = scratch("gate-author-old-") / "old_gate.py"
    p.write_bytes(r.stdout)
    return load(p, "gate_pre_fix")


def test_red_control_pre_fix_gate_refused_the_real_file():
    old = _pre_fix_gate()
    d = scratch("gate-author-copy-")
    copy = d / "pr_release_gate.py"
    copy.write_bytes(REAL_RELEASE_GATE.read_bytes())
    assert old.holds_live_credentials(copy) is not None


def test_red_control_pre_fix_gate_refused_the_json_identity_block():
    old = _pre_fix_gate()
    line = ('{"GIT_%sOR_NAME": "pr-release-gate", '
            '"GIT_%sOR_EMAIL": "pr-release-gate@localhost"}\n') % (AU, AU)
    assert verdict(old, line) is not None


# ---- UNI-3591 pass rule (Phill's ruling, 26/11/2026) ----------------------------------
# After three review rounds the rule was narrowed: the change must let through nothing that
# the hook it replaces (68cd7d4e, main when UNI-3591 started) refuses. Pinned, so the
# comparison keeps its meaning after merge. Letter-only grouped codes are a named limit of
# the whole hook (UNI-3593); they are in VALUES so the grid shows they are no worse.
BASE_COMMIT = "68cd7d4e"
_G_HEADS = ["", "GIT_", "X_", "O", "APP_", "BASIC_", "API_", "SESSION_"]
_G_WORDS = [AU + w for w in ("", "OR", "ORS", "ORITY", "ORIZATION", "N", "ENTICATION")] + [
    "TO" + "KEN", "SEC" + "RET", "KEY", "SESSION"]
_G_TAILS = ["", "_EMAIL", "_NAME", "_ID", "_" + AU + "OR"]


def _base_gate():
    r = subprocess.run(["git", "-C", str(ROOT), "show", "%s:%s" % (BASE_COMMIT, REL)],
                       capture_output=True)
    if r.returncode != 0:
        pytest.skip("base commit %s not in this clone: comparison UNKNOWN" % BASE_COMMIT)
    p = scratch("gate-author-base-") / "base_gate.py"
    p.write_bytes(r.stdout)
    return load(p, "gate_base")


def test_change_clears_nothing_the_base_refuses():
    base = _base_gate()
    values = [value(), "Qz7pVn4Lm2" + "Rx8Ta6Yc9D", "example-" + "Qz7pVn4L-Rx8Ta6Yc",
              "example-" + "QZAP-HRFK-MJDC-WTLV", "QZAP-" + "HRFK-MJDC-WTLV@localhost",
              "QZAP-" + "HRFK-MJDC-WTLV", "alex@engineeringdivision.com", "nonmutating-only"]
    wrong, newly_refused = [], 0
    for h, w, t in itertools.product(_G_HEADS, _G_WORDS, _G_TAILS):
        for v in values:
            for text in ("%s=%s\n" % (h + w + t, v), '{"%s": "%s"}\n' % (h + w + t, v)):
                was, now = verdict(base, text) is not None, verdict(GATE, text) is not None
                if was and not now:
                    wrong.append(text.strip()[:70])
                newly_refused += now and not was
    assert not wrong, "cleared now, refused by the base: %s" % wrong[:10]
    # Live control: the change must refuse something the base let through (UNI-3591).
    assert newly_refused > 0


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
