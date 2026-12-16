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



@contextlib.contextmanager
def controlled(binary=HOST, directory=None, prefix=()):
    with contextlib.ExitStack() as stack:
        owner, child = socket.socketpair()
        stack.enter_context(owner)
        stack.enter_context(child)
        owner.settimeout(5)
        child.setblocking(False)
        grant = ["--allow-files", "."] if directory else []
        with subprocess.Popen([*prefix, binary, *grant, "--", "--control"], cwd=directory,
                              stdin=child, stdout=subprocess.PIPE) as p:
            child.close()
            try:
                if not select.select([p.stdout], [], [], 5)[0]:
                    raise TimeoutError("no port")
                port = int(p.stdout.readline())
                yield p, port, owner
                owner.close()
                if p.wait(timeout=3) != 0:
                    raise AssertionError("unclean control shutdown")
            finally:
                if p.poll() is None:
                    p.kill()


def package(guest, name="Example", temporary=True):
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "worker.wasm").write_bytes(guest)
        return subprocess.check_output([OUT / "dd_package.elf", "--allow-files", ".", "--",
                                        "package-deploy", name, "worker.wasm", "--public",
                                        *(["--temporary"] if temporary else [])], cwd=d, timeout=5)


def with_clock(fetch, helpers):
    # Add a valid unused DD clock import. Increment defined export
    # indices, so rejection depends on the closed-worker policy.
    section, vec, name = (helpers[k] for k in ("wasm_section", "wasm_vec", "wasm_str"))
    types = b"\x03"+fetch[11:10+fetch[9]]+bytes.fromhex("60 00 01 7e")
    imp = vec([name("dd")+name("now_ms")+bytes([0, 2])])
    tail = fetch[10+fetch[9]:].replace(b"dd_alloc\0\0", b"dd_alloc\0\1")
    tail = tail.replace(b"dd_fetch\0\1", b"dd_fetch\0\2")
    return fetch[:8]+section(1, types)+section(2, imp)+tail


def request_for(body):
    return (b"POST /v1/deploy HTTP/1.1\r\nHost: control\r\nContent-Length: %d\r\n\r\n" % len(body)) + body


def ack(control, status=200):
    with http.client.HTTPResponse(control) as response:
        response.begin()
        if response.status != status:
            raise AssertionError((status, response.status, response.read()))
        return json.loads(response.read())


def public(port, host="Example.fixture.test:80", method="GET", path="/path?q=2"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request(method, path, headers={"Host": host})
        with conn.getresponse() as r:
            return r.status, r.getheader("x-wasm"), r.read()
    finally:
        conn.close()


class DD(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as work:
            dd = prepare(Path(work))
            entry = dd / "src/dd_host.goose"
            pack = dd / "src/dd_package.goose"
            subprocess.run([sys.executable, ROOT / "build.py", pack, entry], check=True, timeout=180)
            subprocess.run([sys.executable, ROOT / "tests/audit.py", pack], check=True, timeout=240)
            subprocess.run([sys.executable, ROOT / "tests/audit.py", entry], check=True, timeout=240)
            helpers = runpy.run_path(dd / "tests/e2e.py")
            cls.handle = helpers["build_pure_wasm_handle_worker"]()
            cls.fetch = helpers["build_pure_wasm_fetch_worker"]()
            cls.clock = with_clock(cls.fetch, helpers)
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

    def test_clock_import(self):
        with controlled() as (_, port, ctrl):
            ctrl.sendall(request_for(package(self.clock)))
            self.assertTrue(ack(ctrl)["ok"])
            self.assertEqual(public(port), (201, "yes", b"wasm-fetch-ok"))

    def test_package_deploy_and_serve(self):
        package_a = package(self.fetch)
        package_b = package(self.handle)
        self.assertEqual(base64.b64decode(json.loads(package_a)["server_modules"][0]["content_base64"]), self.fetch)
        with controlled() as (p, port, ctrl):
            self.assertEqual(public(port)[0], 404)
            ctrl.sendall(request_for(package_a))
            self.assertEqual(ack(ctrl), dict(ok=True, worker="example", deployment_id="local-1"))
            old = (201, "yes", b"wasm-fetch-ok")
            self.assertEqual(public(port), old)
            self.assertEqual(public(port, method="HEAD"), (201, "yes", b""))
            self.assertEqual(public(port, host="other.fixture.test")[0], 404)
            self.assertEqual(public(port, method="POST", path="/v1/deploy")[0], 404)
            until(lambda: not children(p))
            with socket.create_connection(("127.0.0.1", port), timeout=3) as active:
                active.sendall(b"GET / HTTP/1.1\r\n")
                until(lambda: children(p))
                wire = request_for(package_b)
                ctrl.sendall(wire[:45])
                self.assertEqual(public(port), old)
                ctrl.sendall(wire[45:])
                self.assertEqual(ack(ctrl)["deployment_id"], "local-2")
                self.assertEqual(public(port), (200, None, b"wasm-handle-ok"))
                active.sendall(b"Host: example.fixture.test\r\n\r\n")
                with http.client.HTTPResponse(active) as response:
                    response.begin()
                    self.assertEqual((response.status, response.getheader("x-wasm"), response.read()), old)
            until(lambda: not children(p))

    def test_reject_replacement(self):
        valid = package(self.fetch)
        missing_abi = package(b"\x00asm\x01\x00\x00\x00")
        with controlled() as (p, port, ctrl):
            ctrl.sendall(request_for(valid))
            self.assertTrue(ack(ctrl)["ok"])
            for bad in [package(self.fetch, "-bad"), package(b"not Wasm"), b"{}",
                        json.dumps({**json.loads(valid), "unexpected": 1}).encode(),
                        json.dumps({**json.loads(valid), "temporary": False}).encode(),
                        json.dumps({**json.loads(valid), "config": {"public": False}}).encode(),
                        *([missing_abi]*18)]:
                ctrl.sendall(request_for(bad))
                self.assertEqual(ack(ctrl, 400), {"ok": False})
            self.assertEqual(public(port), (201, "yes", b"wasm-fetch-ok"))
            ctrl.sendall(request_for(valid))
            self.assertEqual(ack(ctrl)["deployment_id"], "local-2")
            until(lambda: not children(p))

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
