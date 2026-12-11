"""The fleet probes ask a node's own git or shell; an unreachable node is asked once, then skipped.

fleet_sha_resolves / fleet_rel_path_exists / remote_path_exists (24/10/2026) ssh to every
alias in FLEET_NODES. Two faults this file guards, both measured 28/11/2026 with the Mini
offline: a claim with one unresolved commit stalled the Stop hook on connect timeouts for
every alias of the same dead host, on every probe, and the 15/10 draft of this file could
not fail (it never set an exit code) and needed a live Mini. Hermetic, like its siblings:
subprocess.run is replaced, nothing leaves this machine.
Run: python3 hooks/Stop/test_05_remote_resolution.py
"""
import importlib.util
import pathlib
import subprocess
import sys

spec = importlib.util.spec_from_file_location(
    "cv", pathlib.Path(__file__).resolve().parent / "05_claim_verifier.py")
cv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cv)

SHA = "35b84e52faa8d5b31f8bfaf45987b140fadbd123"
calls = []
alive = {}          # node -> True (answers), False (ssh exit 255), "hang" (timeout)
found_sha = set()   # nodes whose git holds SHA
found_rel = set()   # nodes holding the relative path
found_abs = set()   # nodes whose `test -e` exits 0


def fake_run(argv, **kw):
    calls.append(argv)
    assert argv[0] == "ssh", f"only ssh may leave the hook here, got {argv[0]}"
    assert "BatchMode=yes" in argv, "every probe must be non-interactive"
    node = argv[argv.index("ConnectTimeout=5") + 1]
    state = alive.get(node, False)
    if state == "hang":
        raise subprocess.TimeoutExpired(argv, kw.get("timeout", 0))
    if state is False:
        return subprocess.CompletedProcess(argv, 255, "" if kw.get("text") else b"",
                                           "ssh: connect to host: timed out")
    # Probes travel as UTF-8 bytes and come back as bytes (UNI-3824): text mode on Windows
    # turned "\n" into "\r\n" on the way to the node.
    if "zsh" in argv and kw.get("input") == cv.FLEET_SHA_PROBE.encode():
        hit = node in found_sha and argv[-1] == SHA
        return subprocess.CompletedProcess(argv, 0 if hit else 1, b"FOUND /x/repo\n" if hit else b"", b"")
    if "zsh" in argv and kw.get("input") == cv.FLEET_REL_PROBE.encode():
        hit = node in found_rel
        return subprocess.CompletedProcess(argv, 0 if hit else 1, b"FOUND /x/rel\n" if hit else b"", b"")
    if argv[-1].startswith("test -e"):
        return subprocess.CompletedProcess(argv, 0 if node in found_abs else 1, b"", b"")
    raise AssertionError(f"unexpected ssh command {argv}")


cv.subprocess.run = fake_run
failures = []


def check(ok, label):
    print(f"{'PASS' if ok else 'FAIL'} | {label}")
    if not ok:
        failures.append(label)


def reset(**nodes):
    calls.clear()
    alive.clear()
    alive.update(nodes)
    found_sha.clear()
    found_rel.clear()
    found_abs.clear()
    cv.reset_fleet_reachability()


def nodes_asked():
    return [a[a.index("ConnectTimeout=5") + 1] for a in calls]


first = cv.FLEET_NODES[0]

# --- fleet_sha_resolves -------------------------------------------------------------
reset(**{first: True})
found_sha.add(first)
check(cv.fleet_sha_resolves(SHA), "[positive control] a node whose git holds the commit resolves it")
reset(**{first: True})
check(not cv.fleet_sha_resolves(SHA), "a node whose git lacks the commit does not resolve it")
check(not cv.fleet_sha_resolves("not-a-sha"), "a non-hex token is never sent to the fleet")
reset(**{first: True})
found_sha.add(first)
check(not cv.fleet_sha_resolves("deadbeef12"), "a different hash does not resolve")
check(all(a[-1] == "deadbeef12" for a in calls), "the hash asked for is the hash claimed, never echoed text")

# --- remote_path_exists / fleet_rel_path_exists ----------------------------------------
reset(**{first: True})
found_abs.add(first)
check(cv.remote_path_exists("~/ssd2t/shared/x/DECISIONS.md"), "[positive control] a ~/ path a node's test -e confirms exists")
check(cv.remote_path_exists("/Volumes/Mini Mini 2T Storage/x.md"), "[positive control] a /Volumes path too")
reset(**{first: True})
check(not cv.remote_path_exists("~/ssd2t/shared/no-such/NOPE.md"), "a ~/ path no node confirms is missing")
check(not cv.remote_path_exists("C:/Users/x/y.md"), "a Windows path is never sent to a POSIX node")
check(not cv.remote_path_exists("~/it's.md"), "a path with a quote is refused, not shell-interpolated")
reset(**{first: True})
found_rel.add(first)
check(cv.fleet_rel_path_exists("docs/plan.md"), "[positive control] a relative path a node finds under a standing root exists")
reset(**{first: True})
check(not cv.fleet_rel_path_exists("docs/plan.md"), "a relative path no node finds is missing")
check(not cv.fleet_rel_path_exists("../etc/passwd"), "a parent-escaping relative path is refused")
check(not cv.fleet_rel_path_exists("/abs/path"), "an absolute path is not a relative probe")

# --- unreachable nodes fail closed and are asked ONCE per process -----------------------
reset()  # every node dead (ssh exit 255)
check(not cv.fleet_sha_resolves(SHA), "all nodes unreachable: the commit does not resolve (fails closed)")
check(not cv.remote_path_exists("~/x/y.md"), "all nodes unreachable: the path is missing (fails closed)")
check(not cv.fleet_rel_path_exists("x/y.md"), "all nodes unreachable: the relative path is missing (fails closed)")
asked = nodes_asked()
check(len(asked) == len(set(cv.FLEET_NODES)),
      f"a dead node is asked once per process, not once per probe (asked {len(asked)} times for {len(set(cv.FLEET_NODES))} nodes)")

reset(**{n: "hang" for n in cv.FLEET_NODES})  # every node times out instead of refusing
check(not cv.fleet_sha_resolves(SHA), "all nodes timing out: fails closed")
cv.fleet_sha_resolves(SHA)
cv.remote_path_exists("~/x/y.md")
check(len(nodes_asked()) == len(set(cv.FLEET_NODES)),
      "a node that timed out is not re-asked on later probes in the same process")

reset(**{first: True, **{n: False for n in cv.FLEET_NODES[1:]}})
found_sha.add(first)
cv.fleet_sha_resolves("1" * 40)                 # misses on the live node, kills the dead ones
check(cv.fleet_sha_resolves(SHA), "a live node still answers after the dead ones are skipped")
check(nodes_asked().count(first) == 2 and all(nodes_asked().count(n) == 1 for n in cv.FLEET_NODES[1:]),
      "only the live node is asked again")

print(f"{'PASS' if not failures else 'FAIL'}: fleet probes ({len(failures)} failing)")
sys.exit(1 if failures else 0)
