#!/usr/bin/env python3
"""members_index.py: the roster comes from bench.md, the disk must agree, and nothing but members.json is written."""
import json, os, shutil, subprocess, sys, tempfile, traceback
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "members_index.py")
BENCH_MD = """# bench
| Seat | Owns | Lens |
|---|---|---|
| `boris` | chair; every category no specialist claims | x |
| `eng-failure` | `failure_modes` | y |

| Seat | Owns | Seated when |
|---|---|---|
| `eng-data` | `data_model`, `migration` | z |

| Category | Owner | Fallback |
|---|---|---|
| `data_model` | `eng-data` | `boris` |
| `failure_modes` | `eng-failure` | — always seated |
"""


def fixture(tmp):
    root = os.path.join(tmp, "repo")
    os.makedirs(os.path.join(root, "skills/engineering-requirements/references"))
    os.makedirs(os.path.join(root, "agents/bench"))
    open(os.path.join(root, "skills/engineering-requirements/references/bench.md"), "w").write(BENCH_MD)
    for rel, name in (("agents/boris.md", "boris"), ("agents/bench/eng-failure.md", "eng-failure"), ("agents/bench/eng-data.md", "eng-data")):
        open(os.path.join(root, rel), "w").write("---\nname: %s\nmodel: opus\n---\n# %s\n" % (name, name))
    open(os.path.join(root, "agents/bench/CONTRACT.md"), "w").write("# not a member\n")
    return root


def run(root, out):
    return subprocess.run([sys.executable, SCRIPT, "--root", root, "--out", out], capture_output=True, text=True, timeout=30)


def snapshot(root):
    return sorted(os.path.relpath(os.path.join(d, f), root) for d, _, fs in os.walk(root) for f in fs)


def test_lists_the_roster_with_prompt_shas(tmp):
    root = fixture(tmp); out = os.path.join(tmp, "members.json")
    before = snapshot(root)
    r = run(root, out)
    assert r.returncode == 0, r.stderr
    ms = json.load(open(out))["members"]
    assert [m["member_id"] for m in ms] == ["boris", "eng-failure", "eng-data"], ms   # categories table ignored
    assert all(len(m["prompt_sha"]) == 64 and m["model"] == "opus" for m in ms), ms
    assert ms[2]["domain"] == "data_model, migration" and ms[0]["path"] == "agents/boris.md", ms
    assert snapshot(root) == before, "members_index wrote inside the repo"


def test_a_seat_missing_from_disk_fails(tmp):
    root = fixture(tmp); os.remove(os.path.join(root, "agents/bench/eng-data.md"))
    r = run(root, os.path.join(tmp, "m.json"))
    assert r.returncode == 1 and "eng-data" in r.stderr and not os.path.exists(os.path.join(tmp, "m.json")), r.stderr


def test_a_seat_on_disk_but_not_in_the_roster_fails(tmp):
    root = fixture(tmp)
    open(os.path.join(root, "agents/bench/eng-extra.md"), "w").write("---\nname: eng-extra\n---\n")
    r = run(root, os.path.join(tmp, "m.json"))
    assert r.returncode == 1 and "eng-extra" in r.stderr, r.stderr


def test_a_duplicate_member_id_fails(tmp):
    root = fixture(tmp)
    open(os.path.join(root, "agents/bench/eng-data.md"), "w").write("---\nname: eng-failure\n---\n")
    r = run(root, os.path.join(tmp, "m.json"))
    assert r.returncode == 1 and "twice" in r.stderr, r.stderr


def test_the_real_bench_lists_17_members(tmp):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = os.path.join(tmp, "m.json")
    r = run(root, out)
    assert r.returncode == 0, r.stderr
    ids = [m["member_id"] for m in json.load(open(out))["members"]]
    assert len(ids) == 17 and ids[0] == "boris" and "eng-concurrency" in ids, ids


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main():
    passed = 0
    for t in TESTS:
        tmp = tempfile.mkdtemp(prefix="members-test-")
        try:
            t(tmp); passed += 1; print("PASS", t.__name__)
        except Exception:
            print("FAIL", t.__name__); traceback.print_exc()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    print("%d/%d passed" % (passed, len(TESTS)))
    return 0 if passed == len(TESTS) else 1


if __name__ == "__main__":
    sys.exit(main())
