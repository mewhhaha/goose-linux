"""Run DD's own Wasm fixtures through an isolated TCP + HTTP + guest host."""
import base64
import concurrent.futures
import contextlib
import http.client
import json
from pathlib import Path
import runpy
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from dd import OUT, ROOT, prepare

HOST = OUT / "dd_host.elf"


def children(p):
    if p.poll() is not None:
        raise AssertionError(f"host exited unexpectedly {p.returncode}")
    # /proc/PID/task/PID/children depends on CONFIG_CHECKPOINT_RESTORE.
    # stat also lists unreaped zombies, including clone children.
    result = []
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = path.read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if int(fields[1]) == p.pid:
            result.append(path.parent.name)
    return result


def until(predicate, seconds=3):
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("timed out waiting for host lifecycle event")


@contextlib.contextmanager
def serve(guest):
    with subprocess.Popen([HOST], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
        try:
            p.stdin.write(guest)
            p.stdin.close()
            if not select.select([p.stdout], [], [], 5)[0]:
                raise AssertionError("host startup timed out")
            port = int(p.stdout.readline())
            yield p, port
            if p.poll() is None:
                p.terminate()
            if p.wait(timeout=3) != 0:
                raise AssertionError("unclean process exit")
        finally:
            if p.poll() is None:
                p.kill()


def invoke(port, body, chunked=False):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        conn.request("POST", "/invoke", [body[:1], body[1:]] if chunked else body,
                     encode_chunked=chunked)
        response = conn.getresponse()
        if response.status != 200:
            raise AssertionError(response.status)
        return json.loads(response.read())
    finally:
        conn.close()


class DD(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as work:
            dd = prepare(Path(work))
            entry = dd / "src/dd_host.goose"
            subprocess.run([sys.executable, ROOT / "build.py", entry], check=True, timeout=180)
            subprocess.run([sys.executable, ROOT / "tests/audit.py", entry], check=True, timeout=240)
            helpers = runpy.run_path(dd / "tests/e2e.py")
            cls.handle = helpers["build_pure_wasm_handle_worker"]()
            cls.fetch = helpers["build_pure_wasm_fetch_worker"]()
            # Independent echo variant. Return (len << 32) | pointer, so
            # successful results depend on all bytes written to guest memory.
            section, vec, leb = (helpers[k] for k in ("wasm_section", "wasm_vec", "leb_u32"))
            alloc = bytes.fromhex("00 41 80 02 0b")
            echo = bytes.fromhex("00 20 01 ad 42 20 86 20 00 ad 84 0b")
            prelude = cls.handle[:cls.handle.index(b"\x0a", cls.handle.index(b"dd_handle")+9)]
            def worker(body):
                return prelude + section(10, vec([leb(len(fn))+fn for fn in (alloc, body)]))
            cls.echo = worker(echo)
            cls.trap = worker(bytes.fromhex("00 00 0b"))  # unreachable

    def test_dd_fixtures(self):
        for guest, status, result in [(self.fetch, 201, b"wasm-fetch-ok"),
                                      (self.handle, 200, b"wasm-handle-ok")]:
            with serve(guest) as (p, port):
                self.assertNotIn(".so", Path(f"/proc/{p.pid}/maps").read_text())
                response = invoke(port, b"payload", True)
                self.assertEqual(response["status"], status)
                self.assertEqual(base64.b64decode(response["body_b64"]), result)
                if status == 201:
                    self.assertEqual(response["headers"], [["x-wasm", "yes"]])
                until(lambda: not children(p))

    def test_concurrent_echo_and_cleanup(self):
        with serve(self.echo) as (p, port):
            fds = Path(f"/proc/{p.pid}/fd")
            initial = len(list(fds.iterdir()))
            def echo(i):
                body = bytes([i]) * (32768 if i % 2 else 123)
                response = invoke(port, body, i % 3 == 0)
                self.assertEqual(base64.b64decode(response["body_b64"]), body)
            start = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(12) as pool:
                list(pool.map(echo, range(64)))
            print(f"64 HTTP guest invocations in {time.monotonic()-start:.3f}s")
            until(lambda: not children(p))
            self.assertEqual(len(list(fds.iterdir())), initial)

    def test_timeout_and_shutdown(self):
        with serve(self.handle) as (p, port):
            with socket.create_connection(("127.0.0.1", port), timeout=3) as stalled:
                started = time.monotonic()
                stalled.sendall(b"POST /invoke HTTP/1.1\r\n")
                until(lambda: children(p))
                self.assertEqual(invoke(port, b"live")["status"], 200)
                self.assertEqual(stalled.recv(1), b"")
                self.assertGreater(time.monotonic()-started, 0.8)
                until(lambda: not children(p))
            with socket.create_connection(("127.0.0.1", port), timeout=3) as stalled:
                until(lambda: children(p))
                pid = children(p)[0]
                p.send_signal(signal.SIGINT)
                self.assertEqual(p.wait(timeout=2), 0)
                self.assertFalse(Path(f"/proc/{pid}").exists())
                self.assertEqual(stalled.recv(1), b"")

    def test_trap_isolated(self):
        with serve(self.trap) as (p, port):
            for _ in range(2):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    conn.request("POST", "/invoke", b"trap")
                    self.assertEqual(conn.getresponse().status, 500)
                finally:
                    conn.close()
                until(lambda: not children(p))

    def test_bad_guest_rejected(self):
        p = subprocess.run([HOST], input=b"not a wasm module", capture_output=True, timeout=3)
        self.assertEqual(p.returncode, 2)
        self.assertFalse(p.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
