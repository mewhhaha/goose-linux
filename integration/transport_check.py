"""Unprivileged socket driver shared by the identity and codec gates."""
from contextlib import contextmanager
import http.client
from pathlib import Path
import random
import select
import socket
import struct
import subprocess
import time


def request(body, mode):
    return (f"POST / HTTP/1.1\r\nHost: fixture.example.com\r\nConnection: close\r\n"
            f"Accept-Encoding: {mode}\r\nContent-Length: {len(body)}\r\n\r\n").encode()+body


def connect(port, slow=False):
    s = socket.socket()
    if slow:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
    s.settimeout(8)
    s.connect(("127.0.0.1", port))
    return s


def read(s, mode):
    with http.client.HTTPResponse(s) as reply:
        reply.begin()
        assert reply.status == 200, reply.status
        assert reply.getheader("Content-Type") == "text/plain"
        assert reply.getheader("Content-Encoding", "identity") == mode, reply.getheaders()
        return reply.read()


def exchange(port, packet, mode, split=False):
    with connect(port) as s:
        if split:
            s.sendall(packet[:13])
            time.sleep(.01)
            packet = packet[13:]
        s.sendall(packet)
        return read(s, mode)


@contextmanager
def serve(elf, count, timeout=5000, inject=False):
    args = [elf, str(count), str(timeout)] + (["replay"] if inject else [])
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            if not select.select([process.stdout], [], [], 10)[0]:
                raise TimeoutError("listener did not open")
            port = int(process.stdout.readline())
            kids = Path(f"/proc/{process.pid}/task/{process.pid}/children")
            pids = kids.read_text().split() if kids.exists() else []
            if not pids:
                for stat in Path("/proc").glob("[0-9]*/stat"):
                    try:
                        if int(stat.read_text().rsplit(")", 1)[1].split()[1]) == process.pid:
                            pids.append(stat.parent.name)
                    except FileNotFoundError:
                        continue
            assert len(pids) == 2
            for pid in pids:
                assert not any(fd.readlink().as_posix().startswith("socket:")
                               for fd in Path(f"/proc/{pid}/fd").iterdir())
            stats = {}
            yield port, stats
            out, err = process.communicate(timeout=8)
            assert process.returncode == 0 and not err, (process.returncode, err[:512])
            assert not any(Path(f"/proc/{pid}").exists() for pid in pids)
            stats.update(zip("count aborted expired cancelled stale paused rejected peak".split(),
                             map(int, out.split()), strict=True))
            assert stats["count"] == count and 0 < stats["peak"] <= 61440, stats
        finally:
            if process.poll() is None:
                process.kill()


def lifecycle(elf, mode, decode, expected):
    rng = random.Random(42)
    data = rng.randbytes(49152)
    packet = request(data, mode)
    other = rng.randbytes(8192)

    def verify_other(port):
        assert decode(exchange(port, request(other, mode), mode), mode) == expected(other)

    with serve(elf, 9, 1200, True) as (port, stats):
        wire = exchange(port, packet, mode, True)
        assert len(wire) > 65536 and decode(wire, mode) == expected(data)
        verify_other(port)
        # A tiny receive window and bounded SO_SNDBUF hold lane zero.
        for action in ("resume", "disconnect", "expire"):
            with connect(port, True) as stalled:
                stalled.sendall(packet)
                assert stalled.recv(16, socket.MSG_PEEK).startswith(b"HTTP/")
                time.sleep(.05)
                verify_other(port)
                if action == "resume":
                    assert read(stalled, mode) == wire
                elif action == "disconnect":
                    stalled.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                else:
                    time.sleep(1.35)
                    try:
                        read(stalled, mode)
                    except http.client.IncompleteRead as e:
                        assert wire.startswith(e.partial) and len(e.partial) < len(wire)
                    else:
                        raise AssertionError("expired response had a successful terminator")
        verify_other(port)
    assert stats["paused"] >= 3 and stats["stale"] > 0 and stats["rejected"] == 0, stats
    assert (stats["aborted"], stats["expired"], stats["cancelled"]) == (1, 1, 2), stats
    print(mode, len(wire), "payload bytes", stats, flush=True)
