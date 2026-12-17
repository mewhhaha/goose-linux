"""Opt-in closed DD fetch workers through the actual native guest driver."""
import concurrent.futures
import os
from pathlib import Path
import re
import runpy
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from dd import ROOT, REV, prepare
from test_dd import controlled, package, public, request_for, ack, children, until, with_clock

sys.path.insert(0, str(ROOT / "tests"))
from audit import static_elf


def compile_and_audit(work, restart=False, *, bridge=False, event=False):
    if not restart:
        prepare(work)
    if event:
        import test_event as ev
        fixture = work / "fixture"
        fixture.mkdir()
        src = ev.full_dd.sources(fixture)
        ev.dd.install_tcp(src)
        ev.event_loop.stage(src, ev.LOADER, native=True, uuid=True)
    trace = work / "compile.trace"
    start = time.monotonic()
    subprocess.run(["strace", "-qq", "-f", "-e", "trace=execve,execveat,open,openat,openat2",
                    "-s", "1024", "-o", trace, sys.executable, ROOT / "integration/native_build.py", work,
                    *(["--restart"] if restart else ["--bridge"] if bridge else ["--event"] if event else [])],
                   env=dict(os.environ, GOOSEW_DAEMON="0"), timeout=300, check=True)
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
    wasm = work / "native.wasm"
    elf = work / "native.elf"
    if wasm.read_bytes()[:8] != b"\0asm\1\0\0\0":
        raise AssertionError("missing direct module")
    static_elf(elf)
    print("DD native guest host", f"cold {time.monotonic()-start:.3f}s", wasm.stat().st_size,
          "Wasm bytes", elf.stat().st_size, "ELF bytes", sorted(seen))
    return elf


def replace_fetch(wasm, helpers, body):
    leb, vec, section = [helpers[k] for k in ["leb_u32", "wasm_vec", "wasm_section"]]
    at = wasm.index(b"\x0a", wasm.index(b"dd_fetch")+8)
    alloc = bytes.fromhex("00 41 80 02 0b")
    code = section(10, vec([leb(len(x))+x for x in (alloc, body)]))
    return wasm[:at] + code + wasm[at+2+wasm[at+1]:]


class NativeDD(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.work = Path(tmp.name)
        cls.elf = compile_and_audit(cls.work)
        dd = cls.work / ("dd-"+REV)
        subprocess.run([ROOT / "build.py", dd / "src/dd_package.goose"], check=True, timeout=180)
        helpers = runpy.run_path(dd / "tests/e2e.py")
        fetch = helpers["build_pure_wasm_fetch_worker"]()
        cls.fetch = package(fetch)
        cls.handle = package(helpers["build_pure_wasm_handle_worker"]())
        cls.clock = package(with_clock(fetch, helpers))
        cls.loop = package(replace_fetch(fetch, helpers, bytes.fromhex("00 03 40 0c 00 0b 00 0b")))
        cls.trap = package(replace_fetch(fetch, helpers, bytes.fromhex("00 00 0b")))
        # Copy request.method[0] into the fixture's response body, preserving
        # the stock return value. This requires the actual guest memory write.
        original = fetch.index(bytes.fromhex("00 42"), fetch.index(b"dd_fetch"))
        code = fetch[original+1:original+fetch[original-1]]
        cls.echo = package(replace_fetch(fetch, helpers,
                           bytes.fromhex("00 41 dd 00 20 00 2d 00 10 3a 00 00")+code))

    def deploy(self, ctrl, body, status=200):
        ctrl.sendall(request_for(body))
        self.assertEqual(ack(ctrl, status)["ok"], status == 200)

    def test_native(self):
        log = self.work / "runtime"
        prefix = ["strace", "-ff", "-qq", "-o", log, "-e",
                  "trace=mprotect,munmap,execve,execveat,open,openat,openat2"]
        with controlled(self.elf, prefix=prefix) as (_, port, ctrl):
            for data, expected in [(self.fetch, 201), (self.trap, 500), (self.loop, 500), (self.fetch, 201)]:
                self.deploy(ctrl, data)
                result = public(port)
                self.assertEqual(result[0], expected)
                if expected == 201:
                    self.assertEqual(result, (201, "yes", b"wasm-fetch-ok"))
        executions = 0
        native = 0
        for path in self.work.glob("runtime.*"):
            trace = path.read_text()
            executions += trace.count("execve(")
            self.assertNotIn("execveat(", trace)
            self.assertNotIn(".so", trace)
            rx = re.search(r"mprotect\((0x[0-9a-f]+), \d+, PROT_READ\|PROT_EXEC\)\s+= 0", trace)
            if not rx:
                continue
            address = int(rx[1], 16)
            releases = re.findall(r"munmap\((0x[0-9a-f]+), (\d+)\)\s+= 0", trace[rx.end():])
            self.assertTrue(any(int(p, 16) <= address < int(p, 16)+int(n) for p, n in releases))
            native += 1
        self.assertEqual((executions, native), (1, 4))

    def test_lifecycle(self):
        with controlled(self.elf) as (p, port, ctrl):
            self.deploy(ctrl, self.echo)
            self.deploy(ctrl, self.handle, 400)
            self.deploy(ctrl, self.clock, 400)
            started = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                for i, result in enumerate(pool.map(lambda method: public(port, method=method),
                                                    ["GET", "POST"]*8)):
                    self.assertEqual(result, (201, "yes", [b"G", b"P"][i%2]+b"asm-fetch-ok"))
            print("16 native fetch requests", f"{time.monotonic()-started:.3f}s")
            until(lambda: not children(p))
            with socket.create_connection(("127.0.0.1",port), timeout=3) as stalled:
                stalled.sendall(b"GET / HTTP/1.1\r\n")
                until(lambda: children(p))
                self.assertEqual(public(port)[0], 201)
                self.assertEqual(stalled.recv(1), b"")
                until(lambda: not children(p))
            with socket.create_connection(("127.0.0.1",port), timeout=3) as stalled:
                until(lambda: children(p))
                child = children(p)[0]
                p.send_signal(signal.SIGINT)
                self.assertEqual(p.wait(timeout=3), 0)
                self.assertFalse(Path(f"/proc/{child}").exists())
                self.assertEqual(stalled.recv(1), b"")


if __name__ == "__main__":
    unittest.main(verbosity=2)
