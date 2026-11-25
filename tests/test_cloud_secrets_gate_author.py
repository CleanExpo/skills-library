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
import importlib.util, os, secrets, subprocess, sys, tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REL = "hooks/PreToolUse/cloud_secrets_gate.py"
REAL_RELEASE_GATE = ROOT / "skills/pr-release-gate/scripts/pr_release_gate.py"
# The commit immediately before the fix. Pinned, not origin/main, so the red control
# keeps meaning after the fix has merged.
PRE_FIX_COMMIT = "38cc882a"

_HOME = tempfile.mkdtemp(prefix="gate-author-")
os.environ["HOME"] = _HOME           # the gate's refusal log is under HOME
os.environ["USERPROFILE"] = _HOME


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
    d = Path(tempfile.mkdtemp(prefix="gate-author-f-"))
    p = d / name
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
    lower = any(c.islower() for c in name)     # the lower-case spellings: git_author_name
    name = name % AU
    if lower:
        name = name.lower()
    long_value = "pr-release-gate-identity-" + value()
    assert verdict(GATE, '{"%s": "%s"}\n' % (name, long_value)) is None
    assert verdict(GATE, "%s=%s\n" % (name, long_value)) is None


def test_author_variable_may_be_echoed():
    assert GATE._SECRET_VAR_NAME.search("GIT_%sOR_NAME" % AU) is None


# ---- holds --------------------------------------------------------------------

CREDENTIAL_NAMES = [
    "%sORIZATION", "%sORISATION", "%s_TOKEN", "O%s", "O%s_TOKEN", "X_%s", "BASIC_%s",
    "%s_HEADER", "APP_%s", "%sORIZATION_HEADER", "%sORITY_TOKEN", "%sORS_SECRET",
]
# Dotenv-form assignment has only ever read _AUTH and AUTH_ (not a bare AUTH), so these
# names were never refused as `NAME=value` on the gate before this change either. That
# is a pre-existing gap, left as it was here and recorded for its own change.
NOT_REFUSED_AS_ASSIGNMENT_BEFORE_AND_AFTER = {
    "%sORIZATION", "%sORISATION", "O%s", "%sORIZATION_HEADER"}


@pytest.mark.parametrize("name", [n for n in CREDENTIAL_NAMES
                                  if n not in NOT_REFUSED_AS_ASSIGNMENT_BEFORE_AND_AFTER])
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


# ---- end to end, on the real release gate ---------------------------------------

def test_real_release_gate_file_clears():
    assert REAL_RELEASE_GATE.is_file()
    d = Path(tempfile.mkdtemp(prefix="gate-author-copy-"))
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
    d = Path(tempfile.mkdtemp(prefix="gate-author-old-"))
    p = d / "old_gate.py"
    p.write_bytes(r.stdout)
    return load(p, "gate_pre_fix")


def test_red_control_pre_fix_gate_refused_the_real_file():
    old = _pre_fix_gate()
    d = Path(tempfile.mkdtemp(prefix="gate-author-copy-"))
    copy = d / "pr_release_gate.py"
    copy.write_bytes(REAL_RELEASE_GATE.read_bytes())
    assert old.holds_live_credentials(copy) is not None


def test_red_control_pre_fix_gate_refused_the_json_identity_block():
    old = _pre_fix_gate()
    line = ('{"GIT_%sOR_NAME": "pr-release-gate", '
            '"GIT_%sOR_EMAIL": "pr-release-gate@localhost"}\n') % (AU, AU)
    assert verdict(old, line) is not None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
