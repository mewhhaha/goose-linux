"""DD poll loop, connection pool, scheduler and suspended Scriptw guest."""
from contextlib import contextmanager
from dataclasses import dataclass
import http.client
import os
from pathlib import Path
import random
import runpy
import select
import signal
import socket
import struct
import subprocess
import tempfile
import time

import dd
import event_loop
import full_dd

audit = runpy.run_path(dd.ROOT / "tests/audit.py")["audit"]
LOADER = '''fn load_routes() -> bool {
    var data: u8[>..] = [];
    read_stdin(data);
    return register("fixture",data,true);
}'''
BLOCK = random.Random(42).randbytes(32768)
FIRST = b"first\n"
TAIL = "second 猫\n".encode()


def javascript(work):
    # Real DD e2e branches, including the empty enqueue and bogus Content-Length.
    tests = (work / ("dd-"+dd.REV) / "tests/e2e.py").read_text()
    stream = event_loop.block(tests[tests.index('    if (req.url.endsWith("/binary")) {'):],
                              '    if (req.url.endsWith("/stream")) {',
                              '    if (req.url.endsWith("/reject"))')
    return ("""export default {async fetch(req) {
    if (req.url.endsWith("/bulk")) {
      const bytes = new Uint8Array(await req.arrayBuffer());
      let n = 8;
      return new Response(new ReadableStream({
        pull(controller) {
          if (n === 0) { controller.close(); return; }
          n--;
          controller.enqueue(bytes);
        }
      }), {headers: {"Content-Type":"text/plain"}});
    }
    if (req.url.endsWith("/oversize")) {
      return new Response(new Uint8Array(50000));
    }
""" + stream + 'return new Response("fallback");}}').encode()


@dataclass
class Stats:
    served: int
    started: int
    emitted: int
    timers: int
    waits: int
    parallel: int
    cancelled: int
    peak: int


@contextmanager
def server(elf, source, count, deadline=12000, cwd=None, *, stderr=None):
    with subprocess.Popen([elf, *(["--allow-files", ".", "--"] if cwd else []), str(count), str(deadline)], cwd=cwd, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=stderr, start_new_session=True) as p:
        try:
            p.stdin.write(source)
            p.stdin.close()
            assert select.select([p.stdout], [], [], 30)[0], "startup timeout"
            line = p.stdout.readline()
            assert line, ("startup failed", p.wait(timeout=2))
            port, size = map(int, line.split())
            assert 65536 < size <= 4*48*49152, size
            result = []
            yield port, result
            assert p.wait(timeout=15) == 0, p.returncode
            stats = Stats(*map(int, p.stdout.read().split()))
            print(stats, flush=True)
            assert stats.served == count
            result.append(stats)
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)


def request(port, path, encoding="identity", body=b"", host="fixture.example.com", slow=False):
    s = socket.socket()
    try:
        if slow:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
        s.settimeout(20)
        s.connect(("127.0.0.1", port))
        method = "POST" if body else "GET"
        s.sendall((f"{method} /{path} HTTP/1.1\r\nHost: {host}\r\nAccept-Encoding: {encoding}\r\n"
                   f"Connection: close\r\nContent-Length: {len(body)}\r\n\r\n").encode()+body)
        return s
    except BaseException:
        s.close()
        raise


def response(sock, status=200):
    reply = http.client.HTTPResponse(sock)
    reply.begin()
    assert reply.status == status, (reply.status, reply.read()[:160])
    return reply


def read(port, path, status=200, **kwargs):
    with request(port, path, **kwargs) as s, response(s, status) as r:
        return r.read()


def verify(elf, source):
    with server(elf, source, 10) as (port, result):
        assert read(port, "healthz") == b'{"ok":true}'
        read(port, "stream", 404, host="unknown.example.com")
        with request(port, "stream", host="FIXTURE.example.com:80") as s, response(s) as r:
            assert r.chunked and r.getheader("X-Stream") == "yes" and not r.getheader("Content-Length")
            assert r.read(len(FIRST)) == FIRST
            start = time.monotonic()
            assert r.read() == TAIL
            assert time.monotonic()-start >= .07, "buffered until the last chunk"
        with request(port, "bulk", body=BLOCK, slow=True) as s, response(s) as r:
            time.sleep(.3)
            assert read(port, "stream") == FIRST+TAIL
            assert read(port, "healthz") == b'{"ok":true}'
            assert r.read() == BLOCK*8
        try:
            read(port, "broken")
        except http.client.IncompleteRead as exc:
            assert exc.partial == b"partial"
        else:
            raise AssertionError("guest error sent a successful terminator")
        with request(port, "bulk", body=BLOCK, slow=True) as s, response(s) as r:
            assert r.read(1) == BLOCK[:1]
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        read(port, "oversize", 500)
        assert read(port, "ok") == b"fallback"
    stats, = result
    assert stats.waits and stats.timers >= 2 and stats.parallel >= 2 and stats.cancelled
    assert 0 < stats.peak <= 65536
    # Expire while a parked writer owns a chunk. Leave the window closed.
    with server(elf, source, 2, 3500) as (port, result):
        with request(port, "bulk", body=BLOCK, slow=True) as s, response(s) as r:
            time.sleep(3.7)
            try:
                r.read()
            except http.client.IncompleteRead as exc:
                assert len(exc.partial) < len(BLOCK)*8
            else:
                raise AssertionError("deadline lost to a blocked write")
        assert read(port, "ok") == b"fallback"
    stats, = result
    assert stats.waits and stats.cancelled and stats.emitted < 8


def main():
    if not __debug__:
        raise SystemExit("requires Python assertions")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        src = full_dd.sources(work)
        dd.install_tcp(src)
        entry = event_loop.stage(src, LOADER)
        audit(entry, lambda elf: verify(elf, javascript(work)), large_host=True)


if __name__ == "__main__":
    main()
