#!/usr/bin/env python3
"""tandem.py - run Astra beside Claude and check the evidence. Standard library only.

  probe                                      is Astra usable on the ChatGPT login?
  plan      --run D --repo R                 Astra's blind proposal, made in a clean copy
  lock      --run D --repo R --spec spec.md --protect P --screen yes|no
                                             freeze plans, requirements, base and protected files
  build     --run D --repo R --goal G        Astra builds in the worktree (Persistent)
  challenge --run D --repo R                 Astra attacks base..HEAD in a throwaway copy
  look      --run D --repo R --video V --ask "..."   Astra inspects timed frames
  finish    --run D --repo R                 is the evidence complete for this exact commit?
  adopt     --run D --repo R --part D1 ...   start the integrated check from finished parts

D is this deliverable's run folder, outside the repository. One folder per deliverable.
Exit 0 proven, 1 shown to fail, 2 evidence missing or Astra unavailable.
A model's exit code is never trusted: a finished turn and a parseable answer must exist.
Records are numbered and the newest counts; nothing in D is ever deleted or overwritten.
This catches mistakes and stale evidence. It cannot stop a lead that forges the files by hand.
"""
import argparse, contextlib, datetime, fnmatch, hashlib, json, math, os, re, shutil, signal, stat, subprocess, sys, tempfile, time, uuid
from pathlib import Path

MODEL = "gpt-6.3-astra"
# Never passed to Codex: keys would bill an API account, and a base URL would send the login elsewhere.
API_KEYS = ("OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_BASE_URL")
GOAL_HEADINGS = ("outcome", "constraints", "verification", "stop")
DONECTL = Path(os.environ.get("TANDEM_DONECTL",
               Path.home() / ".claude/skills/done-harness/scripts/donectl.py"))
WIN = os.name == "nt"


class Stop(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def failed(msg): return Stop(1, msg)
def missing(msg): return Stop(2, msg)


def obj(**props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


TEXT = {"type": "string"}
def many(item): return {"type": "array", "items": item}


PROPOSAL = obj(approach=TEXT, alternative=TEXT, why_not_alternative=TEXT,
               assumptions=many(obj(claim=TEXT, how_to_disprove=TEXT)),
               failure_cases=many(TEXT), tests=many(TEXT),
               next_moves=many(obj(move=TEXT, caused_by=TEXT, prepare_now=TEXT)))
FINDING = obj(severity={"type": "string", "enum": ["P0", "P1", "P2"]}, what=TEXT, proof=TEXT, observed=TEXT)
CHALLENGE = obj(
    requirements=many(obj(id=TEXT, how=TEXT,
                          status={"type": "string", "enum": ["holds", "broken", "not-checked"]})),
    checks_run=many(obj(what=TEXT, observed=TEXT,
                        result={"type": "string", "enum": ["passed", "failed", "could-not-run"]})),
    files_reviewed=many(TEXT), findings=many(FINDING), not_checked=many(TEXT))
# Files that usually judge the work. lock refuses to leave one unprotected by accident.
JUDGES = re.compile(r"(^|/)(tests?|__tests__|e2e|spec)/|(^|/)(test_[^/]+|[^/]+_test|conftest)\.py$|\.(test|spec)\.[cm]?[jt]sx?$|"
                    r"^\.github/workflows/|(^|/)(jest|vitest|playwright|cypress|eslint)\.config\.|"
                    r"(^|/)(\.eslintrc[^/]*|pytest\.ini|tox\.ini|setup\.cfg|pyproject\.toml|package\.json|tsconfig[^/]*\.json)$")
CLAUDE_BUILD = obj(builder={"type": "string", "enum": ["claude"]}, sessions=many(TEXT))
LOOK = obj(outcome={"type": "string", "enum": ["holds", "broken", "not-checked"]}, findings=many(obj(at_second={"type": "number"}, what=TEXT,
                             severity={"type": "string", "enum": ["P0", "P1", "P2"]})),
           summary=TEXT, not_checked=many(TEXT))


def validate(value, schema, where):
    """Just enough JSON Schema for the shapes above."""
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict):
            raise missing(f"{where}: expected an object")
        for key in schema["required"]:
            if key not in value:
                raise missing(f"{where}: missing '{key}'")
            validate(value[key], schema["properties"][key], f"{where}.{key}")
    elif kind == "array":
        if not isinstance(value, list):
            raise missing(f"{where}: expected a list")
        for i, item in enumerate(value):
            validate(item, schema["items"], f"{where}[{i}]")
    elif kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise missing(f"{where}: expected a number")
        if not 0 <= value < 1e6:  # NaN fails this too
            raise missing(f"{where}: not a possible time")
    elif not isinstance(value, str) or not value.strip():
        raise missing(f"{where}: empty or not text")
    if "enum" in schema and value not in schema["enum"]:
        raise missing(f"{where}: '{value}' is not one of {schema['enum']}")


def load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise missing(f"{Path(path).name} does not exist")
    except (OSError, ValueError) as exc:
        raise missing(f"{Path(path).name} is unreadable: {exc}")


class Record:
    """A file this command created and still holds open. Everything is written through that handle and never
    by name, so a file that somebody else puts there is never touched."""

    def __init__(self, path, data):
        data = self.encoded(data)  # first, so that data which cannot be written leaves no empty record behind
        self.path, self.file = path, open(path, "xb")
        self.write(data)

    @staticmethod
    def encoded(data):
        return data if isinstance(data, bytes) else (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    def write(self, data):
        data = self.encoded(data)
        self.file.seek(0)
        self.file.truncate()
        self.file.write(data)
        self.file.flush()

    def complete(self, data):
        self.write(data)
        with self.file:
            try:
                with open(self.path, "rb") as there:
                    ours = os.path.sameopenfile(there.fileno(), self.file.fileno())
            except OSError:
                ours = False
        if not ours:
            raise missing(f"{self.path} was moved or replaced while this ran, so its result does not count; run it again")


def create(path, data):
    try:
        Record(path, data).file.close()
    except FileExistsError:
        raise missing(f"{path} already exists, so it was left alone; check --run is the right folder")


def record_number(path, stem):
    """0 for the plain name, N for stem-N, None for any other file. Windows ignores case in names, so this does too."""
    match = re.fullmatch(re.escape(stem) + r"(?:-([1-9]\d*))?\.(?:json|log)", path.name, re.I)
    return int(match[1] or 0) if match else None


def numbered(run, stem, plain=False):
    """Every record of one kind, oldest first. Only kinds that allow a plain name, such as look-astra.json, ask for it."""
    found = [(record_number(p, stem), p) for p in run.iterdir() if p.suffix.lower() == ".json"]
    return [p for n, p in sorted((n, p) for n, p in found if n is not None and (n or plain))]


def next_free(run, stem):
    """The next unused number. The newest record is the one that counts, so a gap is never filled."""
    return f"{stem}-{max([record_number(p, stem) or 0 for p in run.iterdir()], default=0) + 1}"


def claim(run, stem, data):
    """Create the next numbered record and keep it open. Two commands can never share one."""
    while True:
        with contextlib.suppress(FileExistsError):
            return Record(run / f"{next_free(run, stem)}.json", data)


def newest(run, stem, what):
    found = numbered(run, stem)
    if not found:
        raise missing(f"{run.name} has no {what}")
    return found[-1]


def proposal(path): return check_proposal(load(path), Path(path).name)


def check_proposal(data, name):
    validate(data, PROPOSAL, name)
    for key, least in (("assumptions", 1), ("tests", 1), ("next_moves", 15)):
        if len(data[key]) < least:
            raise missing(f"{name}: needs at least {least} {key}")
    if len(data["approach"]) < 60:
        raise missing(f"{name}: the approach is too thin to compare")
    return data


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def git(repo, *args):
    run = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    if run.returncode:
        raise missing(f"git {' '.join(args[:2])} failed: {run.stderr.strip()[:300]}")
    return run.stdout


def head(repo): return git(repo, "rev-parse", "HEAD").strip()


def root_of(repo): return Path(git(repo, "rev-parse", "--show-toplevel").strip()).resolve()


def changes(repo):
    """Uncommitted paths. The Done harness keeps its own state in .claude/done, so that is not product."""
    parts = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all").split("\0")
    out, i = [], 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if not entry:
            continue
        out.append(entry[3:])
        if "R" in entry[:2] or "C" in entry[:2]:
            out.append(parts[i])
            i += 1
    return sorted({n for n in out if not n.startswith(".claude/done/")})


def copy_at(repo, commit, where):
    """A throwaway clone at one commit: no uncommitted files, no remote, nothing of Phill's at risk."""
    run = subprocess.run(["git", "clone", "-q", "--no-hardlinks", "--no-checkout", str(root_of(repo)), str(where)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    if run.returncode:
        raise missing(f"could not copy the repository: {run.stderr.strip()[:300]}")
    git(where, "checkout", "-q", "--detach", commit)
    git(where, "remote", "remove", "origin")


def unlock_and_retry(func, path, _):
    """Git marks its files read-only, and Windows will not delete those. A file with a second name (a hard link)
    may belong to somebody else, so it is left as it is."""
    with contextlib.suppress(OSError):
        info = os.lstat(path)
        if WIN and not stat.S_ISLNK(info.st_mode) and (stat.S_ISDIR(info.st_mode) or info.st_nlink == 1):
            os.chmod(path, stat.S_IWRITE)
            func(path)


@contextlib.contextmanager
def scratch(name):
    """A temp folder whose cleanup never hides the result. Not tempfile's own: since Python 3.12.4 that one shuts
    Codex's Windows sandbox out, so Astra could not write in its throwaway copy, and macOS ships Python 3.9."""
    path = Path(tempfile.gettempdir()).resolve() / f"tandem-{name}-{uuid.uuid4().hex}"
    path.mkdir(mode=0o777 if WIN else 0o700)  # on Windows 0o777 means: the same access as the folder around it
    try:
        yield str(path)
    finally:
        hook = "onexc" if sys.version_info >= (3, 12) else "onerror"
        shutil.rmtree(path, **{hook: unlock_and_retry})


def clean_env():
    return {k: v for k, v in os.environ.items() if k.upper() not in API_KEYS}


def codex_bin():
    found = os.environ.get("TANDEM_CODEX") or shutil.which("codex")
    if not found:
        raise missing("UNAVAILABLE: codex is not installed or not on PATH")
    return found


class WindowsJob:
    """A Windows job object: what the program starts joins it, and ending the job ends them all, even when this
    script itself is killed. Windows starts Store apps (Store Python is one) outside it, so descendants are
    followed too. Out of reach: a Store app whose own launcher had already gone."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.c = ctypes
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k.CreateJobObjectW.restype = wintypes.HANDLE
        self.k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.k.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
        self.k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.k.CloseHandle.argtypes = [wintypes.HANDLE]
        self.k.CreateToolhelp32Snapshot.restype = self.k.OpenProcess.restype = wintypes.HANDLE
        self.k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        self.k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4

        class Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
            _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("set_min", ctypes.c_size_t),
                        ("set_max", ctypes.c_size_t), ("active", wintypes.DWORD), ("affinity", ctypes.c_size_t),
                        ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD),
                        ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

        class Counts(ctypes.Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
            _fields_ = [("times", ctypes.c_int64 * 4), ("faults", wintypes.DWORD), ("total", wintypes.DWORD),
                        ("active", wintypes.DWORD), ("ended", wintypes.DWORD)]

        class Entry(ctypes.Structure):  # PROCESSENTRY32W
            _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                        ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                        ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                        ("name", wintypes.WCHAR * 260)]

        for name in ("Process32FirstW", "Process32NextW"):
            getattr(self.k, name).argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        self.Entry, self.known, self.ours = Entry, {}, None
        self.counts = Counts()
        self.job = self.check(self.k.CreateJobObjectW(None, None), "create")
        limits = Limits(flags=0x2000)  # KILL_ON_JOB_CLOSE
        self.check(self.k.SetInformationJobObject(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits)), "set up")

    def check(self, answer, doing):
        if not answer:
            raise missing(f"UNAVAILABLE: Windows would not {doing} a job to hold Codex (error {self.c.get_last_error()})")
        return answer

    def start(self, cmd, **options):
        proc = subprocess.Popen(cmd, creationflags=0x4, **options)  # suspended, so nothing starts outside the job
        try:
            self.check(self.k.AssignProcessToJobObject(self.job, int(proc._handle)), "use")
            resume = self.c.WinDLL("ntdll").NtResumeProcess
            resume.argtypes = [self.c.c_void_p]
            if resume(int(proc._handle)):
                raise missing("UNAVAILABLE: Windows would not start Codex inside its job")
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        # An open handle keeps a process number from being used again, so "child of" stays true after it ends.
        self.ours = int(proc._handle)
        self.known[proc.pid] = (self.ours, self.born(self.ours))
        return proc

    def born(self, handle):
        times = [self.c.c_uint64() for _ in range(4)]
        self.check(self.k.GetProcessTimes(handle, *map(self.c.byref, times)), "date")
        return times[0].value

    def processes(self):
        snap = self.k.CreateToolhelp32Snapshot(2, 0)
        entry = self.Entry(size=self.c.sizeof(self.Entry))
        self.check(snap != self.c.c_void_p(-1).value and self.k.Process32FirstW(snap, self.c.byref(entry)), "list")
        found = [(entry.pid, entry.parent)]
        while self.k.Process32NextW(snap, self.c.byref(entry)):
            found.append((entry.pid, entry.parent))
        self.k.CloseHandle(snap)
        return found

    def follow(self):
        """Learn every descendant. Returns how many could not be opened, and so could not be ended."""
        processes, grew, refused = self.processes(), True, set()
        while grew:
            grew = False
            for pid, parent in processes:
                if pid in self.known or parent not in self.known or pid in refused:
                    continue
                handle = self.k.OpenProcess(0x1 | 0x1000 | 0x100000, False, pid)  # end, date, wait
                if not handle:
                    if self.c.get_last_error() != 87:  # 87: it has ended
                        refused.add(pid)
                    continue
                if self.born(handle) < self.known[parent][1]:  # older than its "parent": that number was reused
                    self.k.CloseHandle(handle)
                    continue
                self.known[pid], grew = (handle, self.born(handle)), True
        return len(refused)

    def alive(self): return [h for h, _ in self.known.values() if self.k.WaitForSingleObject(h, 0) == 0x102]

    def kill(self):
        self.follow()
        self.k.TerminateJobObject(self.job, 1)
        for handle in self.alive():
            self.k.TerminateProcess(handle, 1)

    def empty(self):
        size = self.c.sizeof(self.counts)
        self.check(self.k.QueryInformationJobObject(self.job, 1, self.c.byref(self.counts), size, None), "count")
        return not (self.follow() or self.counts.active or self.alive())

    def close(self):
        self.k.CloseHandle(self.job)
        for handle, _ in self.known.values():
            if handle != self.ours:  # Popen closes its own
                self.k.CloseHandle(handle)


class ProcessGroup:
    """The same on Mac and Linux. Out of reach: a program that leaves the group
    on purpose (setsid), and everything in it if this script itself is killed outright."""

    def start(self, cmd, **options):
        self.proc = subprocess.Popen(cmd, start_new_session=True, **options)
        return self.proc

    def signal(self, number):
        try:
            os.killpg(self.proc.pid, number)
        except ProcessLookupError:
            return False
        except PermissionError:  # macOS says this for a program that has ended but is not yet cleared away
            pass
        return True

    def kill(self): self.signal(signal.SIGKILL)

    def empty(self): return not self.signal(0)

    def close(self): pass


@contextlib.contextmanager
def contained(cmd, **options):
    """Run a program, then end it and everything it started, however this block is left, and check they ended."""
    holder = WindowsJob() if WIN else ProcessGroup()
    try:
        proc = holder.start(cmd, **options)
        try:
            yield proc
        finally:
            give_up = time.monotonic() + 30
            holder.kill()
            while proc.poll() is None or not holder.empty():
                if time.monotonic() > give_up:
                    raise missing(f"programs started by process {proc.pid} would not stop; end them before running anything else here")
                time.sleep(0.05)
                holder.kill()  # again: one may have started while the others were ending
    finally:
        holder.close()


def require_login():
    with scratch("login") as tmp:
        answer = Path(tmp) / "answer.txt"
        with open(answer, "wb") as out, contained([codex_bin(), "login", "status"], stdin=subprocess.DEVNULL,
                                                  stdout=out, stderr=subprocess.STDOUT, env=clean_env()) as proc:
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                raise missing("UNAVAILABLE: codex login status did not answer")
        said = answer.read_text(encoding="utf-8", errors="replace").strip()
    if proc.returncode or not re.search(r"^logged in using chatgpt\b", said, re.I | re.M):
        raise missing(f"UNAVAILABLE: Codex is not on the ChatGPT login ({said[:200] or 'no answer'})")


def astra(prompt, cwd, log, effort, sandbox, minutes, schema=None, images=()):
    """One Codex run. Returns (answer, session id, tokens). Anything short of an answer raises."""
    require_login()
    log = Path(log).resolve()
    with scratch("call") as tmp:
        answer = Path(tmp) / "answer.txt"
        # User config, apps and plugins are off: no personal connectors (one run tried to write through
        # a desktop connector when its sandbox said no) and no double-usage speed tier. Without the
        # windows.sandbox line, Codex on Windows silently drops to read-only and waits for approvals.
        cmd = [codex_bin(), "exec", "--ignore-user-config", "--skip-git-repo-check", "--json",
               "-m", MODEL, "-c", f"model_reasoning_effort={effort}", "-s", sandbox,
               "-c", "approval_policy=never", "--disable", "apps", "--disable", "plugins",
               "-C", str(Path(cwd).resolve()), "-o", str(answer)]
        if WIN:
            cmd += ["-c", "windows.sandbox=unelevated"]
        if schema:
            shape = Path(tmp) / "schema.json"
            shape.write_text(json.dumps(schema), encoding="utf-8")
            cmd += ["--output-schema", str(shape)]
        for image in images:
            cmd += ["-i", str(image)]
        cmd += ["--", "-"]
        source = Path(tmp) / "prompt.md"
        source.write_text(prompt, encoding="utf-8")
        timed_out = False
        try:
            out = open(log, "xb")
        except FileExistsError:
            raise missing(f"{log} already exists, so it was left alone; check --run is the right folder")
        with open(source, "rb") as stdin, out, \
                contained(cmd, stdin=stdin, stdout=out, stderr=subprocess.STDOUT, env=clean_env()) as proc:
            try:
                proc.wait(timeout=minutes * 60)
            except subprocess.TimeoutExpired:
                timed_out = True
        text = answer.read_text(encoding="utf-8", errors="replace").strip() if answer.exists() else ""
    session, tokens, finished, errors = None, None, False, []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        session = event.get("thread_id") or session
        tokens = event.get("usage") or tokens
        if event.get("type") in ("turn.started", "turn.completed", "turn.failed"):
            finished = event["type"] == "turn.completed"  # only the last turn's ending counts
        if event.get("type") in ("error", "turn.failed"):
            errors.append(json.dumps(event)[:300])
    if timed_out:
        raise missing(f"TIMEOUT after {minutes} minutes. Log: {log}")
    if proc.returncode or not text or not finished or not session:
        why = errors[-1] if errors else f"exit {proc.returncode}, no finished answer"
        tag = "LIMITED" if re.search(r"usage limit|rate limit|quota", why, re.I) else "UNAVAILABLE"
        raise missing(f"{tag}: {why}. Log: {log}")
    return text, session, tokens


def parsed(text, schema, where):
    try:
        data = json.loads(text)
    except ValueError:
        raise missing(f"{where}: Astra did not return valid JSON")
    validate(data, schema, where)
    return data


def cmd_probe(a):
    with scratch("probe") as tmp:
        text, _, _ = astra("Reply with exactly TANDEM-OK and nothing else.", tmp,
                           Path(tmp) / "probe.log", "low", "read-only", 3)
    if text != "TANDEM-OK":
        raise missing(f"UNAVAILABLE: unexpected probe answer: {text[:100]}")
    return {"model_requested": MODEL, "login": "chatgpt"}


def cmd_plan(a):
    brief = a.run / "brief.md"
    if not brief.is_file() or not brief.read_text(encoding="utf-8-sig").strip():
        raise missing("brief.md is missing or empty")
    claude = a.run / "proposal-claude.json"
    rival = proposal(claude)
    if not isinstance(rival.get("session"), str) or not rival["session"].strip():
        raise missing("proposal-claude.json needs the 'session' that wrote it")
    # Claude commits first, so it cannot have seen Astra's answer.
    if any((a.run / n).exists() for n in ("proposal-astra.json", "plan-seal.json")):
        raise failed("proposal-astra.json or plan-seal.json already exists; use a new run folder to plan again")
    if changes(a.repo):
        raise failed("commit or move uncommitted work first; both plans must start from one commit")
    sealed, sealed_brief, start = digest(claude), digest(brief), head(a.repo)
    prompt = (
        "You are one of two engineers planning this job separately. The other plan is hidden from you. "
        "Work only from this folder and the brief. Inspect the code as needed and give your own best plan. "
        "Say what could prove you wrong. For next_moves give the next 15 things this job will cause, in "
        "order, and what is cheap to prepare now. Do not change files.\n\nBRIEF\n\n"
        + brief.read_text(encoding="utf-8-sig"))
    log = a.run / f"{next_free(a.run, 'astra-plan')}.log"
    with scratch("plan") as tmp:
        copy_at(a.repo, start, Path(tmp) / "repo")
        text, session, tokens = astra(prompt, Path(tmp) / "repo", log, "high", "read-only", a.minutes, PROPOSAL)
    data = check_proposal(parsed(text, PROPOSAL, "Astra's plan"), "Astra's plan")
    if opened_rival(log, rival):
        raise failed("NOT BLIND: Astra saw Claude's proposal. Start again in a new run folder")
    if digest(claude) != sealed or digest(brief) != sealed_brief:
        raise failed("the brief or Claude's proposal changed while Astra was planning")
    create(a.run / "proposal-astra.json", data)
    sealed_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    create(a.run / "plan-seal.json", {"sealed_at": sealed_at, "start_commit": start, "repo": common_dir(a.repo), "brief": sealed_brief,
         "claude": sealed, "astra": digest(a.run / "proposal-astra.json"), "sessions": [session, rival["session"]],
         "log": log.name, "log_digest": digest(log), "tokens": tokens})
    return {"proposal": str(a.run / "proposal-astra.json"), "start_commit": start, "tokens": tokens}


def common_dir(repo):
    return str(Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()).resolve())


def opened_rival(log, rival):
    """True if any command Astra ran names the rival file or printed a distinctive piece of it."""
    def texts(value):
        if isinstance(value, str):
            return [value]
        return [t for v in (value.values() if isinstance(value, dict) else value) for t in texts(v)]
    marks = {t[:60] for t in texts(rival) if len(t) >= 30}
    moves = {m["move"] for m in rival["next_moves"] if len(m["move"]) >= 4}
    short = {t for t in texts(rival) if 12 <= len(t) < 30}  # one could be chance, three together is not
    everything = ""
    for line in Path(log).read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            item = json.loads(line).get("item") or {}
        except (ValueError, AttributeError):
            continue
        if isinstance(item, dict) and item.get("type") == "command_execution":
            everything += f"{item.get('command')}\n{item.get('aggregated_output')}\n"
    return "proposal-claude" in everything or "prepare_now" in everything or any(m in everything for m in marks) \
        or sum(t in everything for t in moves) >= 5 or sum(t in everything for t in short) >= 3


def covered(name, patterns):
    return any(name == g.rstrip("/") or name.startswith(g.rstrip("/") + "/") or glob_match(name, g) for g in patterns)


def unguarded(repo, locked):
    """Tracked files that judge the work but are neither protected, allowed nor knowingly left open."""
    return [n for n in git(repo, "ls-files", "-z").split("\0") if JUDGES.search(n) and n not in locked["protected"]
            and not covered(n, locked["leave_open"]) and not any(glob_match(n, g) for g in locked["allow_new"])]


def fingerprint(root, patterns, leave_open=()):
    """Hash every file the patterns cover, so edits, additions and deletions all show."""
    found = {}
    for pattern in patterns:
        target = root / pattern
        for hit in ([target] if target.exists() else root.glob(pattern)):
            for path in ([hit] if hit.is_file() else hit.rglob("*")):
                name = path.relative_to(root).as_posix()
                if path.is_file() and "__pycache__" not in name and not name.startswith(".git/") \
                        and not covered(name, leave_open):
                    found[name] = digest(path)
    return found


def moved_goalposts(root, locked):
    now, then = fingerprint(root, locked["protect"], locked["leave_open"]), locked["protected"]
    return sorted(n for n in now.keys() | then.keys() if now.get(n) != then.get(n)
                  and not (n not in then and any(glob_match(n, g) for g in locked["allow_new"])))


def glob_match(name, pattern):
    """Like a shell glob: * stays inside one folder. A leading **/ means any folder."""
    a, b = name.split("/"), pattern.replace("\\", "/").split("/")
    if b[0] == "**":
        a, b = a[-(len(b) - 1):], b[1:]
    return len(a) == len(b) and all(fnmatch.fnmatchcase(x, y) for x, y in zip(a, b))


def donectl(repo, command):
    if not DONECTL.is_file():
        raise missing(f"Done harness not found at {DONECTL}")
    run = subprocess.run([sys.executable, str(DONECTL), command], cwd=repo, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    try:
        return json.loads(run.stdout)
    except ValueError:
        raise missing(f"donectl {command} gave no readable answer: {(run.stdout + run.stderr).strip()[-300:]}")


def build_contract(repo):
    """The locked Done contract that judges the build, not /spm's earlier spec-work one."""
    state = donectl(repo, "status")
    if state.get("contract_status") != "LOCKED":
        raise missing(f"the Done contract is {state.get('contract_status')}; lock the build contract first")
    contract = load(root_of(repo) / ".claude/done/work" / str(state.get("work_id")) / "contract.json")
    if str(contract.get("goal", "")).lower().startswith("spec:"):
        raise missing("the locked Done contract is the spec-work one; revise and lock the build contract")
    criteria = {str(c["id"]): str(c.get("statement") or c.get("text") or "").strip()
                for c in contract.get("criteria", [])}
    if not criteria or not all(criteria.values()):
        raise missing("the Done contract has no criteria, or one without a description")
    return {"work_id": state["work_id"], "created": str(contract.get("created_at_utc") or ""), "contract_digest": state.get("contract_digest"), "criteria": criteria}


def contract_mismatch(criteria, spec):
    """Ids must line up both ways. Wording is not compared: the contract's age, checked in cmd_lock, shows
    whose it is. The spec declares an id where a line or a table cell starts with it, not by mentioning it."""
    families = {re.sub(r"\d+$", "", i) for i in criteria if re.search(r"\d$", i)} | {"AC-"}
    any_id = "(" + "|".join(re.escape(f) + r"\d+" for f in sorted(families, key=len, reverse=True)) + r")(?![\w-])"
    entry = re.compile(r"^[\s>*_`#+-]*(?:\d+[.)]\s*)?(?:\[[ xX]\])?[\s*_`]*" + any_id, re.M)
    cell = re.compile(r"\|[\s*_`]*" + any_id)
    declared = set(entry.findall(spec)) | set(cell.findall(spec))
    for i in criteria:  # ids outside the numbered families, such as "login"
        if i not in declared and not re.search(r"\d$", i) and re.search(rf"(^|\|)[\s>*_`#+-]*{re.escape(i)}(?![\w-])", spec, re.M):
            declared.add(i)
    return [f"{i} is in the contract only" for i in criteria if i not in declared] + \
           [f"{i} is in the spec only" for i in sorted(declared - set(criteria))]


def cmd_lock(a):
    seal = check_plan(a)
    check_ledger(a.run)
    if not a.spec.is_file():
        raise missing(f"no spec at {a.spec}")
    if changes(a.repo):
        raise failed("worktree has uncommitted changes")
    branch = git(a.repo, "branch", "--show-current").strip()
    if branch in ("", "main", "master", "production"):
        raise failed(f"refusing to work on '{branch or 'a detached commit'}'; use a worktree on its own branch")
    base = seal["start_commit"]
    git(a.repo, "merge-base", "--is-ancestor", base, "HEAD")
    root = root_of(a.repo)
    for pattern in a.protect:
        if not fingerprint(root, [pattern]):
            raise missing(f"--protect '{pattern}' matches nothing")
    protected, done = fingerprint(root, a.protect, a.leave_open), build_contract(a.repo)
    if done["work_id"] != a.done:
        raise failed(f"the active Done contract is {done['work_id']}, not {a.done}; do not build under another job's contract")
    frozen = a.spec.read_text(encoding="utf-8-sig")
    mismatch = contract_mismatch(done["criteria"], frozen)
    if mismatch:
        raise missing("the Done contract and this spec do not match: " + "; ".join(mismatch[:6])
                      + ". Check it is the right contract")
    if not done["created"] or done["created"] < seal["sealed_at"]:
        raise missing(f"Done contract {done['work_id']} is older than this job's plans, so it belongs to earlier work; "
                      "revise and lock the build contract for this spec")
    locked = {"serial": uuid.uuid4().hex, "root": str(root), "branch": branch, "base": base, "spec_source": str(a.spec.resolve()), "spec": frozen,
              "screen": a.screen == "yes", "risk": a.risk, "protect": a.protect, "leave_open": a.leave_open,
              "allow_new": a.allow_new, "protected": protected, "done": done}
    earlier = load(newest(a.run, "lock", "lock")) if numbered(a.run, "lock") else None
    if earlier:
        if (earlier["root"], earlier["branch"]) != (str(root), branch):
            raise failed("this run folder belongs to another worktree; use one folder per deliverable")
        if set(earlier["protect"]) - set(a.protect) or set(a.leave_open) - set(earlier["leave_open"]) \
                or set(earlier["allow_new"]) != set(a.allow_new) or moved_goalposts(root, earlier):
            raise failed("a relock cannot drop protection, change --allow-new or accept changed protected files")
        if (earlier["screen"] and not locked["screen"]) or (earlier["risk"] == "high" and a.risk != "high"):
            raise failed("a relock cannot lower the risk or drop the screen check")
        # Tests added since the first lock stay "new", so a later weakening still has to be explained.
        for name in [n for n in protected if n not in earlier["protected"]
                     and any(glob_match(n, g) for g in earlier["allow_new"])]:
            del protected[name]
    exposed = unguarded(a.repo, locked if earlier else {**locked, "allow_new": []})
    if exposed:
        raise missing(f"{len(exposed)} file(s) that judge the work are unprotected: {', '.join(exposed[:8])}. Add "
                      "--protect, or --leave-open for ones the spec says must change")
    record = claim(a.run, "lock", locked)  # a relock adds a record; the newest one counts
    record.complete(locked)
    return {"lock": digest(record.path), "base": base, "criteria": locked["done"]["criteria"], "protected": len(locked["protected"])}


def locked_run(a):
    """The frozen agreement, proved still to match this worktree, spec and Done contract."""
    check_plan(a)
    path = newest(a.run, "lock", "lock; run lock first")
    locked = load(path)
    if (str(root_of(a.repo)), git(a.repo, "branch", "--show-current").strip()) != (locked["root"], locked["branch"]):
        raise failed("this is not the worktree and branch that were locked")
    source = Path(locked["spec_source"])
    if not source.is_file() or source.read_text(encoding="utf-8-sig") != locked["spec"]:
        raise failed("the spec changed after the lock; lock again and attack again (post-build notes go in post-build.md)")
    if build_contract(a.repo) != locked["done"]:
        raise failed("the Done contract changed after the lock; relock first")
    git(a.repo, "merge-base", "--is-ancestor", locked["base"], "HEAD")
    locked["id"] = digest(path)  # evidence carries this, so a relock retires old evidence
    return locked


def cmd_build(a):
    locked = locked_run(a)
    goal = a.goal.read_text(encoding="utf-8-sig") if a.goal.is_file() else ""
    have = {h.strip().lower() for h in re.findall(r"^#+\s*(.+?)\s*$", goal, re.M)}
    lacking = [h for h in GOAL_HEADINGS if h not in have]
    if lacking:
        raise missing(f"goal file lacks headings: {', '.join(lacking)}")
    if changes(a.repo):
        raise failed("worktree has uncommitted changes; commit or move them first")
    root, start = root_of(a.repo), head(a.repo)
    if moved_goalposts(root, locked):
        raise failed("protected files already differ from the lock")
    standing = fingerprint(root, locked["protect"], locked["leave_open"])
    prompt = (goal + "\n\nWORKING RULES\nWork only inside this folder. Leave changes uncommitted; the lead "
              "reviews and commits them. Do not push, deploy, spend, or touch credentials. Do not change or "
              f"add files under these protected paths: {', '.join(locked['protect'])}"
              + (f" (new files matching {', '.join(locked['allow_new'])} are fine)" if locked["allow_new"] else "")
              + f". You have {a.minutes} minutes and nobody is available to answer questions. Try another "
              "approach when one fails; stop when Verification passes or the Stop condition is met. Finish "
              "by listing each verification command with its real result, and anything left undone.")
    # stays like this if the run is killed
    claimed = claim(a.run, "build-astra", {"builder": "astra", "ok": False, "unresolved": True, "error": "started, never finished"})
    record = {"builder": "astra", "ok": False, "start_commit": start, "effort": a.effort}
    trouble = None
    try:
        text, session, tokens = astra(prompt, root, claimed.path.with_suffix(".log"), a.effort,
                                      "workspace-write", a.minutes)
        record.update(session=session, tokens=tokens, report=text)
    except Stop as exc:
        trouble = exc
    now = fingerprint(root, locked["protect"], locked["leave_open"])
    weakened = {n for n in standing if now.get(n) != standing[n]}  # includes tests added by earlier builds
    record.update(changed=changes(a.repo), goalposts=sorted(weakened | set(moved_goalposts(root, locked))))
    if record["goalposts"]:
        trouble = failed(f"Astra changed protected files: {', '.join(record['goalposts'])}")
    elif not trouble and head(a.repo) != start:
        trouble = failed("Astra created commits; inspect them before going on")
    elif not trouble and not record["changed"]:
        trouble = failed("Astra changed nothing. Its answer: " + record["report"][:400])
    record.update(ok=not trouble, error=str(trouble) if trouble else None,
                  unresolved=bool(trouble and (record["changed"] or head(a.repo) != start)))
    claimed.complete(record)
    if trouble:
        raise trouble
    return {"changed": record["changed"], "report": record["report"], "tokens": tokens,
            "note": "Astra's report is a claim. Re-run the verification yourself, then commit."}


def diff_files(repo, base, at):
    return sorted(n for n in git(repo, "diff", "--name-only", "-z", base, at).split("\0")
                  if n and not n.startswith(".claude/done/"))


def faults(data):
    """Everything in one attack or look that says the work is wrong, each with an id tied to its full content."""
    found = blocking(data)
    found += [{"severity": "P1", "what": f"requirement {r['id']} broken: {r['how']}"}
              for r in data.get("requirements", []) if r["status"] == "broken"]
    found += [{"severity": "P1", "what": f"check failed: {c['what']}: {c['observed']}"}
              for c in data.get("checks_run", []) if c["result"] == "failed"]
    if data.get("outcome") == "broken":
        found.append({"severity": "P1", "what": f"the screen does not do what was asked: {data['summary']}"})
    return [{**f, "id": "F-" + hashlib.sha256(json.dumps(f, sort_keys=True).encode()).hexdigest()[:10]} for f in found]


def standing_faults(data, ledger, at, lock):
    """Faults not set aside, one by one and with evidence, for this exact commit and lock."""
    aside = {r["covers"]: r for r in ledger if r["kind"] == "dismissed" and (r["head"], r["lock"]) == (at, lock)}
    return [f for f in faults(data) if f["id"] not in aside or
            (f["severity"] == "P0" and str(aside[f["id"]].get("approved_by") or "").strip().lower() != "phill")]


def describe(left): return "; ".join(f"[{f['id']} {f['severity']}] {f['what'][:200]}" for f in left[:6])


def judge_challenge(data, locked, files, ledger, at):
    """Raise unless this attack covered every file and criterion and nothing blocking is left standing."""
    validate(data, CHALLENGE, "challenge")
    left = standing_faults(data, ledger, at, locked["id"])
    if left:
        raise failed(f"{len(left)} blocking fault(s); confirm each one yourself: {describe(left)}")
    settled = settled_ids(ledger, at, locked["id"])
    states = {r["id"]: r["status"] for r in data["requirements"]}
    if len(states) != len(data["requirements"]):
        raise missing("a requirement id appears twice, so its answer is ambiguous")
    if not any(c["result"] == "passed" for c in data["checks_run"]):
        raise missing("no check actually ran and passed, so a clean answer proves nothing")
    seen = {f.replace("\\", "/").removeprefix("./") for f in data["files_reviewed"]}
    skipped = [f for f in files if f not in seen]
    if skipped:
        raise missing(f"{len(skipped)} changed file(s) not reviewed: {', '.join(skipped[:8])}")
    loose = sorted(i for i in locked["done"]["criteria"]
                   if states.get(i, "not-checked") == "not-checked" and i not in settled)
    if loose:
        raise missing(f"not checked by the attacker: {', '.join(loose)}. Prove each yourself and add an "
                      "'unchecked' ledger line for this commit")


def cmd_challenge(a):
    locked = locked_run(a)
    if changes(a.repo):
        raise failed("commit the work first; the attack must be tied to one exact commit")
    at, base = head(a.repo), locked["base"]
    files = diff_files(a.repo, base, at)
    if not files:
        raise failed("nothing has changed since the base commit; there is nothing to attack")
    criteria = "\n".join(f"- {i}: {t}" for i, t in locked["done"]["criteria"].items())
    prompt = (
        f"Another engineer built the change {base}..{at}. This folder is a throwaway copy at {at}; you may "
        "run anything and write scratch tests here. Try to break the change. Read the whole diff and test "
        "the behaviour, especially inputs the existing tests miss. Report only defects you can support with "
        "a command, an input or a file and line, and say what you observed. No findings is a good answer if "
        "you tried and it held. In requirements give one entry for every id below, using that exact id; use "
        "not-checked when you could not test it. In files_reviewed list every changed file you read, exactly as "
        "printed in the list below. In checks_run, 'failed' means the change is at fault; a check that this "
        "machine cannot run, or that already failed at the base commit, is could-not-run. P0: data, "
        "money, access or security. P1: a required behaviour is broken. P2: the rest. Judge severity on inputs this "
        "product could realistically meet; a fault that needs absurd values is P2."
        f"\n\nREQUIREMENT IDS\n\n{criteria}\n\nCHANGED FILES\n\n" + "\n".join(files)
        + "\n\nSPEC\n\n" + locked["spec"])
    attempt = next_free(a.run, "challenge-astra")
    log = a.run / f"{attempt}.log"
    with scratch("attack") as tmp:
        copy_at(a.repo, at, Path(tmp) / "repo")
        text, session, tokens = astra(prompt, Path(tmp) / "repo", log, "high", "workspace-write",
                                      a.minutes, CHALLENGE)
    data = parsed(text, CHALLENGE, "Astra's challenge")
    if head(a.repo) != at or changes(a.repo):
        raise failed("the worktree changed during the attack; run it again")
    data.update(by="astra", lock=locked["id"], head=at, base=base, session=session, tokens=tokens, log=log.name, log_digest=digest(log))
    create(a.run / f"{attempt}.json", data)  # every attempt is kept
    judge_challenge(data, locked, files, check_ledger(a.run), at)
    return {"head": at, "findings": data["findings"], "not_checked": data["not_checked"]}


def settled_ids(ledger, at, lock):
    """Proof of an unchecked criterion only counts for the commit and lock it was done on."""
    return {r["covers"] for r in ledger if r["kind"] == "unchecked" and (r["head"], r["lock"]) == (at, lock)}


def latest_attack(run, rival, base, at, lock):
    """The newest report for this exact commit and lock, else the newest there is, so the error names it."""
    found = [(p.name, load(p)) for p in numbered(run, f"challenge-{rival}", plain=True)]
    if not found:
        raise missing(f"challenge-{rival}.json does not exist")
    current = [f for f in found if (f[1].get("base"), f[1].get("head"), f[1].get("lock")) == (base, at, lock)]
    return (current or found)[-1]


def evidence(run):
    globs = ("challenge-*.json", "look-*.json", "build-*.json", "ledger.json",
             "challenge-*.log", "look-*.log")  # the logs too: an attack that died still voids an old pass
    files = sorted(p for g in globs for p in run.glob(g))
    return hashlib.sha256("".join(p.name + digest(p) for p in files).encode()).hexdigest()


def blocking(data): return [f for f in data["findings"] if f["severity"] in ("P0", "P1")]


def cmd_look(a):
    locked = locked_run(a)
    if changes(a.repo):
        raise failed("commit the work first; the recording must show one exact commit")
    at = head(a.repo)
    if not a.video.is_file():
        raise missing(f"no recording at {a.video}")
    if a.video.stat().st_mtime < int(git(a.repo, "log", "-1", "--format=%ct")):
        raise failed("the recording is older than the commit; record the committed version")
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise missing(f"{tool} is not installed")
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                            "csv=p=0", str(a.video)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    try:
        seconds = float(probe.stdout.strip())
    except ValueError:
        raise missing(f"cannot read the recording's length: {probe.stderr.strip()[:200]}")
    count = min(45, max(2, math.ceil(seconds * 2)))
    step = seconds / count
    clip, attempt = digest(a.video), next_free(a.run, "look-astra")
    log = a.run / f"{attempt}.log"
    with scratch("look") as tmp:
        cut = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(a.video), "-vf",
                              f"fps=1/{step:.6f}:round=down:start_time=0,scale=640:-2,tile=3x3:padding=6:color=white",
                              str(Path(tmp) / "sheet-%02d.png")], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        sheets = sorted(Path(tmp).glob("sheet-*.png"))
        if cut.returncode or not sheets:
            raise missing(f"could not cut frames: {cut.stderr.strip()[:300]}")
        prompt = (f"These {len(sheets)} contact sheets show one screen recording of {seconds:.1f} seconds. "
                  f"Read each sheet left to right, top to bottom, 9 frames a sheet, one frame every "
                  f"{step:.2f} seconds starting near 0. Blank cells at the end are padding. Judge the product "
                  "as a first-time user would, then answer the question. Report only what is visible, with "
                  "its second. P0: data, money or access. P1: the task cannot be completed or the screen "
                  "misleads. P2: the rest. outcome: holds only if the frames show the expected result. Do not run commands.\n\nQUESTION\n\n" + a.ask)
        text, session, tokens = astra(prompt, tmp, log, "medium", "read-only",
                                      a.minutes, LOOK, sheets)
    data = parsed(text, LOOK, "Astra's look")
    if digest(a.video) != clip:
        raise failed("the recording changed while Astra was looking; look again")
    data.update(lock=locked["id"], head=at, question=a.ask, video=str(a.video.resolve()), video_digest=clip,
                log=log.name, log_digest=digest(log), frame_every_seconds=round(step, 2),
                session=session, tokens=tokens, limits="timed frames only: no sound, no fast flicker; trusts you that the app was running this commit")
    create(a.run / f"{attempt}.json", data)  # every look is kept
    if faults(data):
        raise failed(f"{attempt}.json has {len(faults(data))} blocking fault(s): {describe(faults(data))}")
    if data["outcome"] != "holds":
        raise missing(f"visual outcome: {data['outcome']}. {data['summary']}")
    return {"summary": data["summary"], "findings": data["findings"], "limits": data["limits"]}


def check_ledger(run):
    ledger = load(run / "ledger.json")
    if not isinstance(ledger, list):
        raise missing("ledger.json must be a list")
    seen, still_open = set(), []
    extra = {"defect": ["regression_test"], "unchecked": ["covers", "head", "lock"],
             "test-change": ["covers", "head"], "dismissed": ["covers", "head", "lock"]}
    for i, row in enumerate(ledger):
        name = str(row.get("id") or f"line {i + 1}") if isinstance(row, dict) else f"line {i + 1}"
        if not isinstance(row, dict) or row.get("kind") not in ("disagreement", "shared-assumption", "defect", "unchecked", "test-change", "dismissed"):
            raise missing(f"ledger {name}: unknown kind")
        if not isinstance(row.get("id"), str) or not row["id"].strip():
            raise missing(f"ledger {name}: needs an id")
        if name in seen:
            raise missing(f"ledger {name}: duplicate id")
        seen.add(name)
        if row.get("status") != "resolved":
            still_open.append(name)
            continue
        for key in ["topic", "decision", "evidence"] + extra.get(row["kind"], []):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise missing(f"ledger {name}: resolved without '{key}' in words")
    if still_open:
        raise failed(f"ledger still open: {', '.join(still_open)}")
    if not any(r["kind"] in ("disagreement", "shared-assumption") for r in ledger):
        raise missing("the ledger settles no disagreement and tests no shared assumption")
    return ledger


def check_plan(a):
    for who in ("claude", "astra"):
        proposal(a.run / f"proposal-{who}.json")
    seal = load(a.run / "plan-seal.json")
    for key, name in (("claude", "proposal-claude.json"), ("astra", "proposal-astra.json"), ("brief", "brief.md")):
        if not (a.run / name).is_file():
            raise missing(f"{name} does not exist")
        if seal.get(key) != digest(a.run / name):
            raise failed(f"{name} changed after the blind plans were sealed")
    if seal.get("repo") != common_dir(a.repo):
        raise failed("these plans were made for a different repository")
    return seal


def from_log(run, data, name):
    log = run / str(data.get("log"))
    if not log.is_file() or digest(log) != data.get("log_digest"):
        raise missing(f"{name} does not match its run log; run it again")


def rewritten_tests(repo, locked, at):
    """New tests are allowed, but one that was edited or deleted after it was first committed needs a reason."""
    log = git(repo, "log", "--format=", "--diff-filter=MDR", "--name-only", "--no-renames", "-z", f"{locked['base']}..{at}")
    names = {n.strip("\n") for n in log.split("\0") if n.strip("\n")}
    return sorted(n for n in names if n not in locked["protected"] and any(glob_match(n, g) for g in locked["allow_new"]))


def who_built(run):
    """Which models' work is in this commit, and every session that planned or built it."""
    builders, makers = set(), set(load(run / "plan-seal.json")["sessions"])
    unresolved = set()
    for path in numbered(run, "build-astra"):
        try:
            record = load(path)
        except Stop:  # killed while writing: something started and nobody knows how it ended
            record = {"unresolved": True}
        makers.add(record.get("session"))
        if record.get("ok") or record.get("unresolved"):
            builders.add("astra")
        if record.get("ok"):
            unresolved.clear()
        elif record.get("unresolved"):
            unresolved.add(path.name)
    for path in sorted(run.glob("build-claude*.json")):
        record = load(path)
        validate(record, CLAUDE_BUILD, path.name)
        if not record["sessions"]:
            raise missing(f"{path.name} names no session")
        builders.add("claude")
        makers |= set(record["sessions"])
        unresolved -= set(record.get("took_over", []))
    if (run / "parts.json").exists():
        parts = load(run / "parts.json")
        builders |= set(parts["builders"])
        makers |= set(parts["makers"])
    if unresolved:
        raise missing(f"{', '.join(sorted(unresolved))} did not finish cleanly and may have left changes; check them, then build again or list it in build-claude.json 'took_over'")
    if not builders:
        raise missing("no successful build record, so nobody can say who must attack it")
    return builders, makers - {None}


PLAN_FILES = ("brief.md", "proposal-claude.json", "proposal-astra.json", "plan-seal.json", "ledger.json")


def cmd_adopt(a):
    """Integration: the parts are finished and merged into one tree, which now needs its own lock and attack."""
    if any(a.run.iterdir()):
        raise failed("use a new, empty run folder for the integrated result")
    builders, makers, seals, ledger = set(), set(), set(), []
    parts = [p.expanduser().resolve() for p in a.part]
    if len({p.name for p in parts}) != len(parts):
        raise missing("two parts have the same folder name, so their ledgers cannot be told apart")
    for part in parts:
        check_plan(argparse.Namespace(run=part, repo=a.repo))
        done = load(newest(part, "finish", "finish record; finish it first"))
        if done.get("result") != "PASS":
            raise missing(f"{part.name} did not pass when it was last finished; finish it again")
        if done.get("lock") != digest(newest(part, "lock", "lock")):
            raise missing(f"{part.name} was relocked after it finished; finish it again")
        if done.get("evidence") != evidence(part):
            raise missing(f"{part.name} has new evidence since it finished; finish it again")
        git(a.repo, "merge-base", "--is-ancestor", done["head"], "HEAD")
        built, made = who_built(part)
        builders |= built
        makers |= made
        seals.add(digest(part / "plan-seal.json"))
        ledger += [{**row, "id": f"{part.name}:{row['id']}"} for row in load(part / "ledger.json")]
    if len(seals) != 1:
        raise failed("these parts do not come from the same pair of plans")
    for name in PLAN_FILES[:-1]:
        create(a.run / name, (parts[0] / name).read_bytes())
    create(a.run / "ledger.json", ledger)
    create(a.run / "parts.json", {"builders": sorted(builders), "makers": sorted(makers)})
    return {"built_by": sorted(builders), "next": "lock this folder against the integration Done contract, then attack"}


def cmd_finish(a):
    check_plan(a)
    answer = claim(a.run, "finish", {"result": "started, never passed"})  # the newest answer is the only one that counts
    weighed = evidence(a.run)
    locked, ledger = locked_run(a), check_ledger(a.run)
    if changes(a.repo):
        raise failed("worktree has uncommitted changes")
    if moved_goalposts(root_of(a.repo), locked):
        raise failed("protected files differ from the lock: " + ", ".join(moved_goalposts(root_of(a.repo), locked)))
    if unguarded(a.repo, locked):
        raise missing("new file(s) that judge the work are unprotected: " + ", ".join(unguarded(a.repo, locked)[:8]))
    at, base = head(a.repo), locked["base"]
    files = diff_files(a.repo, base, at)
    if not files:
        raise failed("nothing has changed since the base commit")
    builders, makers = who_built(a.run)
    needed = {"astra", "claude"} if locked["risk"] == "high" else {{"astra": "claude", "claude": "astra"}[b] for b in builders}
    for rival in sorted(needed):
        name, data = latest_attack(a.run, rival, base, at, locked["id"])
        if data.get("by") != rival or not data.get("session") or data["session"] in makers:
            raise missing(f"{name} is not from a separate {rival} session")
        if (data.get("base"), data.get("head")) != (base, at):
            raise missing(f"{name} covers other commits; attack {base[:12]}..{at[:12]}")
        if data.get("lock") != locked["id"]:
            raise missing(f"{name} was made under an earlier lock; attack again")
        if rival == "astra":
            from_log(a.run, data, name)
        judge_challenge(data, locked, files, ledger, at)
    for path in sorted(a.run.glob("challenge-*.json")):  # optional and repeated attacks count too: a fault one
        # run found does not vanish because a later run missed it
        data = load(path)
        if (data.get("head"), data.get("lock")) == (at, locked["id"]):
            validate(data, CHALLENGE, path.name)
            left = standing_faults(data, ledger, at, locked["id"])
            if left:
                raise failed(f"{path.name} has {len(left)} unresolved fault(s) on this commit: {describe(left)}")
    excused = {r["covers"] for r in ledger if r["kind"] == "test-change" and r["head"] == at}
    rewritten = [n for n in rewritten_tests(a.repo, locked, at) if n not in excused]
    if rewritten:
        raise missing(f"tests added during this job were later edited or removed: {', '.join(rewritten)}. Show they are "
                      "not weaker and add a 'test-change' ledger line for this commit")
    looks = [(p.name, load(p)) for p in numbered(a.run, "look-astra", plain=True)]
    current = [x for x in looks if (x[1].get("head"), x[1].get("lock")) == (at, locked["id"])]
    if locked["screen"] and not current:
        raise missing("the screen recording is for another commit or lock; record and look again" if looks
                      else "look-astra.json does not exist")
    for name, data in current:  # also when no look was required; and looking again never clears a fault
        validate(data, LOOK, name)
        left = standing_faults(data, ledger, at, locked["id"])
        if left:
            raise failed(f"{name} has {len(left)} unresolved fault(s) on this commit: {describe(left)}")
    if locked["screen"]:
        name, data = current[-1]
        from_log(a.run, data, name)
        if not Path(data["video"]).is_file() or digest(data["video"]) != data["video_digest"]:
            raise missing("the screen recording is gone or was replaced")
        if data["outcome"] != "holds":
            raise failed(f"{name}: outcome {data['outcome']}")
    proof = donectl(a.repo, "verify")
    if (proof.get("verification_status"), proof.get("criterion_evidence")) != ("PASS", "PROVEN"):
        bad = [f"{m.get('id')}: {str(m.get('output_tail') or m.get('result') or 'no output').strip()[-160:]}"
               for m in proof.get("matrix") or [] if m.get("evidence") != "PROVEN"]
        why = "; ".join(bad[:4]) or proof.get("blockers") or proof.get("error")
        raise failed(f"Done contract: {proof.get('verification_status')}; {why}")
    if (proof.get("head"), proof.get("work_id")) != (at, locked["done"]["work_id"]):
        raise missing("the Done proof is for another commit or contract")
    if head(a.repo) != at or changes(a.repo):
        raise failed("the worktree changed while it was being verified")
    if locked_run(a)["id"] != locked["id"]:  # this also reads the spec and the contract again
        raise missing("the lock changed while finishing; run finish again")
    if evidence(a.run) != weighed:
        raise missing("new evidence arrived while finishing; run finish again")
    answer.complete({"result": "PASS", "evidence": weighed, "head": at, "lock": locked["id"], "built_by": sorted(builders)})
    return {"head": at, "built_by": sorted(builders), "tell_phill_was_set_aside":
            [f"{r['covers']} ({r['evidence']})" for r in ledger if r["kind"] == "dismissed" and r["head"] == at], "next": "pr-release-gate with a fresh reviewer"}


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = top.add_subparsers(dest="command", required=True)

    def add(name, func, minutes=None, runs=True):
        p = sub.add_parser(name)
        p.set_defaults(func=func)
        if runs:
            p.add_argument("--run", type=Path, required=True)
            p.add_argument("--repo", type=Path, required=True)
        if minutes:
            p.add_argument("--minutes", type=int, default=minutes)
        return p

    add("probe", cmd_probe, runs=False)
    add("plan", cmd_plan, 30)
    p = add("lock", cmd_lock)
    p.add_argument("--spec", type=Path, required=True)
    p.add_argument("--done", required=True, help="work id of the locked build contract, from donectl status")
    p.add_argument("--risk", choices=["normal", "high"], required=True, help="high: both models must attack")
    p.add_argument("--leave-open", action="append", default=[], help="judging file or folder the spec says must change")
    p.add_argument("--protect", action="append", required=True, help="file, folder or glob the builder may not change")
    p.add_argument("--allow-new", action="append", default=[], help="glob for new files allowed inside protected folders")
    p.add_argument("--screen", choices=["yes", "no"], required=True, help="does this change anything a person sees?")
    p = add("build", cmd_build, 120)
    p.add_argument("--goal", type=Path, required=True)
    p.add_argument("--effort", default="persistent", choices=["medium", "high", "xhigh", "max", "persistent"])
    add("challenge", cmd_challenge, 45)
    p = add("look", cmd_look, 15)
    p.add_argument("--video", type=Path, required=True)
    p.add_argument("--ask", required=True)
    add("finish", cmd_finish)
    add("adopt", cmd_adopt).add_argument("--part", action="append", type=Path, required=True)
    a = top.parse_args(argv)
    code = 0
    try:
        if getattr(a, "minutes", 1) < 1:
            raise missing("--minutes must be at least 1")
        if hasattr(a, "run"):
            a.run = a.run.expanduser().resolve()
            if a.run.is_relative_to(root_of(a.repo)):
                raise failed("the run folder must be outside the repository")
            if a.command == "adopt":  # the one command that starts a folder
                a.run.mkdir(parents=True, exist_ok=True)
            if not a.run.is_dir():
                raise missing(f"no run folder at {a.run}")
        out = {"result": "PASS", "command": a.command, **a.func(a)}
    except Stop as exc:
        code = exc.code
        out = {"result": "FAIL" if code == 1 else "MISSING", "command": a.command, "reason": str(exc)}
    except Exception as exc:  # an unexpected crash is never evidence
        code, out = 2, {"result": "MISSING", "command": a.command, "reason": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
