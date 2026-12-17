"""Shared, traced native build for isolated direct DD consumer tests."""
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from dd import ROOT, prepare

sys.path.insert(0, str(ROOT / "tests"))
from audit import static_elf


def compile_and_audit(work, restart=False, *, bridge=False, event=False, event_stage=None):
    if event_stage is not None and not event:
        raise ValueError("event stage requires the native event selector")
    if not restart:
        prepare(work)
    if event:
        import test_event as ev
        fixture = work / "fixture"
        fixture.mkdir()
        src = ev.full_dd.sources(fixture)
        ev.dd.install_tcp(src)
        if event_stage is None:
            ev.event_loop.stage(src, ev.LOADER, native=True, uuid=True)
        elif event_stage(ev, src) != src / "event_server.goose":
            raise ValueError("unexpected staged DD entry point")
    trace = work / "compile.trace"
    start = time.monotonic()
    subprocess.run(["strace", "-qq", "-f", "-e", "trace=execve,execveat,open,openat,openat2",
                    "-s", "1024", "-o", trace, sys.executable, ROOT / "integration/native_build.py", work,
                    *(["--restart"] if restart else ["--bridge"] if bridge else ["--event"] if event else [])],
                   env=dict(os.environ, GOOSEW_DAEMON="0"), timeout=300, check=True)
    seen = check_compiler(trace)
    wasm = work / "native.wasm"
    elf = work / "native.elf"
    if wasm.read_bytes()[:8] != b"\0asm\1\0\0\0":
        raise AssertionError("missing direct module")
    static_elf(elf)
    print("DD native guest host", f"cold {time.monotonic()-start:.3f}s", wasm.stat().st_size,
          "Wasm bytes", elf.stat().st_size, "ELF bytes", sorted(seen))
    return elf


def check_compiler(trace):
    seen = set()
    for line in trace.read_text().splitlines():
        if "execveat(" in line or re.search(r'\bopen(?:at2?)?\(.*"[^"]+\.(?:a|o|obj|c|cc|cpp|s|S)"', line):
            raise AssertionError(line)
        match = re.search(r'\bexecve\("([^"]+)"', line)
        if match:
            seen.add(Path(match[1]).name)
    if seen-{"python3", "curl", "goosew", "sh", "mkdir", "wtime-aot", "linker"} or not {
            "goosew", "wtime-aot", "linker"} <= seen:
        raise AssertionError(seen)
    return seen
