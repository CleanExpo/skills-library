#!/usr/bin/env python3
"""Positive control for the estate-watch suite.

Each mutation re-introduces one defect the suite is meant to catch, in a temporary copy of the
skill. The suite must go red on every one; exit 1 if any mutation survives or no longer applies.

    python3 skills/estate-watch/tests/positive_control.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
M = [
    ("budget annotation ignored", "scripts/ew_common.py",
     'BUDGET = re.compile(r"Actions budget', 'BUDGET = re.compile(r"NEVERMATCH Actions budget'),
    ("public-only repo listing", "scripts/ew_common.py",
     'paged("user/repos?affiliation=owner&sort=full_name", None)', 'paged("users/CleanExpo/repos", None)'),
    ("log lines kept instead of pattern names", "scripts/ew_keys.py",
     'return sorted({k for k, rx in LOG_PATTERNS if rx.search(text or "")})',
     'return sorted({k for k, rx in LOG_PATTERNS if rx.search(text or "")} | set((text or "").splitlines()))'),
    ("scheduled runs on older commits missed", "scripts/ew_red.py",
     'if wid in seen_workflows or run.get("conclusion") not in RED:',
     'if True:'),
    ("answered items never dropped", "scripts/ew_decisions.py",
     '        if state is True:\n', '        if state is True and False:\n'),
    ("decision cap lifted", "scripts/ew_common.py", "MAX_DECISIONS = 7", "MAX_DECISIONS = 8"),
    ("no backup of prior bytes", "install/install_estate_watch.py",
     '        shutil.copy2(path, bak)\n', '        pass\n'),
    ("unreadable repo shown as green", "scripts/ew_red.py",
     '        res["error"] = str(e)\n        return res\n    except (KeyError',
     '        return res\n    except (KeyError'),
    ("redactor removed", "scripts/ew_common.py",
     '    return EMAIL.sub("[email]", SECRET.sub("[redacted]", s))', '    return s'),
]
M += [
    ("a command's own error words copied", "scripts/ew_common.py",
     'return ", ".join(found) or "reason not shown"', 'return text'),
    ("handoff words copied into the card", "scripts/ew_decisions.py",
     'count[where] = count.get(where, 0) + 1', 'count[where + _] = 1'),
    ("commit walk is linear, not galloping", "scripts/ew_red.py",
     "step = 1 if step == 0 else step * 2", "step += 1"),
    ("empty repository reported as UNAVAILABLE", "scripts/ew_red.py",
     'if "Branch not found" in str(e) and "/branches/" in str(e):', 'if False:'),
    ("workflow activity ignored", "scripts/ew_keys.py",
     '    """\'disabled\', \'idle\' (no run in 30 days), \'green\', \'red\' or \'unknown\' for one workflow file."""\n',
     '    """x"""\n    return "unknown"\n'),
    ("listed secret blamed for another missing input", "scripts/ew_keys.py",
     "                    auth = sorted(set(pats) & AUTH_PATTERNS)\n",
     "                    auth = sorted(set(pats) & (AUTH_PATTERNS | MISSING_PATTERNS))\n"),
    ("infrequent workflows not enumerated", "scripts/ew_red.py",
     "    for w in wfs:\n        if w.get(\"state\") != \"active\"", "    for w in []:\n        if w.get(\"state\") != \"active\""),
    ("preview environments read", "scripts/ew_keys.py",
     'if "-pr-" not in e.get("name", "")', 'if True'),
    ("environment secret read failure ignored", "scripts/ew_keys.py",
     '                return None, "environment %s secrets unreadable: %s" % (env.get("name"), e)\n',
     '                continue\n'),
    ("partial repo read called green", "scripts/ew_red.py",
     '             and not r.get("gaps")]', '             ]'),
    ("corrupt seed file silently empties the card", "scripts/estate_watch.py",
     '        unavailable.append("decisions-seed.json unreadable (%s): seeded items not shown"',
     '        (lambda *a: None)("decisions-seed.json unreadable (%s): seeded items not shown"'),
    ("unreadable PR silently dropped", "scripts/ew_decisions.py",
     '    if unread:\n', '    if False:\n'),
    ("environment name not URL-encoded", "scripts/ew_keys.py",
     'quote(env["name"], safe="")', 'env["name"].replace(" ", "%20")'),
    ("reports written unredacted", "scripts/estate_watch.py",
     '            fh.write(redact(text))\n', '            fh.write(text)\n'),
    ("URL credentials kept", "scripts/ew_common.py",
     '    s = URL_CRED.sub(', '    s = (lambda *a: a[1])('),
    ("fixed temp name", "scripts/estate_watch.py",
     'prefix=os.path.basename(path) + ".", suffix=".tmp")', 'prefix="", suffix="") and None or (os.open(path + ".tmp", os.O_CREAT | os.O_WRONLY), path + ".tmp")'),
    ("installer prints raw stderr", "install/install_estate_watch.py",
     '    return cell(text, 160)', '    return text'),
    ("fractional seconds crash", "scripts/ew_common.py",
     '    s = re.sub(r"\\.\\d+(?=Z|[+-]\\d\\d:?\\d\\d$)", "", s)', '    s = s'),
    ("workflow comments read as references", "scripts/ew_keys.py",
     'code = re.sub(r"(?m)(^|\\s)#.*$", r"\\1", text)', 'code = text'),
    ("malformed gh JSON crashes", "scripts/ew_decisions.py",
     '        return [], "gh search prs: output was not JSON"', '        raise'),
    ("backup overwritten in the same second", "install/install_estate_watch.py",
     '        while os.path.exists(bak):', '        while False:'),
    ("unreadable repos answer the budget question", "scripts/ew_decisions.py",
     '            return None                    # an unread repository', '            return True                    # an unread repository'),
    ("rate-limited gh reported as a dead login", "scripts/ew_keys.py",
     'elif rc == 124 or (dead_rx and not re.search(dead_rx, text)):', 'elif rc == 124:'),
    ("lower bound for undatable failure dropped", "scripts/ew_red.py",
     'if f.get("red_since") is None and f.get("seen_at"):', 'if False:'),
]

bad = 0
for name, rel, old, new in M:
    d = tempfile.mkdtemp()
    dst = os.path.join(d, "estate-watch")
    shutil.copytree(SKILL, dst)
    p = os.path.join(dst, rel)
    s = open(p).read()
    if old not in s:
        print("MUTATION DID NOT APPLY:", name); bad += 1; continue
    open(p, "w").write(s.replace(old, new, 1))
    r = subprocess.run([sys.executable, os.path.join(dst, "tests", "test_estate_watch.py")],
                       capture_output=True, text=True)
    red = r.returncode != 0
    print("%-45s suite %s" % (name, "RED (caught)" if red else "GREEN (NOT CAUGHT)"))
    bad += 0 if red else 1
    shutil.rmtree(d)
print("uncaught or unapplied:", bad)
sys.exit(1 if bad else 0)
