"""Retired skills stay retired (founder-approved skills clean-out, 14/12/2026).

A retired skill moves from skills/<name>/ to archive/skills/<name>/ as a pure rename, so its
history stays. Nothing loads it from there: Claude Code reads ~/.claude/skills/, and the skill
shelf (skills/skill-selector/scripts/skill_shelf.mjs) reads ~/.claude/skills/ and
~/.claude/skill-vault/ only. estate-sync's pull carries the move to every machine that clones
this repo as ~/.claude.

WHY THIS TEST. A retirement can quietly undo itself in three ways. Each was one step away when
the first nine skills retired:
  1. A twin comes back. The PC's ~/.claude held the nine as uncommitted deletions, which one
     checkout or stash would have restored as skills/<name>/.
  2. Something still names it. skills/HOMES.json, the skills/README.md catalogue, the
     skills/index.md router, a scripts/ manifest or another skill sends a reader to a skill
     that is gone.
  3. The archive exists on one machine only. The deny-all `*` in .gitignore swallows any new
     top-level folder, the bug that file's own comments record eleven times.

The archived set is read from archive/skills/, so a later retirement is covered without editing
this file. FLOOR keeps the first nine names and the six batch-one retirements, so an emptied
or moved archive fails here. Every check also runs once against a planted defect in a
temporary tree (the test_*_fires cases), so none of them can be green because it is blind.
"""
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# One string, not a tuple of quoted names: this file is in the scan below, and a quoted name is
# one of the forms it reports.
FLOOR = tuple("curator-deployment-unknown decision-room-production linear-computer-use "
              "nextjs-image-seo notebooklm-overlay restoreassist-chrome-youtube "
              "restoreassist-scheduled-tasks seo-compare seo-content-gap "
              "firecrawl-browser seo-page seo-report-pdf plaud-browse design-audit".split())
TEXT = re.compile(r"\.(md|py|mjs|js|ts|json|jsonl|ya?ml|toml|sh|ps1|txt)$|(^|/)[^./]+$")


def archived(root):
    """Folder names under archive/skills/ that hold a SKILL.md at any depth."""
    base = root / "archive" / "skills"
    if not base.is_dir():
        return set()
    return {d.name for d in base.iterdir() if d.is_dir() and any(p.is_file() for p in d.rglob("SKILL.md"))}


def floor_findings(root, floor=FLOOR):
    have = archived(root)
    return [f"{n}: not in archive/skills/ (no SKILL.md under it)" for n in floor if n not in have]


def twin_findings(root, names):
    return [f"{n}: skills/{n} exists again; a retired skill must not come back"
            for n in sorted(names) if os.path.lexists(root / "skills" / n)]


def tracked(root):
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True)
    return [p for p in out.stdout.decode("utf-8", "replace").split("\0") if p]


def mention_findings(root, names):
    """(findings, files read). A tracked, non-historical text file that still names a retired
    skill: as a path (skills/<n>, ~/.claude/skills/<n>), as a quoted or backticked name, or,
    in skills/README.md, as the catalogue link (<n>/SKILL.md)."""
    if not names:
        return [], 0
    alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    path = re.compile(rf"(?<!archive/)(?<![\w.-])skills/({alt})(?![\w-])")
    quoted = re.compile(rf"(?<![\w/-])[\"'`]({alt})[\"'`]")
    link = re.compile(rf"\]\((?:\./)?({alt})/")
    findings, read = [], 0
    for rel in tracked(root):
        if rel.startswith(("archive/", "docs/session-handoffs/")) or not TEXT.search(rel):
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        read += 1
        forms = [path, quoted] + ([link] if rel == "skills/README.md" else [])
        # Two pinned PDO skills warn against fallback, one across a line break.
        # Mask only the quoted name in that warning. Keep line numbers and other calls.
        if rel in {"skills-shelf/design-system/SKILL.md", "skills-shelf/ui-ux-pro-max/SKILL.md"}:
            text = re.sub(r"(do not fall back to\s+the deprecated )`(design-audit)`\.", r"\1\2.", text)
        for no, line in enumerate(text.splitlines(), 1):
            for rx in forms:
                for m in rx.finditer(line):
                    findings.append(f"{m.group(1)}: {rel}:{no} still names it")
    return findings, read


def ignored(root, paths):
    """(ignored paths, error). NUL-framed both ways: a newline-framed --stdin on Windows sends
    `path\\r`, which misses any rule written for that exact file (review finding, 14/12/2026)."""
    out = subprocess.run(["git", "-C", str(root), "check-ignore", "--no-index", "-z", "--stdin"],
                         input="".join(p + "\0" for p in paths).encode("utf-8"), capture_output=True)
    if out.returncode not in (0, 1):
        return set(), out.stderr.decode("utf-8", "replace").strip()
    return {p for p in out.stdout.decode("utf-8", "replace").split("\0") if p}, None


def ignore_findings(root):
    """(findings, files checked). Every file under archive/skills/ must be one git keeps."""
    base = root / "archive" / "skills"
    files = [p.relative_to(root).as_posix() for p in base.rglob("*") if p.is_file()
             and "__pycache__" not in p.parts] if base.is_dir() else []
    if not files:
        return [], 0
    hit, err = ignored(root, files)
    if err:
        return [f"git check-ignore failed: {err}"], len(files)
    return [f"{p}: ignored by .gitignore, so it would exist on one machine only"
            for p in sorted(hit)], len(files)


# Machine-local files a skill folder can hold. .gitignore keeps them out of skills/**
# (RA-6870); a retired folder must keep them out too, or the git mv that retires a skill is
# the step that commits its .env (review P1, 14/12/2026). One list, checked under both roots.
LOCAL_ONLY = (".env", ".venv/x", "output/x", "__pycache__/x.pyc", "x.pyc")


def local_findings(root):
    paths = [f"{top}/zz-probe/{rel}" for top in ("skills", "archive/skills") for rel in LOCAL_ONLY]
    hit, err = ignored(root, paths)
    if err:
        return [f"git check-ignore failed: {err}"]
    return [f"{p}: not ignored, so a machine-local file here would be committed"
            for p in paths if p not in hit]


class RealTree(unittest.TestCase):
    def assertNone(self, findings):
        # Every finding, one per line. assertEqual(findings, []) shows only the first element
        # of a long list, and a guard that hides eight of nine findings sends the reader to
        # fix one and rerun eight times.
        if findings:
            self.fail(f"{len(findings)} finding(s):\n" + "\n".join(findings))

    def test_floor_is_archived(self):
        self.assertNone(floor_findings(ROOT))

    def test_no_retired_skill_is_back(self):
        names = archived(ROOT) | set(FLOOR)
        self.assertNone(twin_findings(ROOT, names))

    def test_nothing_names_a_retired_skill(self):
        findings, read = mention_findings(ROOT, archived(ROOT) | set(FLOOR))
        self.assertGreater(read, 1000, "the scan read too few files to mean anything")
        self.assertNone(findings)

    def test_archive_is_not_ignored(self):
        findings, checked = ignore_findings(ROOT)
        self.assertGreaterEqual(checked, len(FLOOR), "too few archived files were checked")
        self.assertNone(findings)

    def test_skill_local_files_stay_ignored(self):
        self.assertNone(local_findings(ROOT))


def plant(root, files):
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-f", "--", *files], check=True)


def _writable_retry(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)  # git marks its object files read-only on Windows
    func(path)


class PlantedDefects(unittest.TestCase):
    # mkdtemp + rmtree, not TemporaryDirectory(ignore_cleanup_errors=...): that argument is
    # Python 3.10+, and the release gate runs this suite under the MacBook's 3.9.
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="archived-skills-"))

    def tearDown(self):
        shutil.rmtree(self.root, onerror=_writable_retry)

    def test_floor_check_fires(self):
        plant(self.root, {"archive/skills/a/SKILL.md": "x\n"})
        self.assertEqual(floor_findings(self.root, ("a", "b")),
                         ["b: not in archive/skills/ (no SKILL.md under it)"])

    def test_twin_check_fires(self):
        plant(self.root, {"archive/skills/old/SKILL.md": "x\n", "skills/old/SKILL.md": "x\n"})
        self.assertEqual([f.split(":")[0] for f in twin_findings(self.root, {"old"})], ["old"])

    def test_mention_check_fires_and_spares_near_misses(self):
        plant(self.root, {
            "archive/skills/old/SKILL.md": "skills/old is me\n",
            "docs/session-handoffs/history.md": "skills/old/SKILL.md was moved",
            "skills/HOMES.json": '{"homes": {"old": "library"}}\n',
            "skills/README.md": "- [old](old/SKILL.md) - gone\n",
            "skills/index.md": "| retired thing | `old` |\n",
            "scripts/test-manifest.txt": "run  skills/old/test_x.py\n",
            "skills/caller/SKILL.md": "Read ~/.claude/skills/old/SKILL.md first.\n",
            "skills/near/SKILL.md": "archive/skills/old, skills/older, `older`, oldish\n",
        })
        findings, read = mention_findings(self.root, {"old"})
        self.assertEqual(read, 6)
        where = sorted({f.split(": ")[1].split(":")[0] for f in findings})
        self.assertEqual(where, ["scripts/test-manifest.txt", "skills/HOMES.json",
                                 "skills/README.md", "skills/caller/SKILL.md", "skills/index.md"])

    def test_pinned_warning_does_not_hide_a_real_referral(self):
        name = "design-" + "audit"
        inline = "skills-shelf/design-system/SKILL.md"
        wrapped = "skills-shelf/ui-ux-pro-max/SKILL.md"
        warning = f"do not fall back to the deprecated `{name}`."
        plant(self.root, {
            inline: f"{warning} Run `{name}` now.",
            wrapped: warning.replace("to the", "to\nthe") + f"\nUse `{name}`.",
        })
        findings, _ = mention_findings(self.root, {name})
        self.assertEqual(sorted(findings), [f"{name}: {inline}:1 still names it",
                                            f"{name}: {wrapped}:3 still names it"])

    def test_ignore_check_fires(self):
        plant(self.root, {".gitignore": "*\n", "archive/skills/old/SKILL.md": "x\n"})
        findings, checked = ignore_findings(self.root)
        self.assertEqual((checked, len(findings)), (1, 1))
        (self.root / ".gitignore").write_text(
            "*\n!.gitignore\n!archive/\n!archive/skills/\n!archive/skills/**\n", encoding="utf-8")
        self.assertEqual(ignore_findings(self.root), ([], 1))


if __name__ == "__main__":
    unittest.main()
