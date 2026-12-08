#!/usr/bin/env python3
"""A throwaway local Postgres for walks and tests, and the one sanctioned way to migrate it.

RA-8946 (09/12/2026). The Supabase write gate refuses every migration command, because
the gate cannot tell from the text where a migration will land. RestoreAssist shows why:
its prisma.config.ts prefers DIRECT_URL, loaded from .env, over DATABASE_URL, so

    DATABASE_URL=postgresql://u@127.0.0.1:5432/x npx prisma migrate deploy

names a loopback database and migrates whatever DIRECT_URL in .env points at. A loopback
address does not prove a throwaway database either: Supabase local and ssh tunnels also
listen on 127.0.0.1.

So this launcher does not trust what a command says. It enforces where it can go:

  up    starts its OWN database: a Docker container (the image CI uses) published on
        127.0.0.1 only, on a free port, labelled with a random token kept in --dir.
  run   checks that the container in --dir is still the one it started (label, running,
        published on 127.0.0.1 at the recorded port), then runs ONE allow-listed migration
        command with DATABASE_URL and DIRECT_URL set to that database, every other
        database variable removed, .env loading pointed at an empty file, and the
        process tree confined by macOS sandbox-exec to outbound connections to that one
        port. Whatever the project's config reads, the only database it can reach is this one.
  url   prints the connection string, for the app's own local server.
  down  removes the container and --dir.

The gate permits `<absolute python3> -I -S <this file> ...` only at this exact installed path, next to the
gate itself; a copy elsewhere is judged like any other script. Without sandbox-exec
(Linux, Windows) or Docker, it refuses: there is no confinement to rely on.

Usage:
  /opt/homebrew/bin/python3 -I -S ~/.claude/skills/supabase-write-gate/scripts/throwaway_db.py up --dir <new folder>
  /opt/homebrew/bin/python3 -I -S ~/.claude/skills/supabase-write-gate/scripts/throwaway_db.py run --dir <folder> -- npx --no-install prisma migrate deploy
  /opt/homebrew/bin/python3 -I -S ~/.claude/skills/supabase-write-gate/scripts/throwaway_db.py url --dir <folder>
  /opt/homebrew/bin/python3 -I -S ~/.claude/skills/supabase-write-gate/scripts/throwaway_db.py down --dir <folder>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_IMAGE = "pgvector/pgvector:pg16"  # the image RestoreAssist's sketch-e2e CI runs
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
MARKER = "throwaway-db.json"
LABEL = "throwaway-walk-db"
USER = PASSWORD = DBNAME = "walk"

# The commands `run` will start. Positive proof: anything else is refused, including
# `migrate reset` without --skip-seed (a seed script plants data the walk must not have).
ALLOWED = {
    ("migrate", "deploy"), ("migrate", "status"), ("migrate", "resolve"),
    ("migrate", "reset"), ("db", "push"),
}
# A flag that could name another target. The sandbox would stop the connection anyway;
# refusing it keeps the command honest about where it writes.
TARGET_FLAGS = re.compile(r"\A--(?:url|schema-url|datasource|config|from-url|to-url|shadow-database-url)\b")
# Variables that can carry a database location into the child. Removed, then the two
# Prisma reads are set to this database.
DB_ENV_NAME = re.compile(r"(?:DATABASE|DIRECT_URL|POSTGRES|SUPABASE|_DB_|_DB\Z|\ADB_|\APG)", re.I)
DB_ENV_VALUE = re.compile(r"postgres(?:ql)?://", re.I)


class Refused(Exception):
    """A precondition failed; nothing was started."""


def _docker() -> str:
    for candidate in (shutil.which("docker"), "/usr/local/bin/docker", "/opt/homebrew/bin/docker",
                      "/Applications/Docker.app/Contents/Resources/bin/docker"):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    raise Refused("Docker is not installed or not on PATH; the throwaway database runs in a container")


def _require_sandbox() -> None:
    if sys.platform != "darwin" or not os.access(SANDBOX_EXEC, os.X_OK):
        raise Refused("this machine has no sandbox-exec, so a migration cannot be confined to the "
                      "throwaway database; refusing rather than trusting the command text")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _sh(args: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, text=True, capture_output=True, **kw)


def _marker(folder: Path) -> dict:
    path = folder / MARKER
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise Refused(f"{path} is missing or unreadable; `up` writes it") from exc
    if not (isinstance(data, dict) and isinstance(data.get("port"), int)
            and re.fullmatch(r"[0-9a-f]{32}", str(data.get("token", "")))
            and data.get("container") == f"{LABEL}-{str(data.get('token'))[:12]}"):
        raise Refused(f"{path} is not a marker this launcher wrote")
    return data


def verify(folder: Path) -> dict:
    """The marker, once the container it names is proven to be ours and loopback-only."""
    data = _marker(folder)
    got = _sh([_docker(), "inspect", data["container"]])
    if got.returncode != 0:
        raise Refused(f"container {data['container']} does not exist; run `up` again")
    info = json.loads(got.stdout)[0]
    if (info.get("Config", {}).get("Labels") or {}).get(LABEL) != data["token"]:
        raise Refused("the container's label does not match the token in the marker")
    if not info.get("State", {}).get("Running"):
        raise Refused("the throwaway database container is not running")
    bindings = (info.get("NetworkSettings", {}).get("Ports") or {}).get("5432/tcp") or []
    if bindings != [{"HostIp": "127.0.0.1", "HostPort": str(data["port"])}]:
        raise Refused(f"the container is not published on 127.0.0.1:{data['port']} only: {bindings}")
    return data


def dsn(data: dict) -> str:
    return f"postgresql://{USER}:{PASSWORD}@127.0.0.1:{data['port']}/{DBNAME}"


def allowed_command(argv: list[str]) -> list[str]:
    """The command, if it is one `run` may start; Refused otherwise."""
    words = list(argv)
    if words[:1] == ["npx"]:
        words = words[1:]
        while words[:1] and words[0] in ("--no-install", "--no", "--offline"):
            words = words[1:]
    if not words or not (words[0] == "prisma" or words[0].endswith("/node_modules/.bin/prisma")):
        raise Refused("only `npx --no-install prisma <migrate deploy|status|resolve|reset|db push>` may run")
    if tuple(words[1:3]) not in ALLOWED:
        raise Refused(f"`prisma {' '.join(words[1:3])}` is not on the allow-list")
    for word in words[3:]:
        if TARGET_FLAGS.match(word) or DB_ENV_VALUE.search(word):
            raise Refused(f"`{word}` names a target; the throwaway database is the only target")
    if tuple(words[1:3]) == ("migrate", "reset") and "--skip-seed" not in words:
        raise Refused("`migrate reset` must carry --skip-seed: a seed plants data")
    return argv


def child_env(folder: Path, url: str) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not DB_ENV_NAME.search(k) and not DB_ENV_VALUE.search(v)}
    empty = folder / "empty.env"
    empty.write_text("")
    env.update(DATABASE_URL=url, DIRECT_URL=url, DOTENV_CONFIG_PATH=str(empty),
               CHECKPOINT_DISABLE="1", PRISMA_HIDE_UPDATE_MESSAGE="1")
    return env


def sandbox_profile(port: int) -> str:
    return ("(version 1)(allow default)(deny network-outbound)"
            f'(allow network-outbound (remote ip "localhost:{port}"))')


def cmd_up(folder: Path, image: str) -> int:
    _require_sandbox()
    docker = _docker()
    if folder.exists() and any(folder.iterdir()):
        raise Refused(f"{folder} exists and is not empty; give a new folder")
    token = secrets.token_hex(16)
    name = f"{LABEL}-{token[:12]}"
    port = _free_port()
    started = _sh([docker, "run", "-d", "--name", name, "--label", f"{LABEL}={token}",
                   "-e", f"POSTGRES_USER={USER}", "-e", f"POSTGRES_PASSWORD={PASSWORD}",
                   "-e", f"POSTGRES_DB={DBNAME}", "-p", f"127.0.0.1:{port}:5432", image])
    if started.returncode != 0:
        raise Refused(f"docker run failed: {started.stderr.strip()[:400]}")
    for _ in range(90):
        ready = _sh([docker, "exec", name, "pg_isready", "-U", USER, "-d", DBNAME, "-h", "127.0.0.1"])
        if ready.returncode == 0:
            break
        time.sleep(1)
    else:
        _sh([docker, "rm", "-f", "-v", name])
        raise Refused("the database did not become ready within 90 seconds")
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / MARKER
    marker.write_text(json.dumps({"container": name, "token": token, "port": port,
                                  "image": image}, indent=2) + "\n")
    marker.chmod(0o600)
    data = verify(folder)
    print(dsn(data))
    return 0


def cmd_run(folder: Path, argv: list[str]) -> int:
    _require_sandbox()
    command = allowed_command(argv)
    data = verify(folder)
    full = [SANDBOX_EXEC, "-p", sandbox_profile(data["port"]), *command]
    return subprocess.run(full, env=child_env(folder, dsn(data))).returncode


def cmd_url(folder: Path) -> int:
    print(dsn(verify(folder)))
    return 0


def cmd_down(folder: Path) -> int:
    """Remove the container this folder's marker names, then only the launcher's own files.

    Ownership is proven before anything is removed (the container carries the marker's
    token), the container is confirmed gone before the marker goes (the marker is the only
    handle to a container left running), and the folder is removed only once it is empty:
    a caller's other files are never deleted (Codex discovery round 1, RA-8946).
    """
    data = _marker(folder)
    docker = _docker()
    seen = _sh([docker, "inspect", data["container"]])
    if seen.returncode == 0:
        info = json.loads(seen.stdout)[0]
        if (info.get("Config", {}).get("Labels") or {}).get(LABEL) != data["token"]:
            raise Refused("the container's label does not match the token in the marker; nothing removed")
        removed = _sh([docker, "rm", "-f", "-v", data["container"]])
        if removed.returncode != 0 or _sh([docker, "inspect", data["container"]]).returncode == 0:
            raise Refused(f"docker could not remove {data['container']}; the marker is kept so `down` "
                          f"can be run again ({removed.stderr.strip()[:200]})")
    elif "no such" not in (seen.stderr + seen.stdout).lower():
        raise Refused(f"docker could not be asked about {data['container']}; nothing removed "
                      f"({seen.stderr.strip()[:200]})")
    for name in (MARKER, "empty.env"):
        (folder / name).unlink(missing_ok=True)
    try:
        folder.rmdir()
    except OSError:
        print(f"throwaway_db: {folder} still holds other files; left in place", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    rest: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, rest = argv[:cut], argv[cut + 1:]
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("up", "run", "url", "down"))
    parser.add_argument("--dir", required=True, type=Path)
    parser.add_argument("--image", default=DEFAULT_IMAGE)
    args = parser.parse_args(argv)
    folder = args.dir.expanduser().resolve()
    try:
        if args.action == "up":
            return cmd_up(folder, args.image)
        if args.action == "run":
            if not rest:
                raise Refused("give the command after `--`")
            return cmd_run(folder, rest)
        if args.action == "url":
            return cmd_url(folder)
        return cmd_down(folder)
    except Refused as why:
        print(f"throwaway_db: refused: {why}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
