"""One place that makes a hook's stderr comparable across machines, for every golden comparison.

The block-event tests compare a gate's message byte for byte with what the gate said before block
events existed. The only text that legitimately differs between machines is a temp folder and the
separator after it (`<TMP>\\repox` on Windows, `<TMP>/repox` elsewhere; `/var/...` vs `/private/var/...`
on macOS). `neutral` replaces every spelling of the temp roots with `<TMP>` and turns the separators
of the path that follows into `/`; it touches nothing else. Both the observed text and the stored
golden pass through it, and no test normalises anything itself.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import tempfile
from pathlib import Path

# Every block-event test folder is made here, and its name always holds a space. A command built
# from an unquoted path then splits on EVERY machine, not only on the Mac Mini, whose disk name has
# spaces (UNI-3814: found there twice, as `git -C {repo}` and `bash {root}/write.sh`). The guard
# test in tests/test_block_event_golden.py refuses a temp folder or a command made any other way.
SPACED_PREFIX = "block events "


def tempdir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(prefix=SPACED_PREFIX)


def command(*argv: object) -> str:
    """A shell command line from its words, each quoted: the only way a test builds one."""
    return shlex.join(str(a) for a in argv)

_PATH_AFTER_ROOT = re.compile(r"<TMP>[^\s'\"`]*")


def root_spellings(root: str) -> list[str]:
    """Every way a temp root can be printed: as given, resolved, escaped, with forward slashes."""
    out: list[str] = []
    for base in (root, os.path.realpath(root)):
        for form in (base, base.replace("\\", "\\\\"), base.replace("\\", "/")):
            if form and form not in out:
                out.append(form)
    return sorted(out, key=len, reverse=True)  # longest first, so a prefix never eats a longer form


def neutral(text: str, roots: tuple[str, ...] = ()) -> str:
    for root in roots:
        for form in root_spellings(root):
            text = text.replace(form, "<TMP>")
    return _PATH_AFTER_ROOT.sub(lambda m: m.group(0).replace("\\\\", "/").replace("\\", "/"), text)


def load_golden(path: Path) -> dict:
    """The stored decisions, passed through `neutral` like the observed ones."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {name: {"code": row["code"], "stderr": neutral(row["stderr"])} for name, row in data.items()}
