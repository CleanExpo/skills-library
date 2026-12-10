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

  up    creates --dir (it must not exist; its parent must) and starts its OWN database: a
        Docker container (the image CI uses, pinned by digest) published on both loopback
        addresses only, 127.0.0.1 and [::1], at one free port, labelled with a random
        token; if either address cannot be bound, `up` refuses. The marker (token, port, the folder's
        own path) is written BEFORE the container starts; a failed or interrupted `up` goes
        through the same proven teardown as `down`.
  run   checks that the container in --dir is still the one it started (label, running,
        published on 127.0.0.1 and [::1] at the recorded port, and whatever answers on each
        address is that container's database: it returns the token `up` stored in it through
        `docker exec` on the inspected Id), then runs ONE allow-listed migration
        command with DATABASE_URL and DIRECT_URL set to that database, every other
        database variable removed, .env loading pointed at an empty file, and the
        process tree confined by macOS sandbox-exec to outbound connections to that one
        port. Whatever the project's config reads, the only database it can reach is this one.
  url   prints the connection string after the same checks, for the app's own local server.
  down  stops and removes the container this folder's marker names, once it is proven to
        be ours, and nothing else. It never deletes a file or a folder: --dir and the
        marker are left in place for you to remove when you no longer need them.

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
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

# NOTHING THE CALLER CHOOSES RUNS OUTSIDE THE SANDBOX (Codex rounds 1 and 2, RA-8946).
# Docker runs outside sandbox-exec, so every docker argument is fixed here: the image is
# pinned by digest (the pg16 image RestoreAssist's sketch-e2e CI runs, digest observed
# 09/12/2026), there is no --image option, and docker gets a fixed environment, so a
# caller's DOCKER_HOST or PATH cannot pick another daemon or binary. The caller chooses
# only the folder and the command `run` confines.
IMAGE = ("pgvector/pgvector:pg16@sha256:"
         "484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f")
DOCKER_ENV_KEEP = ("HOME", "USER", "LOGNAME", "TMPDIR")
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
MARKER = "throwaway-db.json"
EMPTY_ENV = "empty.env"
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
    # Fixed install locations only, never the caller's PATH: docker runs outside the sandbox.
    for candidate in ("/Applications/Docker.app/Contents/Resources/bin/docker", "/usr/local/bin/docker",
                      "/opt/homebrew/bin/docker"):
        if os.access(candidate, os.X_OK):
            return candidate
    raise Refused("Docker is not installed or not on PATH; the throwaway database runs in a container")


def _require_sandbox() -> None:
    if sys.platform != "darwin" or not os.access(SANDBOX_EXEC, os.X_OK):
        raise Refused("this machine has no sandbox-exec, so a migration cannot be confined to the "
                      "throwaway database; refusing rather than trusting the command text")


def _free_port() -> int:
    """A port free on BOTH loopbacks: the container must hold it on 127.0.0.1 and [::1]."""
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        try:
            with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe6:
                probe6.bind(("::1", port))
        except OSError:
            continue
        return port
    raise Refused("no port is free on both 127.0.0.1 and [::1]")


def _sh(args: list[str], **kw) -> subprocess.CompletedProcess:
    """Run docker with a fixed environment: the caller's variables cannot steer it."""
    env = {k: os.environ[k] for k in DOCKER_ENV_KEEP if k in os.environ}
    env["PATH"] = f"{os.path.dirname(args[0])}:{SYSTEM_PATH}"
    return subprocess.run(args, text=True, capture_output=True, env=env, **kw)


# CLEANUP REMOVES ONE THING: OUR OWN CONTAINER (Codex rounds 1 to 4, RA-8946; Phill's
# ruling 09/12/2026). Every earlier finding against cleanup was a file deletion that could
# not be fully proven safe (the last was a swap between the ownership read and the
# delete). So the launcher deletes no file and no folder at all: _teardown removes only
# the container, after _container_state proves it carries our token, and the folder is
# left for the user. Nothing in this file deletes a file or a folder.
def _container_state(docker: str, name: str) -> dict | None:
    """The container's inspect record, or None only when docker says it does not exist.

    Any other failure (the daemon is down, a timeout, unreadable output) proves nothing,
    so it is Refused rather than read as "gone".
    """
    seen = _sh([docker, "inspect", name])
    if seen.returncode == 0:
        try:
            return json.loads(seen.stdout)[0]
        except (ValueError, IndexError, KeyError) as exc:
            raise Refused(f"docker inspect {name} gave unreadable output; nothing removed") from exc
    if re.search(r"\bno such (?:object|container)\b", seen.stderr + seen.stdout, re.I):
        return None
    raise Refused(f"docker could not be asked about {name}; nothing removed ({seen.stderr.strip()[:200]})")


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
    # A marker copied into another folder must not act on the original's container.
    if data.get("folder") != str(folder):
        raise Refused(f"{path} was written for {data.get('folder')!r}, not this folder")
    return data


LOOPBACKS = ("127.0.0.1", "::1")


def verify(folder: Path) -> dict:
    """The marker, once the container it names is proven to be ours and loopback-only.

    The container must hold the walk port on BOTH loopbacks (Codex final round, RA-8946):
    the sandbox rule names localhost:<port>, which covers 127.0.0.1 and [::1], so while
    the container holds both, no other server can listen at either address. Returns the
    marker plus "cid", the Id from this same inspect record.
    """
    data = _marker(folder)
    info = _container_state(_docker(), data["container"])
    if info is None:
        raise Refused(f"container {data['container']} does not exist; run `up` with a new folder")
    if (info.get("Config", {}).get("Labels") or {}).get(LABEL) != data["token"]:
        raise Refused("the container's label does not match the token in the marker")
    if not info.get("State", {}).get("Running"):
        raise Refused("the throwaway database container is not running")
    cid = info.get("Id")
    if not (isinstance(cid, str) and re.fullmatch(r"[0-9a-f]{64}", cid)):
        raise Refused(f"docker inspect {data['container']} gave no container Id")
    bindings = (info.get("NetworkSettings", {}).get("Ports") or {}).get("5432/tcp") or []
    want = [{"HostIp": host, "HostPort": str(data["port"])} for host in LOOPBACKS]
    if sorted(bindings, key=json.dumps) != sorted(want, key=json.dumps):
        raise Refused(f"the container is not published on 127.0.0.1 and [::1] at {data['port']} "
                      f"only: {bindings}")
    return dict(data, cid=cid)


# WHO ANSWERS IS PROVEN, NOT ASSUMED (Codex final round, RA-8946). Before `run` and `url`,
# each loopback address at the walk port is asked, over the Postgres protocol, for the
# token `up` stored in the database through `docker exec` on the inspected Id. Only that
# container's database can return it; a foreign server, a non-database listener or no
# answer at all is Refused, and the migration does not start.
def _pg_message(sock: socket.socket) -> tuple[bytes, bytes]:
    def exactly(n: int) -> bytes:
        got = b""
        while len(got) < n:
            chunk = sock.recv(n - len(got))
            if not chunk:
                raise Refused("the server closed the connection")
            got += chunk
        return got
    head = exactly(5)
    size = struct.unpack("!I", head[1:])[0]
    if not 4 <= size <= 1 << 20:
        raise Refused("the server sent a malformed message")
    return head[:1], exactly(size - 4)


def _token_at(host: str, port: int) -> str | None:
    """The walk token the database at host:port returns, using the walk login."""
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.settimeout(5)
        body = struct.pack("!I", 196608) + f"user\0{USER}\0database\0{DBNAME}\0\0".encode()
        sock.sendall(struct.pack("!I", len(body) + 4) + body)
        while True:
            kind, payload = _pg_message(sock)
            if kind == b"R":
                code = struct.unpack("!I", payload[:4])[0]
                if code == 3:            # cleartext password: what `up` configures
                    secret = PASSWORD.encode() + b"\0"
                    sock.sendall(b"p" + struct.pack("!I", len(secret) + 4) + secret)
                elif code != 0:
                    raise Refused(f"{host}:{port} asked for an authentication `up` never sets ({code})")
            elif kind == b"E":
                raise Refused(f"{host}:{port} refused the walk login")
            elif kind == b"Z":
                break
        query = b"SELECT current_setting('walk.token', true)\0"
        sock.sendall(b"Q" + struct.pack("!I", len(query) + 4) + query)
        value = None
        while True:
            kind, payload = _pg_message(sock)
            if kind == b"D" and struct.unpack("!H", payload[:2])[0] == 1:
                size = struct.unpack("!i", payload[2:6])[0]
                value = payload[6:6 + size].decode() if size >= 0 else None
            elif kind == b"E":
                raise Refused(f"{host}:{port} could not answer the token query")
            elif kind == b"Z":
                break
        sock.sendall(b"X" + struct.pack("!I", 4))
        return value


def prove_listeners(data: dict) -> None:
    """Refused unless the database answering on BOTH loopbacks returns our token."""
    for host in LOOPBACKS:
        try:
            token = _token_at(host, data["port"])
        except (OSError, ValueError, struct.error) as exc:
            raise Refused(f"[{host}]:{data['port']} did not answer as the walk database ({exc})") from exc
        if token != data["token"]:
            raise Refused(f"something other than the walk container answers on [{host}]:{data['port']}")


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
    empty = folder / EMPTY_ENV
    # `up` made it empty; never overwrite or trust a file that is no longer that.
    if not empty.is_file() or empty.is_symlink() or empty.read_bytes() != b"":
        raise Refused(f"{empty} is not the empty file `up` wrote; run `up` in a new folder")
    env.update(DATABASE_URL=url, DIRECT_URL=url, DOTENV_CONFIG_PATH=str(empty),
               CHECKPOINT_DISABLE="1", PRISMA_HIDE_UPDATE_MESSAGE="1")
    return env


def sandbox_profile(port: int) -> str:
    return ("(version 1)(allow default)(deny network-outbound)"
            f'(allow network-outbound (remote ip "localhost:{port}"))')


def _write_new(path: Path, text: str) -> None:
    """Create path; never overwrite, never follow a link. Nothing here ever deletes it."""
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as out:
        out.write(text)


def _marker_text(folder: Path, name: str, token: str, port: int) -> str:
    """The marker's exact bytes: the container it names, its token, port and folder."""
    return json.dumps({"container": name, "token": token, "port": port, "image": IMAGE,
                       "folder": str(folder)}, indent=2) + "\n"


def cmd_up(folder: Path) -> int:
    _require_sandbox()
    docker = _docker()
    if folder.exists() or folder.is_symlink():
        raise Refused(f"{folder} already exists; give a new folder, which `up` creates")
    if not folder.parent.is_dir():
        raise Refused(f"{folder.parent} does not exist; `up` creates only the last folder")
    folder.mkdir(mode=0o700)
    token = secrets.token_hex(16)
    data = {"container": f"{LABEL}-{token[:12]}", "token": token, "port": _free_port()}
    # The marker is written BEFORE the container exists, so there is never a container
    # nothing records. Any failure or interrupt after this point goes through _teardown,
    # the same container-only removal `down` uses; the folder and its files stay.
    try:
        _write_new(folder / MARKER, _marker_text(folder, data["container"], token, data["port"]))
        _write_new(folder / EMPTY_ENV, "")
    except BaseException:
        _teardown(folder, data, docker, container_started=False)
        raise
    name = data["container"]
    try:
        started = _sh([docker, "run", "-d", "--name", name, "--label", f"{LABEL}={token}",
                       "-e", f"POSTGRES_USER={USER}", "-e", f"POSTGRES_PASSWORD={PASSWORD}",
                       "-e", f"POSTGRES_DB={DBNAME}", "-e", "POSTGRES_HOST_AUTH_METHOD=password",
                       "-p", f"127.0.0.1:{data['port']}:5432", "-p", f"[::1]:{data['port']}:5432", IMAGE])
        if started.returncode != 0:
            # Includes a port that cannot be bound on either loopback: refuse rather than
            # start a database that holds only one of them.
            raise Refused(f"docker run failed: {started.stderr.strip()[:400]}")
        for _ in range(90):
            ready = _sh([docker, "exec", name, "pg_isready", "-U", USER, "-d", DBNAME, "-h", "127.0.0.1"])
            if ready.returncode == 0:
                break
            time.sleep(1)
        else:
            raise Refused("the database did not become ready within 90 seconds")
        checked = verify(folder)   # inside: a container that fails its check is torn down too
        # The token goes into the database through the inspected Id, never the name, so
        # only this container's database can return it to prove_listeners.
        stored = _sh([docker, "exec", checked["cid"], "psql", "-U", USER, "-d", DBNAME, "-v",
                      "ON_ERROR_STOP=1", "-c", f"ALTER DATABASE {DBNAME} SET walk.token = '{token}'"])
        if stored.returncode != 0:
            raise Refused(f"could not store the walk token: {stored.stderr.strip()[:300]}")
        prove_listeners(checked)
    except BaseException:
        try:
            _teardown(folder, data, docker)
        except Refused as why:
            print(f"throwaway_db: could not prove {name} is gone; run `down` on {folder} "
                  f"({why})", file=sys.stderr)
        raise
    print(dsn(checked))
    return 0


def cmd_run(folder: Path, argv: list[str]) -> int:
    _require_sandbox()
    command = allowed_command(argv)
    data = verify(folder)
    prove_listeners(data)
    full = [SANDBOX_EXEC, "-p", sandbox_profile(data["port"]), *command]
    return subprocess.run(full, env=child_env(folder, dsn(data))).returncode


def cmd_url(folder: Path) -> int:
    data = verify(folder)
    prove_listeners(data)
    print(dsn(data))
    return 0


def cmd_down(folder: Path) -> int:
    """Stop and remove the container this folder's marker names; delete nothing else.

    The container must carry the marker's token before it is removed, and docker itself
    must then report it absent (_container_state); any doubt is Refused. The folder, the
    marker and every other file are left in place: removing them is the user's step.
    """
    _teardown(folder, _marker(folder), _docker())
    return 0


def _teardown(folder: Path, data: dict, docker: str, container_started: bool = True) -> None:
    """The one removal path, for `down` and for a failed `up`: the container only.

    Refused on any doubt. Never deletes a file or a folder (Phill's ruling, 09/12/2026).
    The container is removed by the Id from the same inspect record whose label was
    checked, never by name: a container renamed into our name after the check is not the
    one removed, and "gone" is then proven for that same Id.
    """
    info = _container_state(docker, data["container"]) if container_started else None
    if info is not None:
        if (info.get("Config", {}).get("Labels") or {}).get(LABEL) != data["token"]:
            raise Refused("the container's label does not match the token in the marker; nothing removed")
        cid = info.get("Id")
        if not (isinstance(cid, str) and re.fullmatch(r"[0-9a-f]{64}", cid)):
            raise Refused(f"docker inspect {data['container']} gave no container Id; nothing removed")
        removed = _sh([docker, "rm", "-f", "-v", cid])
        if _container_state(docker, cid) is not None:
            raise Refused(f"docker did not remove {data['container']} ({cid[:12]}); run `down` again "
                          f"({removed.stderr.strip()[:200]})")
    print(f"throwaway_db: no walk database container is left for {folder}; the folder is left "
          f"in place, remove it yourself when you no longer need it", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    rest: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, rest = argv[:cut], argv[cut + 1:]
    # No abbreviations and no option but --dir: nothing else the caller types reaches docker.
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], allow_abbrev=False,
        epilog="up creates a new --dir and starts the walk database; run migrates it; url prints "
               "its address; down stops and removes only the walk database container. Nothing "
               "deletes a file or a folder: --dir is left in place for you to remove.")
    parser.add_argument("action", choices=("up", "run", "url", "down"))
    parser.add_argument("--dir", required=True, type=Path)
    args = parser.parse_args(argv)
    folder = args.dir.expanduser().resolve()
    try:
        if args.action == "up":
            return cmd_up(folder)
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
