"""Exercise wtime's trusted Store loader on fresh native images only."""
import hashlib
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import time

from audit import audit


def section(tag, data):
    # All fields in these two independently assembled modules fit one ULEB byte.
    if len(data) >= 128:
        raise ValueError("fixture requires multi-byte section length")
    return bytes([tag, len(data)]) + data


def name(data):
    return bytes([len(data)]) + data


def guest(loop):
    wasm = b"\0asm\x01\0\0\0"
    wasm += section(1, bytes.fromhex("0260000060017f00"))  # ()->(), (i32)->()
    wasm += section(2, b"\x01" + name(b"wasi_snapshot_preview1") + name(b"proc_exit") + b"\x00\x01")
    wasm += section(3, bytes.fromhex("0100"))
    wasm += section(5, bytes.fromhex("010001"))
    wasm += section(7, b"\x02" + name(b"_start") + b"\x00\x01" + name(b"memory") + b"\x02\x00")
    # loop { br 0 } or proc_exit(37)
    body = bytes.fromhex("0003400c000b0b" if loop else "00412510000b")
    return wasm + section(10, b"\x01" + name(body))


def image_check(data, source):
    if (data[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<HH", data, 16) != (3, 62)
            or data[-8:] != b"WTMS0003" or hashlib.sha256(source).digest() not in data):
        raise AssertionError("unexpected Store image or missing source digest")
    offset, = struct.unpack_from("<Q", data, 32)
    size, count = struct.unpack_from("<HH", data, 54)
    tags = set()
    for i in range(count):
        tag, flags, pos, _, _, length = struct.unpack_from("<IIQQQQ", data, offset+i*size)
        tags.add(tag)
        if tag == 2:  # Store ELF has a dynamic table but no DT_NEEDED libraries.
            for at in range(pos, pos+length, 16):
                key, = struct.unpack_from("<Q", data, at)
                if key == 1:
                    raise AssertionError("dynamic library dependency in guest")
    if 3 in tags or 1 not in tags:
        raise AssertionError("unexpected guest ELF segments")


def exercise(elf):
    for loop in (False, True):
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work)
            source = guest(loop)
            path = directory / "guest.wasm"
            path.write_bytes(source)
            cmd = [elf, "--allow-files", ".", "--"]
            flags = ["--epoch"] if loop else []
            start = time.monotonic()
            subprocess.run([*cmd, "compile", *flags, path.name, "-o", "guest.cwasm"],
                           cwd=work, check=True, timeout=10)
            compile_time = time.monotonic() - start
            data = (directory / "guest.cwasm").read_bytes()
            image_check(data, source)
            path.unlink()  # execution must use the generated image
            denied = subprocess.run([*cmd, "guest.cwasm"], cwd=work, capture_output=True, timeout=5)
            if denied.returncode != 1 or b"requires `--allow-precompiled`" not in denied.stderr:
                raise AssertionError(denied)
            flags = ["--epoch-ms", "80"] if loop else []
            start = time.monotonic()
            run = subprocess.run(["strace", "-f", "-qq", "-o", "trace", "-e",
                                  "trace=mprotect,munmap,execve,open,openat,openat2",
                                  *cmd, "--allow-precompiled", *flags, "guest.cwasm"],
                                 cwd=work, timeout=5, capture_output=True)
            elapsed = time.monotonic() - start
            if loop:
                if run.returncode != 1 or b"execution interrupted" not in run.stderr:
                    raise AssertionError(run)
            elif run.returncode != 37:
                raise AssertionError(run)
            trace = (directory / "trace").read_text()
            rx = re.search(r"mprotect\((0x[0-9a-f]+), \d+, PROT_READ\|PROT_EXEC\)\s+= 0", trace)
            if not rx or trace.count("execve(") != 1 or ".so" in trace:
                raise AssertionError("missing native code mapping or unexpected external runtime")
            address = int(rx[1], 16)
            releases = re.findall(r"munmap\((0x[0-9a-f]+), (\d+)\)\s+= 0", trace[rx.end():])
            if not any(int(p, 16) <= address < int(p, 16)+int(n) for p, n in releases):
                raise AssertionError("guest code mapping was not released")
            print("loop" if loop else "exit", len(data), "bytes",
                  f"compile {compile_time:.3f}s, traced run {elapsed:.3f}s, status {run.returncode}")


if __name__ == "__main__":
    audit("--native-runner", exercise)
