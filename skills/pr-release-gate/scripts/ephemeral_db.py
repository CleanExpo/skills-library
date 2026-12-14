#!/usr/bin/env python3
"""ephemeral_db.py - a throwaway Postgres container for one visual-check run (UNI-3506).

Usage:
  ephemeral_db.py --repo PATH [--resolve-applied MIGRATION ...] [--after-migrate CMD ...]
                  [--record FILE] [--image IMAGE] [--ready-timeout S] -- COMMAND [ARGS...]

What it does, in order:
  1. starts its OWN container (default image: RestoreAssist CI's digest-pinned
     pgvector/pgvector 0.8.6-pg16), published on 127.0.0.1 only, on a port Docker
     picks, with a unique name `vh-ephemeral-db-<pid>-<hex>` and a password generated
     for this run (passed to docker through the environment, never on its command line);
  2. waits until the real server answers on TCP inside the container;
  3. in --repo, runs `npx --no-install prisma migrate resolve --applied M` for each
     --resolve-applied M, then `npx --no-install prisma migrate deploy`, then each
     --after-migrate command (split with shlex, run in --repo);
  4. runs COMMAND (in the current directory) - typically a script that starts the app
     and runs visual_handoff.py - and returns its exit code;
  5. ALWAYS removes the container (`docker rm -f -v`) and confirms it is gone: on
     success, on any failure, on Ctrl-C, SIGTERM and SIGHUP. A container still present
     after removal is a failure (exit 4).

Every database step and COMMAND get an environment with every inherited database
variable dropped (DATABASE_URL, DIRECT_URL, SHADOW_DATABASE_URL, POSTGRES_*, PG*,
*_DB_URL ...) and DATABASE_URL = DIRECT_URL = this container. Before each step the
target is re-checked: host 127.0.0.1/localhost, port equal to the one Docker allocated
(never 5432), the port still published by THIS container id, and the container name
still resolving to that id. Anything else raises ForeignTarget and nothing runs.

A process killed with SIGKILL cannot clean up; the container carries the label
`skills-library.visual-handoff=ephemeral-db` and `--rm`, so
`docker ps -a --filter label=skills-library.visual-handoff=ephemeral-db` lists leftovers.

Exit codes: COMMAND's code on success; 2 setup/Docker failure; 3 refused target or a
database step failed; 4 container not removed; 130/143 interrupted. Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shlex
import signal
import subprocess
import sys
import time
from urllib.parse import urlsplit

# RestoreAssist .github/workflows/pr-checks.yml and sketch-e2e.yml: 0.8.6-pg16.
IMAGE = "pgvector/pgvector@sha256:ccc6e83d6e35e931dc7c5def2022729d5a6c370318d099181995567ff1fb4d6b"
LABEL = "skills-library.visual-handoff=ephemeral-db"
DB_USER = DB_NAME = "vh"
SHARED_PORT = 5432
LOCAL_HOSTS = ("127.0.0.1", "localhost")
# Inherited variables that can point a tool at a database. Dropped before ours are set.
_DB_VAR = re.compile(r"(?:DATABASE_URL|DIRECT_URL|DB_URL|_DSN)$|^(?:PG[A-Z]+|POSTGRES_\w+)$")


class ForeignTarget(Exception):
    """The database URL is not the container this run created."""


class Terminated(Exception):
    def __init__(self, signum):
        super().__init__(f"signal {signum}")
        self.signum = signum


def _on_signal(signum, _frame):
    raise Terminated(signum)


def _docker_subprocess(argv, env=None):
    return subprocess.run(argv, capture_output=True, text=True, env=env, timeout=600)


def _proc_subprocess(argv, cwd=None, env=None):
    """Run a step; on interruption stop the child before cleanup removes its database."""
    p = subprocess.Popen(argv, cwd=cwd, env=env)
    try:
        return p.wait()
    except BaseException:
        p.terminate()
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        raise


class Docker:
    def __init__(self, run):
        self.run = run
        self.name = None  # set by start(); container_id() resolves the NAME, not the id

    def _out(self, *args, env=None):
        r = self.run(["docker", *args], env=env)
        if r.returncode != 0:
            raise RuntimeError(f"docker {args[0]} exited {r.returncode}: {(r.stderr or '').strip()[:300]}")
        return (r.stdout or "").strip()

    def available(self):
        return self.run(["docker", "version", "--format", "{{.Server.Version}}"]).returncode == 0

    def start(self, name, image, password):
        env = dict(os.environ, POSTGRES_PASSWORD=password)
        self.name = name
        return self._out("run", "-d", "--rm", "--name", name, "--label", LABEL,
                         "--label", f"skills-library.visual-handoff.owner-pid={os.getpid()}",
                         "-e", f"POSTGRES_USER={DB_USER}", "-e", f"POSTGRES_DB={DB_NAME}",
                         "-e", "POSTGRES_PASSWORD", "-p", f"127.0.0.1::{SHARED_PORT}",
                         image, env=env).splitlines()[-1].strip()

    def published(self, cid):
        """(host, port) Docker publishes for the container's 5432, or raises."""
        line = self._out("port", cid, f"{SHARED_PORT}/tcp").splitlines()[0].strip()
        host, _, port = line.rpartition(":")
        return host.strip("[]"), int(port)

    def container_id(self, cid):
        """The id this run's container NAME resolves to now (the id itself before start())."""
        return self._out("inspect", "-f", "{{.Id}}", self.name or cid)

    def ready(self, cid):
        return self.run(["docker", "exec", cid, "pg_isready", "-h", "127.0.0.1", "-p", str(SHARED_PORT),
                         "-U", DB_USER, "-d", DB_NAME]).returncode == 0

    def remove(self, name):
        """Remove by NAME (works even when `run` never printed an id); True when gone."""
        self.run(["docker", "rm", "-f", "-v", name])
        left = self.run(["docker", "ps", "-a", "-q", "--filter", f"name=^{name}$"])
        return left.returncode == 0 and not (left.stdout or "").strip()


def assert_own_target(url, docker, cid, port):
    """Raise ForeignTarget unless `url` is this run's container, re-read from Docker now."""
    try:
        u = urlsplit(url)
        host, uport = u.hostname, u.port
    except ValueError as e:
        raise ForeignTarget(f"unparseable database URL ({e})") from None
    if u.scheme not in ("postgres", "postgresql"):
        raise ForeignTarget(f"not a postgres URL: scheme {u.scheme!r}")
    if host not in LOCAL_HOSTS:
        raise ForeignTarget(f"host {host!r} is not 127.0.0.1/localhost")
    if uport != port or port == SHARED_PORT:
        raise ForeignTarget(f"port {uport} is not this container's port {port} (5432 is never ours)")
    try:
        phost, pport = docker.published(cid)
        live_id = docker.container_id(cid)
    except (RuntimeError, ValueError, IndexError) as e:
        raise ForeignTarget(f"cannot confirm the container from Docker: {e}") from None
    if phost != "127.0.0.1" or pport != port:
        raise ForeignTarget(f"container {cid[:12]} now publishes {phost}:{pport}, not 127.0.0.1:{port}")
    if live_id != cid:
        raise ForeignTarget(f"container id {live_id[:12]} is not this run's {cid[:12]}")


def db_env(base, url, name):
    env = {k: v for k, v in base.items() if not _DB_VAR.search(k)}
    env.update(DATABASE_URL=url, DIRECT_URL=url, EPHEMERAL_DB_CONTAINER=name)
    return env


def run_db_step(argv, cwd, env, docker, cid, port, proc_run):
    """The one choke point every step goes through: re-check both URLs, then run."""
    for key in ("DATABASE_URL", "DIRECT_URL"):
        assert_own_target(env.get(key, ""), docker, cid, port)
    return proc_run(argv, cwd=cwd, env=env)


def _record(path, data):
    if path:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)


def main(argv=None, docker_run=None, proc_run=None, sleep=time.sleep, now=time.monotonic):
    a = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    a.add_argument("--repo", required=True, help="repository whose prisma migrations are applied")
    a.add_argument("--resolve-applied", action="append", default=[], metavar="MIGRATION")
    a.add_argument("--after-migrate", action="append", default=[], metavar="CMD")
    a.add_argument("--image", default=IMAGE)
    a.add_argument("--ready-timeout", type=float, default=120)
    a.add_argument("--record", help="write the container name/id/port here (JSON)")
    a.add_argument("command", nargs=argparse.REMAINDER)
    o = a.parse_args(argv)
    cmd = o.command[1:] if o.command[:1] == ["--"] else o.command
    if not cmd:
        a.error("a COMMAND after -- is required")

    docker = Docker(docker_run or _docker_subprocess)
    proc_run = proc_run or _proc_subprocess
    if not docker.available():
        print("ephemeral-db: Docker is not available; nothing started", file=sys.stderr)
        return 2

    name = f"vh-ephemeral-db-{os.getpid()}-{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(24)
    info = {"container": name, "image": o.image, "label": LABEL, "id": None, "port": None,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "removed": None}
    print(f"ephemeral-db: container {name}", file=sys.stderr)
    old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}
    for s in old:
        signal.signal(s, _on_signal)
    rc = 2
    try:
        try:
            cid = docker.start(name, o.image, password)
            phost, port = docker.published(cid)
        except (RuntimeError, ValueError, IndexError) as e:
            print(f"ephemeral-db: could not start the container: {e}", file=sys.stderr)
            return 2
        info.update(id=cid, port=port)
        _record(o.record, info)
        if phost != "127.0.0.1" or port == SHARED_PORT:
            print(f"ephemeral-db: REFUSED - Docker published {phost}:{port}", file=sys.stderr)
            rc = 3
            return rc
        deadline = now() + o.ready_timeout
        while not docker.ready(cid):
            if now() >= deadline:
                print(f"ephemeral-db: not ready after {o.ready_timeout:g}s", file=sys.stderr)
                return 2
            sleep(1)
        url = f"postgresql://{DB_USER}:{password}@127.0.0.1:{port}/{DB_NAME}"
        env = db_env(dict(os.environ), url, name)
        npx = ["npx", "--no-install", "prisma", "migrate"]
        steps = [npx + ["resolve", "--applied", m] for m in o.resolve_applied]
        steps += [npx + ["deploy"]] + [shlex.split(c) for c in o.after_migrate]
        for step in steps:
            code = run_db_step(step, o.repo, env, docker, cid, port, proc_run)
            if code != 0:
                print(f"ephemeral-db: step failed ({code}): {' '.join(step)}", file=sys.stderr)
                rc = 3
                return rc
        print(f"ephemeral-db: migrated; running command against 127.0.0.1:{port}", file=sys.stderr)
        rc = run_db_step(cmd, None, env, docker, cid, port, proc_run)
        return rc
    except ForeignTarget as e:
        print(f"ephemeral-db: REFUSED - {e}", file=sys.stderr)
        rc = 3
        return rc
    except KeyboardInterrupt:
        rc = 130
        return rc
    except Terminated as e:
        rc = 128 + int(e.signum)
        return rc
    finally:
        gone = docker.remove(name)
        info["removed"] = gone
        _record(o.record, info)
        for s, h in old.items():
            signal.signal(s, h)
        if not gone:
            print(f"ephemeral-db: CONTAINER NOT REMOVED: {name} - run `docker rm -f -v {name}`", file=sys.stderr)
            # A finally-block return overrides the pending return value on purpose:
            # a leftover database is a failure whatever the command did.
            return 4  # noqa: B012
        print(f"ephemeral-db: removed {name}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
