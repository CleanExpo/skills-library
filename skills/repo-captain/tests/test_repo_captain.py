"""Wiring check for the repo-captain skill and agent (UNI-3546).

The captain is only useful if the pieces it names are real: the agent must load a skill
that exists, every crew role file the skill dispatches must exist, and the stall ledger
the skill writes to must be the one the estate actually reads. A typo in any of these
fails silently at run time (the agent loads nothing, a worker type is unknown, stall rows
go to a file nobody reads), so this test fails the build instead.

The checker reads names out of the files themselves; it keeps no second copy of the crew
list or the skill name. The negative tests plant each defect in a COPY of the tree under
tmp_path and prove the checker reports it, so a checker that cannot fail cannot pass.

Paths are resolved against the repository root, not ~/.claude, because CI has no home
install.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]

# The one stall ledger the estate reads (ops/pr-throughput-design-20261124.md and the
# stall fix brief both name it). It lives on the Mac Mini's external volume, so on a CI
# runner only the string can be checked, not the file.
LEDGER = "/Volumes/Mini Mini 2T Storage/ops/pr-stall-ledger.tsv"

# The roles the founder ruling names for captain workers (24/11/2026).
REQUIRED_ROLES = ("builder", "reviewer", "verifier", "ci-recovery")

ROUTING_NOTE = "use repo-captain"


def frontmatter(text: str) -> dict[str, str]:
    """Flat key: value frontmatter. Enough for name, tools and skills lines."""
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 4)
    if end < 0:
        return {}
    out: dict[str, str] = {}
    for line in text[4:end].splitlines():
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def split_list(value: str) -> list[str]:
    return [p.strip() for p in value.strip("[]").split(",") if p.strip()]


def skill_texts(root: Path) -> str:
    skill_dir = root / "skills" / "repo-captain"
    parts = [skill_dir / "SKILL.md", *sorted((skill_dir / "references").glob("*.md"))]
    return "\n".join(p.read_text(encoding="utf-8") for p in parts if p.is_file())


def check_wiring(root: Path) -> list[str]:
    problems: list[str] = []

    agent = root / "agents" / "repo-captain.md"
    if not agent.is_file():
        return [f"missing agent file {agent.relative_to(root)}"]
    fm = frontmatter(agent.read_text(encoding="utf-8"))
    if fm.get("name") != "repo-captain":
        problems.append(f"agent name is {fm.get('name')!r}, expected 'repo-captain'")
    skills = split_list(fm.get("skills", ""))
    if "repo-captain" not in skills:
        problems.append(f"agent skills {skills} do not load repo-captain")
    for name in skills:
        sk = root / "skills" / name / "SKILL.md"
        if not sk.is_file():
            problems.append(f"agent names skill {name!r} but {sk.relative_to(root)} does not exist")
            continue
        declared = frontmatter(sk.read_text(encoding="utf-8")).get("name")
        if declared != name:
            problems.append(f"skills/{name}/SKILL.md declares name {declared!r}")
    tools = split_list(fm.get("tools", ""))
    if "Agent" not in tools:
        problems.append("agent tools do not include Agent, so the captain cannot dispatch workers")
    if "REPO:" not in agent.read_text(encoding="utf-8"):
        problems.append("agent does not declare its REPO: argument")

    text = skill_texts(root)
    if not text:
        return problems + ["missing skills/repo-captain/SKILL.md"]

    roles = sorted(set(re.findall(r"agents/crew/([a-z][a-z-]*)\.md", text)))
    for role in REQUIRED_ROLES:
        if role not in roles:
            problems.append(f"skill does not dispatch crew role {role!r} by its file")
    for role in roles:
        f = root / "agents" / "crew" / f"{role}.md"
        if not f.is_file():
            problems.append(f"skill names {f.relative_to(root)} but it does not exist")
            continue
        declared = frontmatter(f.read_text(encoding="utf-8")).get("name")
        if declared != f"crew-{role}":
            problems.append(f"agents/crew/{role}.md declares name {declared!r}, not crew-{role}")
        if f"crew-{role}" not in text:
            problems.append(f"skill names the file for {role!r} but not its agent type crew-{role}")

    # The path contains spaces, so read it from backtick spans, and require that every
    # mention of the ledger file is the full real path (no bare or relative variant).
    ledgers = sorted(set(re.findall(r"`([^`\n]*pr-stall-ledger[^`\n]*)`", text)))
    mentions, full = text.count("pr-stall-ledger"), text.count(LEDGER)
    if ledgers != [LEDGER] or mentions != full:
        problems.append(
            f"skill names ledger path(s) {ledgers} ({mentions} mentions, {full} of the real path), "
            f"expected only {LEDGER!r}"
        )

    for rel in ("skills/tao/SKILL.md", "skills/gatehouse/SKILL.md", "agents/orchestra.json"):
        p = root / rel
        if not p.is_file() or ROUTING_NOTE not in p.read_text(encoding="utf-8-sig"):
            problems.append(f"{rel} lacks the routing note {ROUTING_NOTE!r}")
    index = root / "skills" / "index.md"
    if not index.is_file() or not re.search(r"^\|.*`repo-captain`.*\|$", index.read_text(encoding="utf-8"), re.M):
        problems.append("skills/index.md has no row routing to `repo-captain`")
    return problems


def ledger_columns_in_skill(root: Path) -> list[str] | None:
    for line in skill_texts(root).splitlines():
        cols = [c.strip() for c in line.strip().strip("`").split("\t")]
        if cols and cols[0] == "when_utc" and len(cols) > 3:
            return cols
    return None


# ---- the real tree -------------------------------------------------------------------


def test_real_tree_is_wired():
    assert check_wiring(ROOT) == []


def test_skill_states_ledger_columns():
    assert ledger_columns_in_skill(ROOT), "skill must show the ledger header as one tab-separated line"


def test_ledger_columns_match_real_ledger():
    ledger = Path(LEDGER)
    if not ledger.is_file():
        pytest.skip(f"UNPROVEN here: {LEDGER} is not mounted on this machine (expected on CI)")
    header = ledger.read_text(encoding="utf-8").splitlines()[0].split("\t")
    assert ledger_columns_in_skill(ROOT) == header


# ---- planted defects in a copy (the checker must be able to fail) ----------------------


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    dst = tmp_path / "repo"
    shutil.copytree(ROOT / "agents", dst / "agents")
    names = {"repo-captain", "tao", "gatehouse"}
    names.update(split_list(frontmatter((ROOT / "agents/repo-captain.md").read_text(encoding="utf-8")).get("skills", "")))
    for name in names:
        shutil.copy2(ROOT / "skills" / name / "SKILL.md", _mk(dst / "skills" / name / "SKILL.md"))
    refs = ROOT / "skills/repo-captain/references"
    if refs.is_dir():
        shutil.copytree(refs, dst / "skills/repo-captain/references")
    shutil.copy2(ROOT / "skills/index.md", dst / "skills/index.md")
    assert check_wiring(dst) == [], "the copy must start clean or the planted cases prove nothing"
    return dst


def _mk(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _sub(p: Path, old: str, new: str, count: int = 1) -> None:
    text = p.read_text(encoding="utf-8")
    assert old in text, f"planting failed: {old!r} not in {p}"
    p.write_text(text.replace(old, new, count), encoding="utf-8")


def test_catches_misspelt_skill_in_agent(tree: Path):
    _sub(tree / "agents/repo-captain.md", "skills: repo-captain", "skills: repo-captian")
    assert any("repo-captian" in p for p in check_wiring(tree))


def test_catches_missing_crew_file(tree: Path):
    (tree / "agents/crew/verifier.md").unlink()
    assert any("agents/crew/verifier.md" in p for p in check_wiring(tree))


def test_catches_dropped_required_role(tree: Path):
    sk = tree / "skills/repo-captain/SKILL.md"
    sk.write_text(sk.read_text(encoding="utf-8").replace("agents/crew/ci-recovery.md", "agents/crew/ci_recovery"), encoding="utf-8")
    assert any("'ci-recovery'" in p for p in check_wiring(tree))


def test_catches_wrong_ledger_path(tree: Path):
    sk = tree / "skills/repo-captain/SKILL.md"
    _sub(sk, LEDGER, "/Volumes/Mini Mini 2T Storage/ops/pr-stall-ledger-old.tsv", count=-1)
    assert any("ledger" in p for p in check_wiring(tree))


def test_catches_agent_without_dispatch_tool(tree: Path):
    _sub(tree / "agents/repo-captain.md", ", Agent", "")
    assert any("Agent" in p for p in check_wiring(tree))


def test_catches_missing_routing_note(tree: Path):
    sk = tree / "skills/tao/SKILL.md"
    sk.write_text(sk.read_text(encoding="utf-8").replace(ROUTING_NOTE, "use something else"), encoding="utf-8")
    assert any("skills/tao/SKILL.md" in p for p in check_wiring(tree))


# ---- the board holds a captain must record (UNI-3748) -----------------------------------

GATE_SCRIPTS = "skills/pr-release-gate/scripts"
HOLD_COMMANDS = ("hold", "clear-hold", "step", "clear-step")


def check_holds(root: Path) -> list[str]:
    """The commands the skill tells a captain to run are the ones the board script accepts, and
    the test-request file it names is the one the watcher looks for. Both are read from the
    scripts: the command's own --help, and the watcher's constant."""
    skill = (root / "skills/repo-captain/SKILL.md").read_text(encoding="utf-8")
    problems: list[str] = []
    for command in HOLD_COMMANDS:
        written = re.findall(rf"^python3 board_outbox\.py {command} (.*)$", skill, re.M)
        if len(written) != 1:
            problems.append(f"skill shows `board_outbox.py {command}` {len(written)} times, wanted 1")
            continue
        plain = {k: v for k, v in os.environ.items() if k != "FORCE_COLOR"}
        r = subprocess.run([sys.executable, "-B", str(root / GATE_SCRIPTS / "board_outbox.py"), command, "--help"],
                           capture_output=True, text=True, timeout=60,
                           env=dict(plain, NO_COLOR="1", PYTHON_COLORS="0"))  # colour codes carry "["
        usage = r.stdout.split("\n\n")[0]
        real = set(re.findall(r"--[a-z][a-z-]*", usage)) - {"--help"}
        required = set(re.findall(r"--[a-z][a-z-]*", re.sub(r"\[[^\]]*\]", "", usage)))
        shown = set(re.findall(r"--[a-z][a-z-]*", written[0]))
        if r.returncode or not real:
            problems.append(f"board_outbox.py has no command {command}")
        elif shown - real or required - shown:
            problems.append(f"skill's {command} line has unknown flags {sorted(shown - real)} "
                            f"or misses {sorted(required - shown)}")
    watcher = (root / GATE_SCRIPTS / "shepherd_watch.py").read_text(encoding="utf-8")
    name = re.search(r'^TEST_REQUEST = "([^"]+)"', watcher, re.M)
    if not name or f"`{name.group(1)}`" not in skill:
        problems.append("skill does not name the watcher's test-request file")
    return problems


@pytest.fixture
def holds_tree(tmp_path: Path) -> Path:
    dst = tmp_path / "repo"
    shutil.copytree(ROOT / GATE_SCRIPTS, dst / GATE_SCRIPTS, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(ROOT / "skills/repo-captain/SKILL.md", _mk(dst / "skills/repo-captain/SKILL.md"))
    assert check_holds(dst) == [], "the copy must start clean or the planted cases prove nothing"
    return dst


def test_skill_hold_commands_are_real():
    assert check_holds(ROOT) == []


@pytest.mark.parametrize("old, new, said", [
    ("python3 board_outbox.py clear-step", "python3 board_outbox.py clearstep", "clear-step` 0 times"),
    ("--passed-head <head>", "--head <head>", "misses ['--passed-head']"),
    ("--by <who> [--report <file>]", "--who <who> [--report <file>]", "unknown flags ['--who']"),
    ("`send-test-once`", "`send-test`", "test-request file"),
])
def test_catches_a_wrong_hold_instruction(holds_tree: Path, old: str, new: str, said: str):
    _sub(holds_tree / "skills/repo-captain/SKILL.md", old, new)
    assert any(said in p for p in check_holds(holds_tree))


# ---- run as a script (UNI-3748) ---------------------------------------------------------
# The estate runner starts every suite as `python <file>`. Without this block the file only
# defined its tests, so CI ran none of them and read exit 0 as a pass. The proof that this
# main can fail lives outside it, in skills/pr-release-gate/tests/test_strict_main.py.

# The one skip a run may keep: the live ledger is a file on the Mac Mini that a runner may
# be unable to read. It is printed as UNPROVEN. Every other outcome that is not an outright
# pass fails the run.
MAY_SKIP = "::test_ledger_columns_match_real_ledger"


class Tally:
    """Counts what passed outright, so an outcome nobody listed cannot count as a pass."""

    def __init__(self) -> None:
        self.seen: set[str] = set()
        self.passed: set[str] = set()
        self.skipped: set[str] = set()
        self.allowed: set[str] = set()

    def pytest_runtest_logreport(self, report) -> None:
        self.seen.add(report.nodeid)
        marked = hasattr(report, "wasxfail")  # expected failure or unexpected pass
        if report.skipped:
            self.skipped.add(report.nodeid)
            if not marked and report.nodeid.endswith(MAY_SKIP):
                self.allowed.add(report.nodeid)
        elif report.when == "call" and report.passed and not marked:
            self.passed.add(report.nodeid)

    def pytest_collectreport(self, report) -> None:
        if report.skipped:
            self.seen.add(report.nodeid)
            self.skipped.add(report.nodeid)


def strict_main(argv: list[str]) -> int:
    tally = Tally()
    # its own temp root: the shared pytest-of-<user> folder holds other runs' leftovers
    with tempfile.TemporaryDirectory(prefix="repo-captain-") as base:
        rc = int(pytest.main([__file__, "-q", "-p", "no:cacheprovider", "--basetemp", base, *argv],
                             plugins=[tally]))
    for name in sorted(tally.skipped):
        print(f"UNPROVEN, not run: {name}")
    short = sorted((tally.skipped | (tally.seen - tally.passed)) - tally.allowed)
    if not tally.passed:
        print("STRICT MAIN: FAIL: no test passed", file=sys.stderr)
        return rc or 1
    if short:
        print(f"STRICT MAIN: FAIL: did not pass outright: {short}", file=sys.stderr)
        return rc or 1
    return rc


if __name__ == "__main__":
    sys.exit(strict_main(sys.argv[1:]))
