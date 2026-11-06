#!/usr/bin/env python3
"""Toolchain parity: does THIS machine carry every version manifest.json requires?

Report only by default. Exit 0 = every item PASS; 1 = DRIFT or MISSING; 2 = cannot tell (UNPROVEN).
A tool that cannot be run is MISSING, never PASS. `--apply` installs only free, reversible,
user-level items (nvm/uv versions, uv tools, corepack, docker pulls) and then re-checks.
Runs on Python 3.9+ (the MacBook's system python) on macOS and Windows. Stdlib only.
"""
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WIN = platform.system() == "Windows"
HOME = Path.home()
EXTRA_PATH = [HOME / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]


def run(cmd, timeout=60):
    """(rc, first line of output). rc 127 when the program does not exist."""
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(p) for p in EXTRA_PATH] + [env.get("PATH", "")])
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env,
                           shell=isinstance(cmd, str) or WIN)
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except OSError as e:
        # Windows Store app aliases raise WinError 448 over ssh: present but not runnable here.
        return 126, f"cannot run: {e.strerror or e}"
    out = (p.stdout or p.stderr or "").strip().splitlines()
    return p.returncode, (out[0] if out else "")


def ver(text):
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    return tuple(int(x or 0) for x in m.groups()) if m else None


def nvm_versions():
    if WIN:
        rc, _ = run(["nvm", "list"])
        if rc == 127:
            return None
        p = subprocess.run(["nvm", "list"], capture_output=True, text=True)
        return sorted(set(re.findall(r"(\d+\.\d+\.\d+)", p.stdout)))
    d = Path(os.environ.get("NVM_DIR", HOME / ".nvm")) / "versions" / "node"
    return sorted(x.name.lstrip("v") for x in d.iterdir()) if d.is_dir() else None


def uv_pythons():
    rc, _ = run(["uv", "--version"])
    if rc != 0:
        return None
    p = subprocess.run(["uv", "python", "list", "--only-installed"], capture_output=True, text=True,
                       env=dict(os.environ, PATH=os.pathsep.join([str(x) for x in EXTRA_PATH] + [os.environ.get("PATH", "")])))
    return sorted(set(re.findall(r"cpython-(\d+\.\d+)", p.stdout)))


def checks(m):
    rows = []  # (item, status, detail, fix)
    have = nvm_versions()
    for v in m["node"]["versions"]:
        fix = f"nvm install {v}"
        if have is None:
            rows.append((f"node {v}", "MISSING", "nvm not installed", "install nvm"))
        else:
            rows.append((f"node {v}", "PASS" if v in have else "MISSING", "nvm has " + (" ".join(have) or "none"), fix))
    rc, out = run(["node", "-v"])
    default = ver(out)
    bad = default and str(default[0]) in m["node"]["forbidden_default_majors"]
    rows.append(("default node", "DRIFT" if bad else ("PASS" if default else "MISSING"),
                 (out or "no node on PATH") + (" - " + m["node"]["forbidden_reason"] if bad else ""),
                 "nvm alias default 22.22.3 and put nvm ahead of Homebrew node on PATH"))
    rc, out = run(["corepack", "-v"])
    rows.append(("corepack", "PASS" if rc == 0 else "MISSING", out, "corepack enable (ships with Node)"))
    pys = uv_pythons()
    for v in m["python"]["versions"]:
        if pys is None:
            rows.append((f"python {v}", "MISSING", "uv not installed", "install uv"))
        else:
            rows.append((f"python {v}", "PASS" if v in pys else "MISSING", "uv has " + (" ".join(pys) or "none"), f"uv python install {v}"))
    for name, spec in m["tools"].items():
        rc, out = run([name, "--version"])
        got = ver(out) if rc == 0 else None
        if rc == 126:
            rows.append((name, "UNPROVEN", out, "run the check from a local (non-ssh) session"))
            continue
        if got is None:
            rows.append((name, "MISSING", out or "not installed", spec.get("install", f"install {name}")))
            continue
        if "exact" in spec:
            ok = got == ver(spec["exact"])
            rows.append((name, "PASS" if ok else "DRIFT", f"{out} (want {spec['exact']})", spec.get("install", "")))
        else:
            ok = got >= ver(spec["min"])
            rows.append((name, "PASS" if ok else "DRIFT", f"{out} (want >= {spec['min']})", f"upgrade {name}"))
    rc, _ = run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=20)
    if rc != 0:
        rows.append(("container images", "UNPROVEN", "docker daemon not running", "start Docker, re-run"))
    else:
        p = subprocess.run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"], capture_output=True, text=True)
        local = set(p.stdout.split())
        for img in m["containers"]["images"]:
            rows.append((img, "PASS" if img in local else "MISSING", "", f"docker pull {img}"))
    return rows


APPLY = {
    # nvm.sh lives in ~/.nvm (curl install) or Homebrew's opt/nvm; NVM_DIR stays ~/.nvm either way
    "node": lambda fix: (["bash", "-lc", 'export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"; mkdir -p "$NVM_DIR"; '
                          'for s in "$NVM_DIR/nvm.sh" /opt/homebrew/opt/nvm/nvm.sh /usr/local/opt/nvm/nvm.sh; '
                          f'do [ -s "$s" ] && . "$s" && break; done; {fix}'] if not WIN else fix.split()),
    "python": lambda fix: fix.split(),
    "ruff": lambda fix: fix.split(),
    "corepack": lambda fix: ["corepack", "enable"],
    "image": lambda fix: fix.split(),
}


def apply(rows):
    for item, status, _, fix in rows:
        if status != "MISSING" and not (item == "ruff" and status == "DRIFT"):
            continue
        kind = ("node" if item.startswith("node ") else "python" if item.startswith("python ") else
                "ruff" if item == "ruff" else "corepack" if item == "corepack" else
                "image" if ":" in item and fix.startswith("docker pull") else None)
        if kind is None or not fix:
            continue  # not safe to automate: reported for a human
        cmd = APPLY[kind](fix)
        print(f"apply  {item}: {fix}", flush=True)
        rc = subprocess.run(cmd, timeout=1800, shell=WIN).returncode  # WIN: resolve .cmd shims (corepack)
        print(f"       rc={rc}", flush=True)


def main():
    m = json.loads((HERE / "manifest.json").read_text())
    if "--apply" in sys.argv:
        apply(checks(m))
    rows = checks(m)
    host = platform.node()
    for item, status, detail, fix in rows:
        line = f"{status:<9}{item:<26}{detail}"
        print(line + (f"   fix: {fix}" if status != "PASS" and fix else ""))
    bad = [r for r in rows if r[1] in ("DRIFT", "MISSING")]
    unproven = [r for r in rows if r[1] == "UNPROVEN"]
    verdict = "DRIFT" if bad else ("UNPROVEN" if unproven else "PASS")
    print(f"TOOLCHAIN_PARITY {verdict} host={host} pass={sum(r[1] == 'PASS' for r in rows)} "
          f"drift={len(bad)} unproven={len(unproven)} total={len(rows)}")
    return 1 if bad else (2 if unproven else 0)


if __name__ == "__main__":
    sys.exit(main())
