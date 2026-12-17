"""Trace an uncached consumer build. Fail closed on missing tooling or evidence."""
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = {"build.py", "python3", "curl", "goosew", "wtime-aot", "wtime-aot.elf",
         "stat", "chmod", "mv", "rm", "timeout"}


def static_elf(path):
    elf = path.read_bytes()
    if elf[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<HH", elf, 16) != (2, 62):
        raise SystemExit(f"unexpected ELF header in {path}")
    offset, = struct.unpack_from("<Q", elf, 32)
    size, count = struct.unpack_from("<HH", elf, 54)
    types = {struct.unpack_from("<I", elf, offset + i*size)[0] for i in range(count)}
    if 1 not in types or not types.isdisjoint({2, 3}):
        raise SystemExit(f"missing LOAD or present INTERP/DYNAMIC segments in {path}")


def check_trace(log):
    seen = set()
    for line in log.read_text().splitlines():
        if "execveat(" in line:
            raise SystemExit(f"unclassified exec: {line}")
        executable = re.search(r'\bexecve\("([^"]+)"', line)
        if executable:
            seen.add(Path(executable[1]).name)
        if re.search(r'\bopen(?:at2?)?\(.*"[^"]+\.(?:a|o|obj|c|cc|cpp|s|S)"', line):
            raise SystemExit(f"unexpected native build input: {line}")
    if seen - TOOLS or not {"goosew", "wtime-aot", "wtime-aot.elf"} <= seen:
        raise SystemExit(f"unexpected tool set {sorted(seen)}")
    return seen


def audit(source, verify=None, *, large_host=False):
    with tempfile.TemporaryDirectory() as work:
        out = Path(work)
        for archive in (ROOT / "build").glob("*.tar.gz"):
            (out / archive.name).symlink_to(archive)
        log = out / "calls"
        env = dict(os.environ, BUILD_OUT=work, GOOSEW_DAEMON="0")
        start = time.monotonic()
        subprocess.run(["strace", "-f", "-qq", "-s", "1024", "-e",
                        "trace=execve,execveat,open,openat,openat2", "-o", log,
                        "./build.py", *(["--large-host"] if large_host else []), source], cwd=ROOT, env=env, check=True, timeout=240)
        elapsed = time.monotonic() - start
        seen = check_trace(log)
        stem = "store_runner" if source == "--native-runner" else Path(source).stem
        wasm = (out / (stem + ".wasm")).read_bytes()
        if wasm[:8] != b"\0asm\1\0\0\0":
            raise SystemExit("missing direct Wasm")
        elf = out / (stem + ".elf")
        static_elf(elf)
        print(f"{stem}: traced cold build {elapsed:.3f}s, {len(wasm)} Wasm bytes, "
              f"{elf.stat().st_size} ELF bytes, tools {sorted(seen)}")
        if verify is not None:
            verify(elf)


if __name__ == "__main__":
    audit(sys.argv[1] if len(sys.argv) > 1 else "src/loopback.goose")
