#!/usr/bin/env python3
"""Portable, read-only baseline for the Senior Harness skill.

The scanner deliberately distinguishes a failed control from evidence that is
unavailable in the current runtime. It never reads environment variable values.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import hashlib
import hmac
import json
import os
import pathlib
import re
import shutil
import stat as stat_module
import subprocess
import sys
import platform
import tempfile
from collections import Counter, defaultdict
from typing import Any, Iterable, Optional


STATES = ("PROVEN", "FAILED", "UNPROVEN", "NOT_APPLICABLE")
PLANES = (
    "repository",
    "architecture",
    "code_legacy",
    "test_integrity",
    "database_data",
    "security_supply_chain",
    "delivery_approvals",
    "runtime_fleet",
    "agents_models",
    "memory_knowledge",
    "integrations_tenancy",
    "performance_cost",
    "business_outcome",
)
SOURCE_SUFFIXES = {
    ".c", ".cc", ".cpp", ".cs", ".go", ".java", ".js", ".jsx", ".kt",
    ".mjs", ".php", ".py", ".rb", ".rs", ".swift", ".ts", ".tsx",
}
TEXT_SUFFIXES = SOURCE_SUFFIXES | {
    ".json", ".md", ".sql", ".toml", ".yaml", ".yml", ".sh", ".ps1",
}
SECRET_NAME = re.compile(
    r"(?:^|_)(?:API|AUTH|ACCESS|PRIVATE|SECRET|TOKEN|PASSWORD|PASSWD|"
    r"CREDENTIAL|COOKIE|SESSION|KEY|DATABASE|DB|DSN|SERVICE_ROLE)(?:_|$)",
    re.IGNORECASE,
)
ENV_NAME = re.compile(r"(?:process\.env\.|os\.environ\[['\"]|getenv\(['\"])([A-Z][A-Z0-9_]{2,})")
FULL_SHA = re.compile(r"^[0-9a-fA-F]{40}$")
FULL_DIGEST = re.compile(r"^[0-9a-fA-F]{64}$")
TODO = re.compile(r"\b(?:TODO|FIXME|HACK)\b")
SOURCE_GUARD = re.compile(r"(?:readFileSync|read_text\(|toContain\(|includes\()")
RLS = re.compile(r"(?:enable\s+row\s+level\s+security|create\s+policy)", re.IGNORECASE)
URL_USERINFO = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)[^/@\s]+@", re.IGNORECASE)
SECRET_KEY_PATTERN = (
    r"(?:api[_-]?key|token|access[_-]?token|refresh[_-]?token|security[_-]?token|"
    r"password|passwd|secret|private[_-]?key|cookie|session|credential|"
    r"authorization|signature|sig|x-amz-(?:signature|credential|security-token)|"
    r"x-goog-(?:signature|credential))"
)
SECRET_ASSIGNMENT = re.compile(
    rf"(?i)(?P<key>\b{SECRET_KEY_PATTERN})=(?P<value>[^\s&#]+)"
)
URL_PATH_SECRET = re.compile(
    rf"(?i)(?P<prefix>/{SECRET_KEY_PATTERN}/)(?P<value>[^/?#\s]+)"
)
BEARER = re.compile(r"(?i)\b(bearer)\s+[a-z0-9._~+/-]+=*")
SAFE_ENV_NAMES = {
    "COMSPEC", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "PATH", "PATHEXT",
    "SYSTEMROOT", "TEMP", "TERM", "TMP", "TMPDIR", "USERPROFILE", "WINDIR",
}
COMMAND_TIMEOUT_SECONDS = 30
REDACTION_KEY = os.urandom(32)


def redact_text(value: str) -> str:
    redacted = URL_USERINFO.sub(r"\g<scheme>[REDACTED]@", value)
    redacted = SECRET_ASSIGNMENT.sub(
        lambda match: f"{match.group('key')}=[REDACTED]", redacted
    )
    redacted = URL_PATH_SECRET.sub(
        lambda match: f"{match.group('prefix')}[REDACTED]", redacted
    )
    return BEARER.sub(r"\1 [REDACTED]", redacted)


def output_summary(value: str) -> dict[str, Any]:
    encoded = value.encode("utf-8", errors="replace")
    return {
        "bytes": len(encoded),
        "lines": len(value.splitlines()),
        "opaque_sha256": hmac.new(
            REDACTION_KEY, encoded, hashlib.sha256
        ).hexdigest(),
    }


def identifier_hash(value: str) -> str:
    return hmac.new(
        REDACTION_KEY,
        value.strip().lower().encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def is_windows() -> bool:
    """Return the runtime platform without mutating process-wide ``os.name``."""
    return os.name == "nt"


def stable_file_metadata(value: os.stat_result) -> tuple[int, ...]:
    """Fields that must remain stable for a trustworthy file read."""
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


YAML_KEY_TOKEN = r'(?:"(?:\\.|[^"\\])*"|\'(?:\'\'|[^\'])*\'|[A-Za-z0-9_.-]+)'
YAML_VALUE_TOKEN = r'(?:"(?:\\.|[^"\\])*"|\'(?:\'\'|[^\'])*\'|[^\s#,}\]]+)'


def normalise_yaml_scalar(value: str) -> str:
    clean = value.strip()
    if len(clean) >= 2 and clean.startswith('"') and clean.endswith('"'):
        try:
            decoded = json.loads(clean)
            return decoded if isinstance(decoded, str) else clean
        except (json.JSONDecodeError, TypeError):
            return clean
    if len(clean) >= 2 and clean.startswith("'") and clean.endswith("'"):
        return clean[1:-1].replace("''", "'")
    return clean


def yaml_scalar_value(raw: str, anchors: dict[str, str]) -> Optional[str]:
    clean = raw.strip()
    anchor = re.match(r"^&[A-Za-z0-9_.-]+\s+", clean)
    if anchor:
        clean = clean[anchor.end():].lstrip()
    token = re.match(YAML_VALUE_TOKEN, clean)
    if not token:
        return None
    value = normalise_yaml_scalar(token.group(0))
    if value.startswith("*"):
        return anchors.get(value[1:], value)
    return value


def workflow_scalar_anchors(content: str) -> dict[str, str]:
    anchors: dict[str, str] = {}
    scalar_indent: Optional[int] = None
    scalar = re.compile(
        r"^\s*(?:-\s*)?(?:[^:#]+|\"[^\"]+\"|'[^']+')\s*:\s*"
        r"[|>](?:[1-9][-+]?|[-+][1-9]?)?\s*(?:#.*)?$"
    )
    anchored = re.compile(
        rf":\s*&(?P<name>[A-Za-z0-9_.-]+)\s+(?P<value>{YAML_VALUE_TOKEN})"
    )
    for line in content.splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if scalar_indent is not None:
            if not stripped or indent > scalar_indent:
                continue
            scalar_indent = None
        if scalar.match(line):
            scalar_indent = indent
            continue
        for match in anchored.finditer(line):
            value = normalise_yaml_scalar(match.group("value"))
            if not value.startswith("*"):
                anchors[match.group("name")] = value
    return anchors


def heuristic_workflow_action_references(content: str) -> list[str]:
    references: list[str] = []
    anchors = workflow_scalar_anchors(content)
    containers: list[tuple[int, str]] = []
    scalar_indent: Optional[int] = None
    explicit_uses_indent: Optional[int] = None
    explicit_uses_is_action = False
    block = re.compile(
        rf"^\s*(?:-\s*)?(?P<key>{YAML_KEY_TOKEN})\s*:\s*(?P<value>.*)$"
    )
    flow = re.compile(
        rf"(?:^|[{{,])\s*(?P<key>{YAML_KEY_TOKEN})\s*:\s*"
        rf"(?P<anchor>&[A-Za-z0-9_.-]+\s+)?(?P<value>{YAML_VALUE_TOKEN})"
    )
    explicit = re.compile(
        rf"^\s*(?:-\s*)?\?\s*(?P<key>{YAML_KEY_TOKEN})\s*(?:#.*)?$"
    )
    explicit_value = re.compile(r"^\s*:\s*(?P<value>.*)$")
    scalar = re.compile(
        r"^\s*(?:-\s*)?(?:[^:#]+|\"[^\"]+\"|'[^']+')\s*:\s*"
        r"[|>](?:[1-9][-+]?|[-+][1-9]?)?\s*(?:#.*)?$"
    )

    def is_action_context() -> bool:
        path = [key for _, key in containers]
        return (
            len(path) == 2
            and path[0] == "jobs"
        ) or (
            len(path) == 3
            and path[0] == "jobs"
            and path[2] == "steps"
        )

    def flow_depth_before(value: str, end: int) -> int:
        depth = 0
        quote: Optional[str] = None
        escaped = False
        for character in value[:end]:
            if escaped:
                escaped = False
                continue
            if quote == '"' and character == "\\":
                escaped = True
                continue
            if quote:
                if character == quote:
                    quote = None
                continue
            if character in {'"', "'"}:
                quote = character
            elif character == "{":
                depth += 1
            elif character == "}":
                depth = max(0, depth - 1)
        return depth

    for line in content.splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if scalar_indent is not None:
            if not stripped or indent > scalar_indent:
                continue
            scalar_indent = None
        if not stripped or stripped.startswith("#"):
            continue
        effective_indent = indent + 2 if line.lstrip().startswith("- ") else indent
        while containers and effective_indent <= containers[-1][0]:
            containers.pop()
        if scalar.match(line):
            scalar_indent = indent
            continue
        if explicit_uses_indent is not None:
            match = explicit_value.match(line)
            if match and indent >= explicit_uses_indent:
                value = yaml_scalar_value(match.group("value"), anchors)
                if value is not None and explicit_uses_is_action:
                    references.append(value)
                explicit_uses_indent = None
                explicit_uses_is_action = False
                continue
            if stripped:
                explicit_uses_indent = None
                explicit_uses_is_action = False
        match = explicit.match(line)
        if match and normalise_yaml_scalar(match.group("key")) == "uses":
            explicit_uses_indent = indent
            explicit_uses_is_action = is_action_context()
            continue
        match = block.match(line)
        if match:
            key = normalise_yaml_scalar(match.group("key"))
            if key == "uses":
                if is_action_context():
                    value = yaml_scalar_value(match.group("value"), anchors)
                    if value is not None:
                        references.append(value)
                continue
            raw_value = match.group("value").strip()
            if not raw_value or raw_value.startswith("#"):
                containers.append((effective_indent, key))
            elif raw_value.startswith("{") and [
                item for _, item in containers
            ] == ["jobs"]:
                for flow_match in flow.finditer(raw_value):
                    depth = flow_depth_before(raw_value, flow_match.start())
                    if flow_match.group(0).lstrip().startswith("{"):
                        depth += 1
                    if (
                        depth == 1
                        and normalise_yaml_scalar(flow_match.group("key"))
                        == "uses"
                    ):
                        raw = (flow_match.group("anchor") or "") + flow_match.group("value")
                        value = yaml_scalar_value(raw, anchors)
                        if value is not None:
                            references.append(value)
            continue
        for match in flow.finditer(line):
            depth = flow_depth_before(line, match.start())
            if match.group(0).lstrip().startswith("{"):
                depth += 1
            if (
                depth == 1
                and
                normalise_yaml_scalar(match.group("key")) == "uses"
                and is_action_context()
            ):
                raw = (match.group("anchor") or "") + match.group("value")
                value = yaml_scalar_value(raw, anchors)
                if value is not None:
                    references.append(value)
    return references


def workflow_action_references(
    content: str,
) -> tuple[list[str], bool, Optional[str]]:
    """Return action references, semantic-parser availability, and parse error."""
    fallback = heuristic_workflow_action_references(content)
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        return fallback, False, None
    try:
        document = yaml.safe_load(content)
    except yaml.YAMLError as error:
        return fallback, True, type(error).__name__

    references: list[str] = []
    jobs = document.get("jobs") if isinstance(document, dict) else None
    if isinstance(jobs, dict):
        for job in jobs.values():
            if not isinstance(job, dict):
                continue
            reusable = job.get("uses")
            if isinstance(reusable, str):
                references.append(reusable)
            steps = job.get("steps")
            if not isinstance(steps, list):
                continue
            for step in steps:
                if not isinstance(step, dict):
                    continue
                action = step.get("uses")
                if isinstance(action, str):
                    references.append(action)
    return references, True, None


def composite_action_references(
    content: str,
) -> tuple[list[str], bool, Optional[str]]:
    """Return executable references from a GitHub composite action manifest."""
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        return [], False, None
    try:
        document = yaml.safe_load(content)
    except yaml.YAMLError as error:
        return [], True, type(error).__name__

    references: list[str] = []
    runs = document.get("runs") if isinstance(document, dict) else None
    if not isinstance(runs, dict) or str(runs.get("using", "")).lower() != "composite":
        return references, True, None
    steps = runs.get("steps")
    if not isinstance(steps, list):
        return references, True, None
    for step in steps:
        if not isinstance(step, dict):
            continue
        action = step.get("uses")
        if isinstance(action, str):
            references.append(action)
    return references, True, None


def workflow_schedule_candidate(content: str) -> bool:
    """Conservatively identify a schedule under a top-level GitHub `on` map."""
    scalar_indent: Optional[int] = None
    on_indent: Optional[int] = None
    scalar = re.compile(
        r"^\s*(?:-\s*)?(?:[^:#]+|\"[^\"]+\"|'[^']+')\s*:\s*"
        r"[|>](?:[1-9][-+]?|[-+][1-9]?)?\s*(?:#.*)?$"
    )
    top_level_on = re.compile(r"^(?:on|\"on\"|'on')\s*:\s*(?:#.*)?$")
    schedule = re.compile(r"^\s*(?:schedule|\"schedule\"|'schedule')\s*:")
    flow_on = re.compile(
        r"^(?:on|\"on\"|'on')\s*:\s*\{[^}]*"
        r"(?:schedule|\"schedule\"|'schedule')\s*:"
    )
    for line in content.splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if scalar_indent is not None:
            if not stripped or indent > scalar_indent:
                continue
            scalar_indent = None
        if scalar.match(line):
            scalar_indent = indent
            continue
        if indent == 0 and flow_on.match(line):
            return True
        if indent == 0 and top_level_on.match(line):
            on_indent = indent
            continue
        if on_indent is not None:
            if stripped and indent <= on_indent:
                on_indent = None
            elif schedule.match(line):
                return True
    return False


def immutable_action_reference(reference: str) -> bool:
    if reference.startswith("./"):
        return True
    if reference.startswith("docker://"):
        if "@sha256:" not in reference:
            return False
        return bool(FULL_DIGEST.match(reference.rsplit("@sha256:", 1)[1]))
    if "@" not in reference:
        return False
    return bool(FULL_SHA.match(reference.rsplit("@", 1)[1]))


def safe_remote_host(value: str) -> str:
    clean = value.strip()
    if "://" in clean:
        authority = clean.split("://", 1)[1].split("/", 1)[0].rsplit("@", 1)[-1]
        return authority or "unknown"
    if re.match(r"^[^/\\]+@[^:]+:", clean):
        return clean.split("@", 1)[1].split(":", 1)[0]
    return "local-or-unknown"


def safe_remote_repository(value: str) -> Optional[str]:
    clean = value.strip().split("?", 1)[0].split("#", 1)[0]
    if "://" in clean:
        remainder = clean.split("://", 1)[1]
        path = remainder.split("/", 1)[1] if "/" in remainder else ""
    elif re.match(r"^[^/\\]+@[^:]+:", clean):
        path = clean.split(":", 1)[1]
    else:
        return None
    parts = [part for part in path.strip("/").split("/") if part]
    if len(parts) < 2:
        return None
    return "/".join(parts[-2:]).removesuffix(".git")


@dataclasses.dataclass
class Finding:
    id: str
    plane: str
    status: str
    severity: str
    title: str
    risk: str
    remediation: str
    evidence: list[str]
    blocking: bool = False
    action_class: str = "internal_diagnostic"
    protected_action: bool = False
    owner: str = "Senior Harness"
    observed_at: str = dataclasses.field(
        default_factory=lambda: dt.datetime.now(dt.timezone.utc).isoformat()
    )

    def as_dict(self) -> dict[str, Any]:
        result = dataclasses.asdict(self)
        result["evidence_sha256"] = hashlib.sha256(
            json.dumps(self.evidence, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return result


class Harness:
    def __init__(self, root: pathlib.Path, expected_repository: Optional[str] = None) -> None:
        self.root = root.resolve()
        self.expected_repository = expected_repository
        self.findings: list[Finding] = []
        self.commands: list[dict[str, Any]] = []
        self.files: list[str] = []
        self.tracked_files: set[str] = set()
        self.tracked_blobs: dict[str, str] = {}
        self.file_inventory_proven = False
        self.tracked_file_inventory_proven = False
        host_fingerprint = identifier_hash(platform.node())[:16]
        self.inventory: dict[str, Any] = {
            "runtime": {
                "host_fingerprint": host_fingerprint,
                "platform": platform.platform(),
                "python": platform.python_version(),
            }
        }

    def add(
        self,
        finding_id: str,
        plane: str,
        status: str,
        severity: str,
        title: str,
        risk: str,
        remediation: str,
        evidence: Iterable[str],
        blocking: bool = False,
        action_class: str = "internal_diagnostic",
        protected_action: bool = False,
    ) -> None:
        if plane not in PLANES:
            raise ValueError(f"unknown plane: {plane}")
        if status not in STATES:
            raise ValueError(f"unknown state: {status}")
        self.findings.append(
            Finding(
                id=finding_id,
                plane=plane,
                status=status,
                severity=severity,
                title=title,
                risk=risk,
                remediation=remediation,
                evidence=list(evidence),
                blocking=blocking,
                action_class=action_class,
                protected_action=protected_action,
            )
        )

    def run(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        safe_env = {
            key: value
            for key, value in os.environ.items()
            if key.upper() in SAFE_ENV_NAMES
        }
        try:
            result = subprocess.run(
                args,
                cwd=self.root,
                env=safe_env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=COMMAND_TIMEOUT_SECONDS,
            )
        except FileNotFoundError:
            result = subprocess.CompletedProcess(
                args=args,
                returncode=127,
                stdout="",
                stderr=f"{args[0]} is unavailable from this runtime",
            )
        except subprocess.TimeoutExpired as error:
            stdout = error.stdout if isinstance(error.stdout, str) else ""
            stderr = error.stderr if isinstance(error.stderr, str) else ""
            result = subprocess.CompletedProcess(
                args=args,
                returncode=124,
                stdout=stdout,
                stderr=stderr or f"command timed out after {COMMAND_TIMEOUT_SECONDS}s",
            )
        self.commands.append(
            {
                "command": pathlib.Path(args[0]).name,
                "operation": (
                    args[1]
                    if len(args) > 1
                    and re.fullmatch(r"[a-zA-Z0-9_-]+", args[1])
                    else None
                ),
                "argument_count": max(0, len(args) - 1),
                "observed_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "exit_code": result.returncode,
                "stdout": output_summary(result.stdout),
                "stderr": output_summary(result.stderr),
            }
        )
        return result

    def read_text_safe(
        self, relative: str, limit: int = 2_000_000
    ) -> tuple[str, Optional[str]]:
        """Read a regular repository file without following path components."""
        candidate = pathlib.PurePath(relative)
        parts = candidate.parts
        if (
            candidate.is_absolute()
            or not parts
            or any(part in {"", ".", ".."} for part in parts)
            or limit < 0
        ):
            return "", "invalid_path"
        if (
            not hasattr(os, "O_NOFOLLOW")
            or not hasattr(os, "O_DIRECTORY")
            or os.open not in os.supports_dir_fd
            or os.stat not in os.supports_dir_fd
            or os.stat not in os.supports_follow_symlinks
        ):
            return "", "no_follow_unavailable"

        descriptors: list[int] = []
        directory_links: list[tuple[int, str, os.stat_result]] = []
        file_descriptor: Optional[int] = None
        try:
            directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            if hasattr(os, "O_CLOEXEC"):
                directory_flags |= os.O_CLOEXEC
            current = os.open(self.root, directory_flags)
            descriptors.append(current)
            for part in parts[:-1]:
                before = os.stat(part, dir_fd=current, follow_symlinks=False)
                if not stat_module.S_ISDIR(before.st_mode):
                    return "", "symlink_or_non_regular"
                child = os.open(part, directory_flags, dir_fd=current)
                opened = os.fstat(child)
                if stable_file_metadata(before) != stable_file_metadata(opened):
                    os.close(child)
                    return "", "path_identity_changed"
                directory_links.append((current, part, opened))
                descriptors.append(child)
                current = child

            leaf = parts[-1]
            before = os.stat(leaf, dir_fd=current, follow_symlinks=False)
            if not stat_module.S_ISREG(before.st_mode):
                return "", "symlink_or_non_regular"
            file_flags = os.O_RDONLY | os.O_NOFOLLOW
            if hasattr(os, "O_CLOEXEC"):
                file_flags |= os.O_CLOEXEC
            file_descriptor = os.open(leaf, file_flags, dir_fd=current)
            opened = os.fstat(file_descriptor)
            if not stat_module.S_ISREG(opened.st_mode):
                return "", "symlink_or_non_regular"
            if stable_file_metadata(before) != stable_file_metadata(opened):
                return "", "path_identity_changed"
            if opened.st_size > limit:
                return "", "too_large"

            chunks: list[bytes] = []
            observed = 0
            while True:
                chunk = os.read(file_descriptor, min(65_536, limit + 1 - observed))
                if not chunk:
                    break
                chunks.append(chunk)
                observed += len(chunk)
                if observed > limit:
                    return "", "too_large"

            after_file = os.stat(leaf, dir_fd=current, follow_symlinks=False)
            after_open = os.fstat(file_descriptor)
            expected_file = stable_file_metadata(opened)
            if (
                stable_file_metadata(after_file) != expected_file
                or stable_file_metadata(after_open) != expected_file
            ):
                return "", "path_identity_changed"
            for parent, name, expected in directory_links:
                after_directory = os.stat(
                    name, dir_fd=parent, follow_symlinks=False
                )
                if (
                    not stat_module.S_ISDIR(after_directory.st_mode)
                    or stable_file_metadata(after_directory)
                    != stable_file_metadata(expected)
                ):
                    return "", "path_identity_changed"
            try:
                content = b"".join(chunks).decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                return "", "invalid_utf8"
            return content, None
        except (OSError, ValueError):
            return "", "inaccessible"
        finally:
            if file_descriptor is not None:
                try:
                    os.close(file_descriptor)
                except OSError:
                    pass
            for descriptor in reversed(descriptors):
                try:
                    os.close(descriptor)
                except OSError:
                    pass

    def text(self, relative: str, limit: int = 2_000_000) -> str:
        content, _ = self.read_text_safe(relative, limit)
        return content

    def local_reference_source(
        self, reference: str
    ) -> tuple[Optional[str], Optional[str]]:
        """Resolve a local action/workflow reference to a tracked source."""
        if not reference.startswith("./"):
            return None, None
        raw = reference[2:]
        path = pathlib.PurePosixPath(raw)
        parts = path.parts
        if (
            not raw
            or path.is_absolute()
            or any(part in {"", ".", ".."} for part in parts)
            or "@" in raw
        ):
            return None, "invalid_local_reference"
        relative = path.as_posix()
        is_reusable_workflow = (
            len(parts) == 3
            and parts[:2] == (".github", "workflows")
            and path.suffix in {".yml", ".yaml"}
        )
        if is_reusable_workflow:
            if not self.tracked_file_inventory_proven:
                return None, "tracked_inventory_unavailable"
            if relative not in self.tracked_files:
                if relative in self.files:
                    return None, "untracked_local_workflow"
                return None, "missing_local_workflow"
            return relative, None
        combined_manifests = [
            candidate
            for candidate in (
                relative.rstrip("/") + "/action.yml",
                relative.rstrip("/") + "/action.yaml",
            )
            if candidate in self.files
        ]
        if not self.tracked_file_inventory_proven:
            return None, "tracked_inventory_unavailable"
        tracked_manifests = [
            candidate
            for candidate in combined_manifests
            if candidate in self.tracked_files
        ]
        if not tracked_manifests:
            if combined_manifests:
                return None, "untracked_local_action_manifest"
            return None, "missing_local_action_manifest"
        if len(tracked_manifests) != 1 or len(combined_manifests) != 1:
            return None, "ambiguous_local_action_manifest"
        return tracked_manifests[0], None

    def head_content_error(
        self, relative: str, content: str
    ) -> Optional[str]:
        """Bind safely read tracked content to its canonical HEAD blob."""
        if not self.tracked_file_inventory_proven:
            return "tracked_inventory_unavailable"
        expected = self.tracked_blobs.get(relative)
        if expected is None:
            return None
        algorithm = {40: "sha1", 64: "sha256"}.get(len(expected))
        if algorithm is None:
            return "head_content_check_failed"
        encoded = content.encode("utf-8")
        digest = hashlib.new(algorithm)
        digest.update(f"blob {len(encoded)}\0".encode("ascii"))
        digest.update(encoded)
        actual = digest.hexdigest()
        if actual != expected:
            return "head_content_mismatch"
        return None

    def discover_files(self) -> None:
        tracked = self.run(["git", "ls-tree", "-r", "-z", "HEAD"])
        if tracked.returncode == 0:
            try:
                tracked_blobs: dict[str, str] = {}
                seen_paths: set[str] = set()
                object_id_length: Optional[int] = None
                for record in tracked.stdout.split("\0"):
                    if not record:
                        continue
                    metadata, path = record.split("\t", 1)
                    mode, object_type, object_id = metadata.split(" ", 2)
                    canonical_path = pathlib.PurePosixPath(path)
                    path_parts = path.split("/")
                    valid_pair = (
                        object_type == "blob"
                        and mode in {"100644", "100755", "120000"}
                    ) or (
                        object_type == "commit" and mode == "160000"
                    )
                    if (
                        not valid_pair
                        or not re.fullmatch(
                            r"(?:[0-9a-f]{40}|[0-9a-f]{64})", object_id
                        )
                        or not path
                        or canonical_path.is_absolute()
                        or any(
                            part in {"", ".", ".."} for part in path_parts
                        )
                        or canonical_path.as_posix() != path
                        or path in seen_paths
                    ):
                        raise ValueError("invalid HEAD tree entry")
                    seen_paths.add(path)
                    if object_id_length is None:
                        object_id_length = len(object_id)
                    elif len(object_id) != object_id_length:
                        raise ValueError("mixed HEAD object formats")
                    if object_type == "blob":
                        tracked_blobs[path] = object_id
                self.tracked_blobs = tracked_blobs
                self.tracked_files = set(tracked_blobs)
                self.tracked_file_inventory_proven = True
            except ValueError:
                tracked = subprocess.CompletedProcess(
                    args=tracked.args,
                    returncode=1,
                    stdout="",
                    stderr="malformed HEAD tree inventory",
                )
                self.tracked_blobs = {}
                self.tracked_files = set()
                self.tracked_file_inventory_proven = False
        else:
            self.tracked_blobs = {}
            self.tracked_files = set()
            self.tracked_file_inventory_proven = False
        if not self.tracked_file_inventory_proven:
            self.add(
                "SH-REPO-006", "repository", "FAILED", "P1",
                "HEAD file inventory failed",
                "Local executable references cannot be bound to the exact commit without a HEAD-tree inventory.",
                "Repair the Git HEAD inventory command and rerun; do not use working-tree files as release evidence.",
                [
                    f"git_ls_tree_exit={tracked.returncode}",
                    "stderr_opaque_sha256="
                    + output_summary(tracked.stderr)["opaque_sha256"],
                ], True,
            )
        listed = self.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"])
        if listed.returncode == 0:
            self.files = sorted(item for item in listed.stdout.split("\0") if item)
            self.file_inventory_proven = True
            return
        self.files = []
        self.file_inventory_proven = False
        self.add(
            "SH-REPO-005", "repository", "FAILED", "P1",
            "Git file inventory failed",
            "A filesystem fallback can include ignored private material or omit Git semantics.",
            "Repair the Git inventory command and rerun; do not infer repository coverage from a filesystem walk.",
            [
                f"git_ls_files_exit={listed.returncode}",
                "stderr_opaque_sha256="
                + output_summary(listed.stderr)["opaque_sha256"],
            ], True,
        )

    def probe_repository(self) -> None:
        inside = self.run(["git", "rev-parse", "--is-inside-work-tree"])
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            self.add(
                "SH-REPO-001", "repository", "FAILED", "P1",
                "Target is not a Git worktree",
                "The exact revision and provenance cannot be established.",
                "Run against the canonical checked-out repository.",
                [
                    f"git_rev_parse_exit={inside.returncode}",
                    "stderr_opaque_sha256="
                    + output_summary(inside.stderr)["opaque_sha256"],
                ], True,
            )
            self.inventory["head_sha"] = None
            return
        head = self.run(["git", "rev-parse", "HEAD"])
        status = self.run(["git", "status", "--porcelain=v1"])
        remote_names_result = self.run(["git", "remote"])
        remote_names = sorted(item for item in remote_names_result.stdout.splitlines() if item)
        remote_hosts: list[str] = []
        remote_repositories: list[str] = []
        probe_failures: list[str] = []
        if head.returncode != 0:
            probe_failures.append(f"head_exit={head.returncode}")
        if status.returncode != 0:
            probe_failures.append(f"status_exit={status.returncode}")
        if remote_names_result.returncode != 0:
            probe_failures.append(f"remote_list_exit={remote_names_result.returncode}")
        for remote_name in remote_names:
            remote_url = self.run(["git", "remote", "get-url", remote_name])
            if remote_url.returncode == 0:
                remote_hosts.append(safe_remote_host(remote_url.stdout))
                repository = safe_remote_repository(remote_url.stdout)
                if repository:
                    remote_repositories.append(repository)
            else:
                probe_failures.append(
                    f"remote_url_exit={remote_url.returncode}"
                )
        sha = head.stdout.strip() if head.returncode == 0 else None
        dirty = bool(status.stdout.strip()) if status.returncode == 0 else None
        repository_probe_ok = not probe_failures
        self.inventory.update(
            {
                "head_sha": sha,
                "dirty_worktree": dirty,
                "remote_count": len(remote_names),
                "remote_host_hashes": sorted(
                    {identifier_hash(item) for item in remote_hosts}
                ),
                "remote_repository_hashes": sorted(
                    {identifier_hash(item) for item in remote_repositories}
                ),
                "expected_repository_opaque_sha256": (
                    identifier_hash(self.expected_repository)
                    if self.expected_repository
                    else None
                ),
            }
        )
        if probe_failures:
            self.add(
                "SH-REPO-004", "repository", "FAILED", "P1",
                "Repository state probe failed",
                "Revision, dirty state, or remote provenance cannot be trusted.",
                "Repair the local Git/runtime failure and rerun the baseline.",
                probe_failures,
                True,
            )
        if self.expected_repository:
            matches = any(
                item.lower() == self.expected_repository.lower()
                for item in remote_repositories
            )
            state = (
                "PROVEN"
                if matches and repository_probe_ok
                else "FAILED"
                if not matches and repository_probe_ok
                else "UNPROVEN"
            )
            self.add(
                "SH-REPO-002", "repository", state, "P1" if state != "PROVEN" else "INFO",
                "Canonical repository identity matched" if state == "PROVEN" else "Canonical repository identity not proven",
                "None; the target matches the caller-provided canonical identity." if state == "PROVEN" else "The harness may be auditing an unrelated clone, fork, or incomplete Git state.",
                "Retain the exact SHA with every harness receipt." if state == "PROVEN" else "Repair Git probes and run against the canonical owner/repository.",
                [
                    f"expected_opaque_sha256={identifier_hash(self.expected_repository)}",
                    "observed_opaque_sha256="
                    + (
                        ",".join(
                            sorted(
                                {identifier_hash(item) for item in remote_repositories}
                            )
                        )
                        or "none"
                    ),
                    f"HEAD={sha or 'unavailable'}",
                ],
                state == "FAILED",
            )
        else:
            self.add(
                "SH-REPO-002", "repository", "UNPROVEN", "P1",
                "Repository provenance captured without a canonical identity assertion",
                "An unrelated clone or fork can otherwise appear healthy.",
                "Rerun with --expected-repository owner/name.",
                [
                    "observed_opaque_sha256="
                    + (
                        ",".join(
                            sorted(
                                {identifier_hash(item) for item in remote_repositories}
                            )
                        )
                        or "none"
                    ),
                    f"HEAD={sha or 'unavailable'}",
                ], False,
            )
        if dirty is True:
            self.add(
                "SH-REPO-003", "repository", "UNPROVEN", "P1",
                "Worktree contains uncommitted changes",
                "Results cannot be bound only to the recorded commit SHA.",
                "Record the patch hash or rerun from an isolated clean worktree.",
                [
                    f"dirty_entry_count={len(status.stdout.splitlines())}",
                    "status_opaque_sha256="
                    + output_summary(status.stdout)["opaque_sha256"],
                ], False,
            )

    def probe_inventory(self) -> None:
        suffixes = Counter(pathlib.Path(name).suffix.lower() for name in self.files)
        package_files = [name for name in self.files if pathlib.Path(name).name in {
            "package.json", "pyproject.toml", "Cargo.toml", "go.mod", "pom.xml", "Gemfile"
        }]
        locks = [name for name in self.files if pathlib.Path(name).name in {
            "pnpm-lock.yaml", "package-lock.json", "yarn.lock", "poetry.lock", "uv.lock", "Cargo.lock", "go.sum"
        }]
        docker = [name for name in self.files if "docker" in pathlib.Path(name).name.lower()]
        source_count = sum(count for suffix, count in suffixes.items() if suffix in SOURCE_SUFFIXES)
        self.inventory.update(
            {
                "tracked_files": len(self.files),
                "source_files": source_count,
                "package_manifests": len(package_files),
                "lockfiles": len(locks),
                "docker_files": len(docker),
            }
        )
        inventory_state = "PROVEN" if self.file_inventory_proven else "UNPROVEN"
        self.add(
            "SH-ARCH-001", "architecture", inventory_state,
            "INFO" if inventory_state == "PROVEN" else "P1",
            "Static software estate inventoried"
            if inventory_state == "PROVEN"
            else "Static software estate was not inventoried",
            "The inventory proves presence, not that runtime boundaries work."
            if inventory_state == "PROVEN"
            else "Downstream file counts are incomplete because Git inventory failed.",
            "Use the inventory to build and execute the service dependency graph."
            if inventory_state == "PROVEN"
            else "Repair the Git inventory command and rerun before relying on file coverage.",
            [f"tracked_files={len(self.files)}", f"source_files={source_count}", f"manifests={len(package_files)}"],
        )
        if len(package_files) > 1:
            self.add(
                "SH-ARCH-002", "architecture", "UNPROVEN", "P1",
                "Multi-package dependency graph not runtime-proven",
                "Root-only checks can leave services and packages untested.",
                "Resolve workspace ownership and run each package's declared gates.",
                [f"package_manifests={len(package_files)}"],
            )

    def probe_code_and_tests(self) -> None:
        todos: list[str] = []
        source_guards: list[str] = []
        tests: list[str] = []
        for name in self.files:
            path = pathlib.Path(name)
            lower = name.lower()
            is_test = any(token in lower for token in (".test.", ".spec.", "__tests__", "/tests/", "test_"))
            if is_test:
                tests.append(name)
            if path.suffix.lower() not in TEXT_SUFFIXES:
                continue
            content = self.text(name)
            if content and TODO.search(content):
                todos.append(name)
            if is_test and content and SOURCE_GUARD.search(content):
                source_guards.append(name)
        mutation_files: list[str] = []
        for name in self.files:
            basename = pathlib.Path(name).name.lower()
            content = self.text(name) if pathlib.Path(name).suffix.lower() in TEXT_SUFFIXES else ""
            if (
                "stryker" in basename
                or basename in {".mutmut-config", "cosmic-ray.toml"}
                or (basename == "package.json" and "@stryker-mutator/" in content)
                or (basename == "pyproject.toml" and "[tool.mutmut]" in content)
                or (basename == "pyproject.toml" and "[cosmic-ray]" in content)
            ):
                mutation_files.append(name)
        self.inventory.update(
            {
                "test_files": len(tests),
                "todo_files": len(todos),
                "source_guard_candidates": len(source_guards),
                "mutation_files": len(mutation_files),
            }
        )
        self.add(
            "SH-CODE-001", "code_legacy", "UNPROVEN", "P1",
            "Legacy-risk markers inventoried but not caller-traced",
            "Counting markers cannot prove whether live callers use stale or duplicate paths.",
            "Trace high-risk markers, duplicate entry points, and their production callers.",
            [f"files_with_TODO_FIXME_HACK={len(todos)}"],
        )
        if source_guards:
            self.add(
                "SH-TEST-001", "test_integrity", "UNPROVEN", "P1",
                "Source-marker test candidates require mutation proof",
                "A test may pass while guarded behaviour is bypassed or expressed differently.",
                "Plant each guarded defect at its production caller and prove the test fails.",
                [f"candidate_count={len(source_guards)}"],
            )
        if not mutation_files:
            self.add(
                "SH-TEST-002", "test_integrity", "UNPROVEN", "P1",
                "No repository mutation harness discovered",
                "Critical guards may never be shown to detect the defects they claim to prevent.",
                "Add targeted planted-defect tests for release-blocking controls.",
                [f"test_files={len(tests)}", "mutation_files=0"],
            )
        else:
            self.add(
                "SH-TEST-003", "test_integrity", "PROVEN", "INFO",
                "Mutation-related assets discovered",
                "Presence does not prove the mutations execute in CI.",
                "Run the mutation lane and retain killed/survived results.",
                [
                    "path_opaque_sha256=" + identifier_hash(name)
                    for name in mutation_files[:20]
                ],
            )

    def probe_database(self) -> None:
        migrations = [name for name in self.files if "/migrations/" in f"/{name}" and name.lower().endswith(".sql")]
        prefixes: dict[tuple[str, str], list[str]] = defaultdict(list)
        rls_mentions = 0
        security_definer_mentions = 0
        for name in migrations:
            migration_path = pathlib.Path(name)
            match = re.match(r"([^_/]+)_", migration_path.name)
            if match:
                prefixes[(str(migration_path.parent), match.group(1))].append(name)
            content = self.text(name)
            rls_mentions += len(RLS.findall(content))
            security_definer_mentions += len(re.findall(r"security\s+definer", content, re.IGNORECASE))
        duplicates = {
            f"{directory}::{prefix}": value
            for (directory, prefix), value in prefixes.items()
            if len(value) > 1
        }
        self.inventory.update(
            {
                "migration_files": len(migrations),
                "duplicate_migration_prefix_groups": len(duplicates),
                "rls_policy_mentions": rls_mentions,
                "security_definer_mentions": security_definer_mentions,
            }
        )
        if duplicates:
            evidence = [
                f"group_opaque_sha256={identifier_hash(scope)}; files={len(names)}"
                for scope, names in sorted(duplicates.items())
            ]
            self.add(
                "SH-DB-001", "database_data", "FAILED", "P1",
                "Duplicate migration version prefixes detected",
                "Migration order or deployment reconciliation can become ambiguous.",
                "Reconcile migration lineage in an isolated database branch before changing production.",
                evidence[:20], True,
            )
        self.add(
            "SH-DB-002", "database_data", "UNPROVEN", "P1",
            "Live database state not compared with migrations",
            "Migration files cannot prove production schema, RLS, storage policy, data quality, or recovery state.",
            "Run read-only live schema, policy, storage, integrity, and backup probes with an exact environment receipt.",
            [f"migration_files={len(migrations)}", f"rls_policy_mentions={rls_mentions}"],
        )

    def probe_delivery_security(self) -> None:
        source_files = sorted(set(self.files) | self.tracked_files)
        workflows = [
            name
            for name in source_files
            if name.startswith(".github/workflows/")
            and "/" not in name.removeprefix(".github/workflows/")
            and pathlib.Path(name).suffix in {".yml", ".yaml"}
        ]
        composite_actions = [
            name
            for name in source_files
            if pathlib.Path(name).name in {"action.yml", "action.yaml"}
        ]
        unpinned: list[str] = []
        schedules: list[str] = []
        parse_failures: list[str] = []
        semantic_unavailable: list[str] = []
        unsafe_sources: list[str] = []
        local_reference_failures: list[str] = []
        semantic_parser_available = False
        for name in workflows:
            content, unsafe_reason = self.read_text_safe(name)
            if not unsafe_reason:
                unsafe_reason = self.head_content_error(name, content)
            if unsafe_reason:
                unsafe_sources.append(
                    "source_opaque_sha256="
                    + identifier_hash(name)
                    + "; reason="
                    + unsafe_reason
                )
                continue
            if workflow_schedule_candidate(content):
                schedules.append(name)
            action_references, semantic_available, parse_error = (
                workflow_action_references(content)
            )
            semantic_parser_available = (
                semantic_parser_available or semantic_available
            )
            if not semantic_available:
                semantic_unavailable.append(
                    "source_opaque_sha256=" + identifier_hash(name)
                )
            if parse_error:
                parse_failures.append(
                    "workflow_opaque_sha256="
                    + identifier_hash(name)
                    + "; parser_error="
                    + parse_error
                )
            for use in action_references:
                if use.startswith("./"):
                    _, local_error = self.local_reference_source(use)
                    if local_error:
                        local_reference_failures.append(
                            "source_opaque_sha256="
                            + identifier_hash(name)
                            + "; local_ref_opaque_sha256="
                            + identifier_hash(use)
                            + "; reason="
                            + local_error
                        )
                    continue
                if not immutable_action_reference(use):
                    unpinned.append(
                        "workflow_opaque_sha256="
                        + identifier_hash(name)
                        + "; reference="
                        + redact_text(use)
                    )
        for name in composite_actions:
            content, unsafe_reason = self.read_text_safe(name)
            if not unsafe_reason:
                unsafe_reason = self.head_content_error(name, content)
            if unsafe_reason:
                unsafe_sources.append(
                    "source_opaque_sha256="
                    + identifier_hash(name)
                    + "; reason="
                    + unsafe_reason
                )
                continue
            action_references, semantic_available, parse_error = (
                composite_action_references(content)
            )
            semantic_parser_available = (
                semantic_parser_available or semantic_available
            )
            if not semantic_available:
                semantic_unavailable.append(
                    "source_opaque_sha256=" + identifier_hash(name)
                )
            if parse_error:
                parse_failures.append(
                    "composite_action_opaque_sha256="
                    + identifier_hash(name)
                    + "; parser_error="
                    + parse_error
                )
            for use in action_references:
                if use.startswith("./"):
                    _, local_error = self.local_reference_source(use)
                    if local_error:
                        local_reference_failures.append(
                            "source_opaque_sha256="
                            + identifier_hash(name)
                            + "; local_ref_opaque_sha256="
                            + identifier_hash(use)
                            + "; reason="
                            + local_error
                        )
                    continue
                if not immutable_action_reference(use):
                    unpinned.append(
                        "composite_action_opaque_sha256="
                        + identifier_hash(name)
                        + "; reference="
                        + redact_text(use)
                    )
        self.inventory.update({
            "workflow_files": len(workflows),
            "composite_action_files": len(composite_actions),
            "scheduled_workflows": len(schedules),
            "workflow_yaml_semantic_parser_available": semantic_parser_available,
            "workflow_yaml_parse_failures": len(parse_failures),
            "workflow_yaml_semantic_unavailable": len(semantic_unavailable),
            "unsafe_ci_sources": len(unsafe_sources),
            "unresolved_local_ci_references": len(local_reference_failures),
        })
        if unsafe_sources:
            self.add(
                "SH-SUPPLY-006", "security_supply_chain", "FAILED", "P1",
                "CI source cannot be read within the repository boundary",
                "A symlink, non-regular file, race, oversized source, or unsupported no-follow control can hide executable CI content or expose private data.",
                "Replace the source with a regular repository file, restore safe no-follow support, and rerun the supply-chain scan.",
                unsafe_sources[:30], True,
            )
        if local_reference_failures:
            self.add(
                "SH-SUPPLY-007", "security_supply_chain", "FAILED", "P1",
                "Local CI reference does not resolve to one tracked source",
                "A missing, escaping, ambiguous, or symlinked local action/workflow can execute unverified code or make CI fail after a false-green scan.",
                "Replace the reference with one tracked regular workflow or action manifest and rerun the supply-chain scan.",
                local_reference_failures[:30], True,
            )
        if parse_failures:
            self.add(
                "SH-SUPPLY-004", "security_supply_chain", "FAILED", "P1",
                "CI YAML could not be parsed semantically",
                "Malformed or unsupported workflow/action YAML can hide executable references and prevent CI from running as intended.",
                "Repair the CI YAML and rerun the supply-chain scan with a semantic parser.",
                parse_failures[:30], True,
            )
        if semantic_unavailable:
            self.add(
                "SH-SUPPLY-005", "security_supply_chain", "FAILED", "P1",
                "Semantic CI YAML verification is unavailable",
                "Heuristic YAML parsing cannot safely prove every executable workflow or composite-action reference.",
                "Install PyYAML in the isolated scanner environment and rerun the supply-chain gate.",
                semantic_unavailable[:30], True,
            )
        if unpinned:
            self.add(
                "SH-SUPPLY-001", "security_supply_chain", "FAILED", "P1",
                "CI action references are not pinned to immutable commits",
                "A mutable tag can change executable CI code without a repository change.",
                "Pin every third-party action to a reviewed 40-character commit SHA.",
                unpinned[:30], True,
            )
        elif not (
            unsafe_sources
            or local_reference_failures
            or parse_failures
            or semantic_unavailable
        ):
            self.add(
                "SH-SUPPLY-002", "security_supply_chain", "UNPROVEN", "P1",
                "Workflow action references have immutable shape but trust is not proven",
                "A nonexistent or unreviewed 40-character SHA passes a shape-only test.",
                "Bind security-critical workflows to an approved action-pin allowlist and prove execution.",
                [
                    f"workflow_files={len(workflows)}",
                    f"composite_action_files={len(composite_actions)}",
                    "unpinned_action_references=0",
                ],
            )
        tools = ("semgrep", "codeql", "gitleaks", "trivy", "osv-scanner", "syft", "grype")
        availability = {tool: bool(shutil.which(tool)) for tool in tools}
        self.inventory["security_tools_available_from_runtime"] = availability
        missing = [tool for tool, available in availability.items() if not available]
        if missing:
            self.add(
                "SH-SUPPLY-003", "security_supply_chain", "UNPROVEN", "P1",
                "Security scans unavailable from this runtime",
                "No conclusion about repository security can be drawn from unavailable scanners.",
                "Execute approved SAST, dependency, secret, container, and SBOM scans in a capable isolated runner.",
                [f"unavailable_from_this_runtime={','.join(missing)}"],
            )
        senior_harness_schedules = [
            name for name in schedules
            if pathlib.Path(name).name == "senior-harness.yml"
        ]
        if senior_harness_schedules:
            self.add(
                "SH-DELIVERY-001", "delivery_approvals", "UNPROVEN", "P1",
                "Scheduled Senior Harness workflow candidate discovered",
                "A conservative static candidate does not prove valid GitHub YAML, discovery, execution, or evidence publication.",
                "Parse the workflow with GitHub-compatible tooling, then verify a recent scheduled-run receipt and alert delivery.",
                [
                    "workflow_path_opaque_sha256=" + identifier_hash(name)
                    for name in senior_harness_schedules
                ],
            )
        else:
            self.add(
                "SH-DELIVERY-002", "delivery_approvals", "UNPROVEN", "P1",
                "No scheduled Senior Harness drift workflow discovered",
                "Regressions can enter outside a reviewed diff and remain undetected.",
                "Add a scheduled Senior Harness run with retained receipts and failure alerts.",
                [f"workflow_files={len(workflows)}"],
            )
        self.add(
            "SH-DELIVERY-003", "delivery_approvals", "UNPROVEN", "P1",
            "Senior Harness workflow execution receipt not reconciled",
            "A correct workflow definition can still be disabled, fail before evidence, or not be required by branch protection.",
            "Reconcile a completed GitHub Actions receipt for the exact SHA and verify the check is required.",
            ["workflow_execution_receipt=not_reconciled_by_portable_scan"],
        )

    def probe_data_memory_integrations(self) -> None:
        empty_evidence: list[str] = []
        hashes: dict[str, list[str]] = defaultdict(list)
        env_names: set[str] = set()
        memory_files: list[str] = []
        integration_files: list[str] = []
        integration_tokens = ("oauth", "webhook", "composio", "gmail", "calendar", "slack", "telegram", "stripe", "xero")
        for name in self.files:
            lower = name.lower()
            if any(token in lower for token in ("memory", "knowledge", "evidence", "receipt", "wiki")):
                memory_files.append(name)
            if any(token in lower for token in integration_tokens):
                integration_files.append(name)
            path = self.root / name
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size == 0 and any(token in lower for token in ("evidence", "receipt", "memory")):
                empty_evidence.append(name)
            if 0 < size <= 2_000_000 and pathlib.Path(name).suffix.lower() in TEXT_SUFFIXES:
                content = self.text(name)
                if content:
                    hashes[hashlib.sha256(content.encode("utf-8")).hexdigest()].append(name)
                    env_names.update(ENV_NAME.findall(content))
        duplicates = [names for names in hashes.values() if len(names) > 1]
        secret_names = sorted(name for name in env_names if SECRET_NAME.search(name))
        self.inventory.update(
            {
                "memory_knowledge_files": len(memory_files),
                "empty_evidence_files": len(empty_evidence),
                "duplicate_text_groups": len(duplicates),
                "integration_files": len(integration_files),
                "secret_environment_names_referenced": secret_names,
            }
        )
        if empty_evidence:
            self.add(
                "SH-MEMORY-001", "memory_knowledge", "FAILED", "P1",
                "Empty evidence or memory artefacts detected",
                "A file can create false confidence while containing no receipt or knowledge.",
                "Trace its producer and consumer; generate atomic, hashed evidence or remove the false marker with approval.",
                [
                    f"empty_evidence_count={len(empty_evidence)}",
                    "path_opaque_hashes="
                    + ",".join(identifier_hash(item) for item in empty_evidence[:30]),
                ], True,
            )
        self.add(
            "SH-MEMORY-002", "memory_knowledge", "UNPROVEN", "P1",
            "Memory retrieval quality and provenance not runtime-proven",
            "Static files cannot prove current, relevant, tenant-safe retrieval without context bloat.",
            "Test provenance, recency, duplication, recall, precision, retention, and tenant isolation using representative queries.",
            [f"memory_knowledge_files={len(memory_files)}", f"duplicate_text_groups={len(duplicates)}"],
        )
        self.add(
            "SH-INTEGRATION-001", "integrations_tenancy", "UNPROVEN", "P1",
            "Connected accounts and tenant boundaries not runtime-proven",
            "Code presence cannot prove the correct company identity, OAuth scope, webhook signature, or revocation behaviour.",
            "Run read-only account identity and tenant-isolation probes; retain names and scopes, never secret values.",
            [f"integration_related_files={len(integration_files)}", f"secret_names_referenced={len(secret_names)}"],
        )

    def probe_runtime_agents_cost_business(self) -> None:
        agent_files = [name for name in self.files if any(token in name.lower() for token in ("agent", "claude", "codex", "model", "skill"))]
        cost_files = [name for name in self.files if any(token in name.lower() for token in ("cost", "token", "usage", "billing", "budget"))]
        business_files = [name for name in self.files if any(token in name.lower() for token in ("north-star", "north_star", "launch", "revenue", "customer"))]
        self.inventory.update(
            {
                "agent_model_files": len(agent_files),
                "cost_usage_files": len(cost_files),
                "business_outcome_files": len(business_files),
            }
        )
        self.add(
            "SH-RUNTIME-001", "runtime_fleet", "UNPROVEN", "P1",
            "Exact-revision runtime and computer fleet health not proven",
            "Repository checks cannot prove deployed services, queues, cron, workers, logs, alerts, or remote computers are operating.",
            "Collect signed/read-only health receipts from each runtime and bind them to the exact deployed revision.",
            ["portable_scan_scope=repository", "runtime_receipts=0"],
        )
        self.add(
            "SH-AGENT-001", "agents_models", "UNPROVEN", "P1",
            "Agent routing, permissions, independence, and failure handling not executed",
            "Configuration files cannot prove parallel work, model diversity, budget enforcement, or independent review.",
            "Run a traceable task through routing, tool permission, fallback, budget, and independent-review attacks.",
            [f"agent_model_related_files={len(agent_files)}"],
        )
        self.add(
            "SH-COST-001", "performance_cost", "UNPROVEN", "P1",
            "Performance, token, retry, and infrastructure cost not measured",
            "The system may waste paid capacity through retries, context bloat, idle workers, or poor routing.",
            "Collect per-task latency, tokens, retries, model/provider, queue time, and cost; compare against outcome.",
            [f"cost_usage_related_files={len(cost_files)}"],
        )
        self.add(
            "SH-BUSINESS-001", "business_outcome", "UNPROVEN", "P1",
            "Engineering work is not linked to a verified launch or revenue outcome",
            "Activity can grow while the highest-value product remains blocked.",
            "Attach each repair lane to customer impact, expected 30-day income, readiness, deadline, owner, and proof.",
            [f"business_outcome_related_files={len(business_files)}"],
        )

    def execute(self) -> dict[str, Any]:
        self.probe_repository()
        self.discover_files()
        self.probe_inventory()
        self.probe_code_and_tests()
        self.probe_database()
        self.probe_delivery_security()
        self.probe_data_memory_integrations()
        self.probe_runtime_agents_cost_business()
        covered = {finding.plane for finding in self.findings}
        for plane in PLANES:
            if plane not in covered:
                self.add(
                    f"SH-COVERAGE-{plane.upper()}", plane, "UNPROVEN", "P1",
                    "Required stack plane was not probed",
                    "Silent omissions create a false-green system assessment.",
                    "Add and execute a deterministic probe for this plane.",
                    ["automatic coverage backstop"],
                )
        counts = Counter(finding.status for finding in self.findings)
        plane_states: dict[str, str] = {}
        rank = {"FAILED": 3, "UNPROVEN": 2, "PROVEN": 1, "NOT_APPLICABLE": 0}
        for plane in PLANES:
            states = [finding.status for finding in self.findings if finding.plane == plane]
            plane_states[plane] = max(states, key=lambda state: rank[state])
        blockers = [finding for finding in self.findings if finding.blocking and finding.status == "FAILED"]
        if blockers:
            verdict = "FAILED"
        elif any(state == "UNPROVEN" for state in plane_states.values()):
            verdict = "UNPROVEN"
        else:
            verdict = "PROVEN"
        severity_rank = {"P0": 0, "P1": 1, "P2": 2, "INFO": 3}
        repair = [
            {
                "finding_id": finding.id,
                "priority": finding.severity,
                "title": finding.title,
                "next_action": finding.remediation,
                "action_class": finding.action_class,
                "protected_action": finding.protected_action,
            }
            for finding in sorted(
                (item for item in self.findings if item.status in {"FAILED", "UNPROVEN"}),
                key=lambda item: (severity_rank.get(item.severity, 9), item.id),
            )
        ]
        return {
            "schema": 1,
            "tool": "senior-harness-portable-baseline",
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "target": "repository",
            "target_path_opaque_sha256": identifier_hash(str(self.root)),
            "verdict": verdict,
            "summary": {state: counts.get(state, 0) for state in STATES},
            "planes": plane_states,
            "inventory": self.inventory,
            "findings": [finding.as_dict() for finding in self.findings],
            "commands": self.commands,
            "repair_program": repair,
        }


def write_atomic(path: pathlib.Path, content: str) -> None:
    if is_windows():
        raise OSError(
            "owner-only file ACL output is unavailable on Windows; use stdout"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = pathlib.Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the portable Senior Harness baseline")
    parser.add_argument("target", nargs="?", default=".", help="repository root")
    parser.add_argument("--output", type=pathlib.Path, help="atomically write the report")
    parser.add_argument("--format", choices=("json",), default="json")
    parser.add_argument("--fail-on", choices=("failed", "unproven", "never"), default="failed")
    parser.add_argument("--expected-repository", help="canonical owner/name identity")
    args = parser.parse_args()
    if args.output and is_windows():
        print(
            json.dumps(
                {
                    "error": (
                        "--output is unavailable on Windows because owner-only "
                        "ACL enforcement is not implemented; use stdout with an "
                        "approved secure capture mechanism"
                    )
                }
            ),
            file=sys.stderr,
        )
        return 2
    target = pathlib.Path(args.target)
    if not target.is_dir():
        print(json.dumps({"error": f"target is not a directory: {target}"}), file=sys.stderr)
        return 2
    report = Harness(target, expected_repository=args.expected_repository).execute()
    hash_scope = json.dumps(report, sort_keys=True, separators=(",", ":"))
    report["receipt"] = {
        "location": args.output.name if args.output else "stdout",
        "location_path_sha256": (
            identifier_hash(str(args.output.resolve()))
            if args.output
            else None
        ),
        "content_sha256": hashlib.sha256(hash_scope.encode("utf-8")).hexdigest(),
        "hash_scope": "canonical report before receipt metadata",
    }
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        write_atomic(args.output, rendered)
    else:
        sys.stdout.write(rendered)
    if args.fail_on == "never":
        return 0
    if report["verdict"] == "FAILED":
        return 1
    if args.fail_on == "unproven" and report["verdict"] == "UNPROVEN":
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
