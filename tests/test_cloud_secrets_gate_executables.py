#!/usr/bin/env python3
"""Compiled programs are not config files (UNI-4056).

Two refusals on 17/12/2026 were one kind of false alarm: the cloud secrets gate judged a
compiled executable as if it were a settings file.
  (a) `grep` of the GitHub CLI binary was refused as holding a live `gho_`-shaped credential,
      because a program that must recognise its own token formats carries them as strings.
  (b) an ssh command whose remote text named `~/.local/bin/claude` was refused because the
      gate resolved that word against THIS machine's disk, where it is a 329 MB program,
      "too large to scan".

The fix is one change for the kind: a file whose own header says Mach-O or ELF is a program
and is never read as config, and a path inside the text an ssh command sends to another host
is not refused for being unscannable (it is not the file being read).

Every case runs the real hook as a process with a JSON payload and checks the exit code and,
for a refusal, the reason text, so an unrelated refusal cannot pass for the control. Nothing is
executed. No real credential appears anywhere: the token-shaped value is built at run time from
a repeated word ("Fake"), and the files are written into a temporary folder. The big files are
sparse, so they cost no disk.

The negative controls are the point: a text file, a shell script, a headerless binary blob, a
file that only begins with an executable's magic bytes, a Java class and a large text file that
hold the same token-shaped value, or that cannot be scanned, are still refused.
Run against the gate as it was before the fix (GATE_PATH=<old gate>), the PERMIT cases fail.
"""
import atexit
import json
import os
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "hooks", "lib"))
from hook_entry import home_env  # noqa: E402

GATE = os.environ.get("GATE_PATH") or os.path.join(
    os.path.dirname(HERE), "hooks", "PreToolUse", "cloud_secrets_gate.py")
TMP = tempfile.mkdtemp(prefix="gate-executables-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)   # the suite removes its own tree, pass or fail
HOMEDIR = os.path.join(TMP, "home")
WORK = os.path.join(TMP, "work")
BIN = os.path.join(HOMEDIR, ".local", "bin")
for d in (HOMEDIR, WORK, BIN):
    os.makedirs(d, exist_ok=True)

TOKEN = "gho_" + "Fake" * 10          # token-shaped, obviously fake, made at run time
OVER = 65 * 1024 * 1024               # above the gate's 64 MiB scan limit

BLOCK, PERMIT = 2, 0
q = shlex.quote


def write(path, data, size=None):
    with open(path, "wb") as fh:
        fh.write(data)
        if size:
            fh.truncate(size)          # sparse: no disk used
    return path


def macho_header(filetype=2, ncmds=1, sizeofcmds=24):
    """A real 64-bit little-endian Mach-O header plus one load command."""
    head = b"\xcf\xfa\xed\xfe" + struct.pack("<IIIIIII", 0x0100000C, 0, filetype, ncmds, sizeofcmds, 0, 0)
    return head + struct.pack("<II", 0x1B, 24) + b"\0" * 16


def elf_header(kind=3):
    """A real 64-bit little-endian ELF header plus one empty program header (kind 3: shared/PIE; 4: core dump)."""
    ident = b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\0" * 8
    rest = struct.pack("<HHIQQQIHHHHHH", kind, 183, 1, 0, 64, 0, 0, 64, 56, 1, 64, 0, 0)
    return ident + rest + b"\0" * 56


def fat_macho():
    inner = macho_header() + b"\0" * 4000 + b"strings: " + TOKEN.encode() + b"\n"
    offset = 4096
    table = b"\xca\xfe\xba\xbe" + struct.pack(">I", 1) + struct.pack(">IIIII", 0x0100000C, 0, offset, len(inner), 14)
    return table.ljust(offset, b"\0") + inner


def fat_wide(slices):
    """A 64-bit-offset fat Mach-O with `slices` thin programs; 16 slices need a 520-byte table."""
    thin = macho_header() + b"\0" * 64
    table = b"\xca\xfe\xba\xbf" + struct.pack(">I", slices)
    offset = 4096
    body = b""
    for _ in range(slices):
        table += struct.pack(">IIQQII", 0x0100000C, 0, offset + len(body), len(thin), 14, 0)
        body += thin
    return table.ljust(offset, b"\0") + body + b"\0" * 64 + b"compiled-in pattern: " + TOKEN.encode() + b"\n"


def fat_overrun():
    """A fat header whose one slice claims bytes beyond the end of the file."""
    table = b"\xca\xfe\xba\xbe" + struct.pack(">I", 1) + struct.pack(">IIIII", 0x0100000C, 0, 4096, 1000000, 14)
    return table.ljust(4096, b"\0") + macho_header() + b"\0" * 64 + b"compiled-in pattern: " + TOKEN.encode() + b"\n"


def with_token(head, gap=2048):
    return head + b"\0" * gap + b"compiled-in pattern: " + TOKEN.encode() + b"\n"


# programs that carry the token-shaped string, exactly as a CLI that knows its own formats would
GH = write(os.path.join(BIN, "gh"), with_token(macho_header()))
ELF = write(os.path.join(BIN, "elfprog"), with_token(elf_header()))
FAT = write(os.path.join(BIN, "fatprog"), fat_macho())
FAT16 = write(os.path.join(BIN, "fat16"), fat_wide(16))
FAT_OVERRUN = write(os.path.join(WORK, "fatoverrun.dat"), fat_overrun())
CORE = write(os.path.join(WORK, "core.dat"), with_token(elf_header(4)))       # a core dump holds process memory
FAT17 = write(os.path.join(WORK, "fat17.dat"), fat_wide(17))      # more slices than any real program has
CLAUDE = write(os.path.join(BIN, "claude"), macho_header(), OVER)       # (b): a 65 MiB program
# files that must still be refused
TEXT = write(os.path.join(WORK, "notes.txt"), b"personal access note\n" + TOKEN.encode() + b"\n")
SCRIPT = write(os.path.join(WORK, "deploy.sh"), b"#!/bin/sh\nexport GH_TOKEN=" + TOKEN.encode() + b"\n")
BLOB = write(os.path.join(WORK, "blob.bin"), b"\x00\x01\x02\x03" * 64 + TOKEN.encode() + b"\n")
MAGIC_ONLY = write(os.path.join(WORK, "magic.dat"), b"\xcf\xfa\xed\xfe" + b" secret " + TOKEN.encode() + b"\n")
BAD_TYPE = write(os.path.join(WORK, "badtype.dat"), with_token(macho_header(filetype=99)))
JAVA = write(os.path.join(WORK, "Thing.class"), b"\xca\xfe\xba\xbe\x00\x00\x00\x34" + b"\0" * 64 + TOKEN.encode())
ELF_MAGIC_ONLY = write(os.path.join(WORK, "elfmagic.dat"), b"\x7fELF" + b" pasted " + TOKEN.encode() + b"\n")
BIGTEXT = write(os.path.join(WORK, "bigtext.log"), b"plain text log\n", OVER)  # 65 MiB, not a program
PLAIN = write(os.path.join(WORK, "plain.txt"), b"nothing of interest\n")
HOMETEXT = write(os.path.join(HOMEDIR, "creds.txt"), b"token " + TOKEN.encode() + b"\n")


def run(command, cwd=WORK, tool="Bash", file_path=None):
    tool_input = {"command": command} if tool == "Bash" else {"file_path": file_path}
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": cwd}
    done = subprocess.run([sys.executable, GATE], input=json.dumps(payload), text=True,
                          capture_output=True, env=dict(os.environ, **home_env(HOMEDIR)),
                          cwd=cwd, timeout=60)
    return done.returncode, done.stderr + done.stdout


VENDOR_1 = "contains a vendor credential (line 1)"
VENDOR_2 = "contains a vendor credential (line 2)"

# (want exit, reason fragment for a refusal, label, tool, command or path)
CASES = [
    # --- (a) a program that carries token-shaped strings is not a credential store -----------
    (PERMIT, "", "(a) grep of the GitHub CLI binary", "Bash", f"grep -c gho_ {q(GH)}"),
    (PERMIT, "", "(a) grep by the ~ path, as it was run", "Bash", "grep -c gho_ ~/.local/bin/gh"),
    (PERMIT, "", "(a) grep -a of the binary (the strings are program text, not config)", "Bash", f"grep -a gho_ {q(GH)}"),
    (PERMIT, "", "(a) ELF program", "Bash", f"grep -c gho_ {q(ELF)}"),
    (PERMIT, "", "(a) fat Mach-O program", "Bash", f"grep -c gho_ {q(FAT)}"),
    (PERMIT, "", "(a) wide fat Mach-O with the most slices (16)", "Bash", f"grep -c gho_ {q(FAT16)}"),
    (PERMIT, "", "(a) the Read tool on a program", "Read", GH),
    # --- (b) a program too large to scan, and a path in an ssh command's remote text ---------
    (PERMIT, "", "(b) grep of a 65 MiB program", "Bash", f"grep -c x {q(CLAUDE)}"),
    (PERMIT, "", "(b) ssh whose remote text names the big program",
     "Bash", "ssh -o ConnectTimeout=10 mini 'ls ~/.local/bin/claude'"),
    (PERMIT, "", "(b) ssh that runs the big program remotely", "Bash", "ssh mini '~/.local/bin/claude --version'"),
    (PERMIT, "", "(b) ssh, unquoted remote words", "Bash", "ssh mini ls ~/.local/bin/claude"),
    (PERMIT, "", "(b) ssh whose remote text names a big text file that is not the one being read",
     "Bash", f"ssh mini 'ls {BIGTEXT}'"),
    # --- negative controls: the same value or the same size in anything that is not a program --
    (BLOCK, VENDOR_2, "text file holding the token", "Bash", f"grep note {q(TEXT)}"),
    (BLOCK, VENDOR_2, "cat of the text file", "Bash", f"cat {q(TEXT)}"),
    (BLOCK, VENDOR_2, "shell script holding the token", "Bash", f"grep export {q(SCRIPT)}"),
    (BLOCK, VENDOR_1, "binary blob with no executable header", "Bash", f"grep -a x {q(BLOB)}"),
    (BLOCK, VENDOR_1, "file that only begins with the Mach-O magic", "Bash", f"grep -a x {q(MAGIC_ONLY)}"),
    (BLOCK, VENDOR_1, "Mach-O header with an impossible file type", "Bash", f"grep -a x {q(BAD_TYPE)}"),
    (BLOCK, VENDOR_1, "Java class file (shares the fat Mach-O magic)", "Bash", f"grep -a x {q(JAVA)}"),
    (BLOCK, VENDOR_1, "file that only begins with the ELF magic", "Bash", f"grep -a x {q(ELF_MAGIC_ONLY)}"),
    (BLOCK, VENDOR_1, "fat table claiming 17 slices", "Bash", f"grep -a x {q(FAT17)}"),
    (BLOCK, VENDOR_1, "fat slice that runs past the end of the file", "Bash", f"grep -a x {q(FAT_OVERRUN)}"),
    (BLOCK, VENDOR_1, "ELF core dump (type 4, process memory)", "Bash", f"grep -a x {q(CORE)}"),
    (BLOCK, VENDOR_2, "the Read tool on the text file", "Read", TEXT),
    (BLOCK, "too large to scan", "big text file read locally", "Bash", f"cat {q(BIGTEXT)}"),
    (BLOCK, "too large to scan", "big text file searched locally", "Bash", f"grep x {q(BIGTEXT)}"),
    # --- ssh: a real token in a local text file named in the remote text is still refused ----
    (BLOCK, VENDOR_1, "ssh remote text naming a local text file with a token",
     "Bash", f"ssh mini 'cat {HOMETEXT}'"),
    (BLOCK, VENDOR_1, "ssh remote text naming it by ~", "Bash", "ssh mini 'cat ~/creds.txt'"),
    (BLOCK, VENDOR_2, "ssh, a local file fed by redirect", "Bash", f"ssh mini 'cat' < {q(TEXT)}"),
    (BLOCK, VENDOR_2, "ssh, a local file named before the host (an ssh option)", "Bash",
     f"ssh -F {q(TEXT)} mini true"),
    (BLOCK, "too large to scan", "ssh, a big local file as the value of a second option", "Bash",
     f"ssh -i {q(PLAIN)} -F {q(BIGTEXT)} mini true"),
    (BLOCK, "too large to scan", "ssh, a big local file fed by redirect", "Bash", f"ssh mini 'cat' < {q(BIGTEXT)}"),
]

# the classifier answers a plain True or False for every supported format (review: _elf returned an int)
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("gate_under_test", GATE)
_gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_gate)
fails = 0
if hasattr(_gate, "is_compiled_program"):
    from pathlib import Path  # noqa: E402
    for label, path, want in (("core dump", CORE, False), ("fat overrun", FAT_OVERRUN, False), ("Mach-O", GH, True), ("ELF", ELF, True), ("fat", FAT, True), ("wide fat", FAT16, True),
                              ("text", TEXT, False), ("blob", BLOB, False), ("Java class", JAVA, False),
                              ("17-slice fat", FAT17, False)):
        got = _gate.is_compiled_program(Path(path))
        if got is not want:
            fails += 1
            print(f"FAIL is_compiled_program({label}) returned {got!r}, want {want!r}")
for want, fragment, label, tool, target in CASES:
    code, text = run(target) if tool == "Bash" else run("", tool=tool, file_path=target)
    shown = target.replace(TMP, "<tmp>")
    if want == BLOCK and ("gho_" in text or "FakeFake" in text):
        fails += 1
        print(f"FAIL {label}: diagnostic exposed part of the synthetic token")
        continue
    if code != want:
        fails += 1
        print(f"FAIL {label}: want exit {want}, got {code} for {shown!r}: {text.strip()[:140]!r}")
    elif want == BLOCK and fragment not in text:
        fails += 1
        print(f"FAIL {label}: refused, but not for the expected reason {fragment!r}: {text.strip()[:160]!r}")

print(f"{len(CASES)} gate cases run, {fails} failures")
sys.exit(1 if fails else 0)
