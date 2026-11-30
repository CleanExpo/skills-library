#!/usr/bin/env python3
"""bin/heygen-key-setup and bin/do-db-migration-status must keep their secrets off every child's
command line. Process arguments are visible to every process on the machine (`ps`), so a key in
`curl -H "X-Api-Key: $KEY"`, `op item create credential=$KEY` or `psql "$uri"` leaks even when
stdout and stderr are discarded (review finding, 28/11/2026).

Each script runs with fake `open`, `pbpaste`, `pbcopy`, `curl`, `op`, `doctl` and `psql`
binaries first on PATH. Every fake records its argv, its environment and its stdin to a
folder, so the assertions are on what the children were actually handed, not on how the
script reads. A fake key and a fake connection string stand in for the real values.

Positive control: the fakes DO see the secret where it is allowed (curl's stdin config, the
0600 op template, psql's environment), so "the secret appeared nowhere" cannot pass vacuously.
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks" / "lib"))
from user_home import home_env  # noqa: E402

ROOT = Path(os.environ.get("SKILLS_LIBRARY_ROOT", Path(__file__).resolve().parents[1]))
HEYGEN = Path(os.environ.get("HEYGEN_SCRIPT", ROOT / "bin/heygen-key-setup"))
DO_DB = Path(os.environ.get("DO_DB_SCRIPT", ROOT / "bin/do-db-migration-status"))

FAKE_KEY = "FAKEKEY-0123456789abcdefghijklmnop"          # 36 chars, no shell metacharacters
FAKE_PW = "FAKE_SECRET_pw_9f8e7d"
FAKE_URI = f"postgresql://reader:{FAKE_PW}@db.example.internal:25060/defaultdb?sslmode=require"

RECORDER = r'''#!/bin/bash
# Fake %(name)s: record argv, environment and stdin, then behave like %(name)s would.
rec="$RECORD_DIR/%(name)s.$$"
printf '%%s\n' "$@" > "$rec.argv"
env > "$rec.env"
if [ ! -t 0 ]; then cat > "$rec.stdin"; fi
%(body)s
'''

FAKES = {
    "open": "exit 0",
    "pbpaste": 'printf "%s\\n" "$FAKE_KEY"',
    "pbcopy": "exit 0",
    "curl": r'''for a in "$@"; do [ "$a" = "-K" ] && saw_k=1; done
if [ -n "${saw_k:-}" ]; then printf 200; else printf 401; fi''',
    "op": r'''# record the template's content and mode while it exists: the script removes it on exit
for a in "$@"; do
  if [ -f "$a" ]; then cp "$a" "$rec.template"; stat -f '%Lp' "$a" > "$rec.template-mode" 2>/dev/null || stat -c '%a' "$a" > "$rec.template-mode"; fi
done
[ -n "${FAKE_OP_FAIL:-}" ] && exit 1
exit 0''',
    "doctl": r'''case "$*" in
  *"databases list"*) printf 'id-1\tcluster-a\tpg\nid-2\tcache-b\tredis\n' ;;
  *"databases connection id-1"*) printf '%s\n' "$FAKE_URI" ;;
  *) exit 1 ;;
esac''',
    "psql": r'''printf 'BEGIN\n3 applied, latest 20261001_init\nCOMMIT\n' ''',
}


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bin-argv-"))
        self.bin = self.tmp / "fakebin"
        self.rec = self.tmp / "rec"
        self.home = self.tmp / "home"
        for d in (self.bin, self.rec, self.home):
            d.mkdir()
        for name, body in FAKES.items():
            p = self.bin / name
            p.write_text(RECORDER % {"name": name, "body": body})
            p.chmod(0o755)
        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            **home_env(self.home),
            "TMPDIR": str(self.tmp),
            "RECORD_DIR": str(self.rec),
            "FAKE_KEY": FAKE_KEY,
            "FAKE_URI": FAKE_URI,
            "TERM": "dumb",
            "SKILLS_LIBRARY_ROOT": str(ROOT),  # the scripts find their shared helpers through it
        }

    def run_script(self, script, stdin=""):
        return subprocess.run([str(script)], input=stdin, env=self.env, capture_output=True, text=True, timeout=60)

    def records(self, name):
        out = {}
        for argv in sorted(self.rec.glob(f"{name}.*.argv")):
            base = str(argv)[: -len(".argv")]          # "<dir>/<name>.<pid>"; Path.with_suffix would eat the pid

            def side(ext):
                p = Path(base + ext)
                return p.read_text() if p.exists() else ""

            out[Path(base).name] = {
                "argv": argv.read_text().splitlines(),
                "env": side(".env"),
                "stdin": side(".stdin"),
                "template": side(".template"),
                "template_mode": side(".template-mode").strip(),
            }
        return out

    def all_argv(self):
        return [(p.name, p.read_text()) for p in self.rec.glob("*.argv")]


class HeygenKeySetup(Harness):
    def test_script_exists_and_is_executable(self):
        self.assertTrue(HEYGEN.exists(), HEYGEN)
        self.assertTrue(HEYGEN.stat().st_mode & stat.S_IXUSR, "bin/heygen-key-setup must be executable")

    def test_key_reaches_no_child_argv(self):
        cp = self.run_script(HEYGEN, stdin="\n")
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn("Saved to 1Password", cp.stdout)
        leaks = [name for name, argv in self.all_argv() if FAKE_KEY in argv]
        self.assertEqual(leaks, [], f"the key was handed to these children on their command line: {leaks}")
        self.assertNotIn(FAKE_KEY, cp.stdout + cp.stderr, "the key must never be printed")

    def test_curl_got_the_key_through_stdin_config(self):
        """Positive control: curl still authenticates, by reading the header from a config on stdin."""
        self.run_script(HEYGEN, stdin="\n")
        curls = self.records("curl")
        self.assertEqual(len(curls), 1, curls.keys())
        (c,) = curls.values()
        self.assertIn("-K", c["argv"])
        self.assertIn(f"X-Api-Key: {FAKE_KEY}", c["stdin"])

    def test_op_got_the_key_through_a_private_template_that_is_removed_after(self):
        """Positive control: op receives the key in a 0600 template file, and the file is gone on exit."""
        self.run_script(HEYGEN, stdin="\n")
        ops = self.records("op")
        self.assertEqual(len(ops), 1, ops.keys())
        (o,) = ops.values()
        self.assertIn("--template", o["argv"])
        self.assertIn(FAKE_KEY, o["template"], "op must be given the key through the template")
        self.assertEqual(o["template_mode"], "600", "the template must be private to the user")
        leftovers = [p for p in self.tmp.glob("heygen-item.*")]
        self.assertEqual(leftovers, [], "the template must be removed when the script exits")

    def test_fallback_file_over_an_exposed_copy_ends_private_and_the_key_stays_off_argv(self):
        """Review finding on 92606e04: with op failing, `printf > ~/.config/heygen/phill.key` kept a
        pre-existing 0644 file at 0644 and still printed "saved privately". The fallback must end
        0600 in a 0700 folder whatever was there, with the key on no child's command line."""
        cfg = self.home / ".config" / "heygen"
        cfg.mkdir(parents=True, mode=0o755)
        target = cfg / "phill.key"
        target.write_text("OLD-EXPOSED-COPY")
        os.chmod(target, 0o644)
        self.env["FAKE_OP_FAIL"] = "1"
        cp = self.run_script(HEYGEN, stdin="\n")
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn("saved privately", cp.stdout)
        self.assertEqual(target.read_text(), FAKE_KEY)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600, oct(target.stat().st_mode))
        self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o700, oct(cfg.stat().st_mode))
        leaks = [name for name, argv in self.all_argv() if FAKE_KEY in argv]
        self.assertEqual(leaks, [], f"the key was handed to these children on their command line: {leaks}")
        self.assertNotIn(FAKE_KEY, cp.stdout + cp.stderr)

    def test_clipboard_is_cleared_on_the_rejected_key_path_too(self):
        self.env["FAKE_KEY"] = "short"
        cp = self.run_script(HEYGEN, stdin="\n")
        self.assertEqual(cp.returncode, 1)
        self.assertTrue(self.records("pbcopy"), "pbcopy must run (clipboard cleared) even when the key is rejected")

    def test_key_with_shell_characters_is_refused_before_any_network_call(self):
        self.env["FAKE_KEY"] = 'abc"def$(touch pwned)ghijklmnopqrstuvwxyz'
        cp = self.run_script(HEYGEN, stdin="\n")
        self.assertEqual(cp.returncode, 1, cp.stdout + cp.stderr)
        self.assertEqual(self.records("curl"), {}, "no network call with a key that could break the config or JSON")
        self.assertFalse((self.home / "pwned").exists())


class DoDbMigrationStatus(Harness):
    def test_script_exists_and_is_executable(self):
        self.assertTrue(DO_DB.exists(), DO_DB)
        self.assertTrue(DO_DB.stat().st_mode & stat.S_IXUSR, "bin/do-db-migration-status must be executable")

    def test_connection_string_reaches_no_child_argv(self):
        cp = self.run_script(DO_DB)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn("== cluster-a: 3 applied, latest 20261001_init", cp.stdout)
        self.assertIn("== cache-b: skipped (redis, not Postgres)", cp.stdout)
        leaks = [name for name, argv in self.all_argv() if FAKE_PW in argv or FAKE_URI in argv]
        self.assertEqual(leaks, [], f"the connection string was handed to these children on their command line: {leaks}")
        self.assertNotIn(FAKE_PW, cp.stdout + cp.stderr, "the password must never be printed")

    def test_psql_got_the_credentials_through_its_environment(self):
        """Positive control: psql still connects, through PG* variables set for the child only."""
        self.run_script(DO_DB)
        psqls = self.records("psql")
        self.assertEqual(len(psqls), 1, psqls.keys())
        (p,) = psqls.values()
        env = dict(line.split("=", 1) for line in p["env"].splitlines() if "=" in line)
        self.assertEqual(env.get("PGHOST"), "db.example.internal")
        self.assertEqual(env.get("PGPORT"), "25060")
        self.assertEqual(env.get("PGUSER"), "reader")
        self.assertEqual(env.get("PGPASSWORD"), FAKE_PW)
        self.assertEqual(env.get("PGDATABASE"), "defaultdb")
        self.assertEqual(env.get("PGSSLMODE"), "require")
        self.assertNotIn(FAKE_URI, p["argv"])

    def test_malformed_connection_string_is_reported_without_a_psql_call(self):
        self.env["FAKE_URI"] = "not-a-uri"
        cp = self.run_script(DO_DB)
        self.assertIn("== cluster-a: connection string not in the expected shape (not printed)", cp.stdout)
        self.assertEqual(self.records("psql"), {}, "psql must not run on a string that did not parse")


if __name__ == "__main__":
    unittest.main(verbosity=2)
