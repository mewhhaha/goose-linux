"""Run stock SQLite's independent observer against the disposable socket selector."""
from pathlib import Path
import sys
import tempfile

from contextlib import ExitStack, closing, contextmanager
import select
import socket
import sqlite3
import struct
import subprocess
import zlib

sys.path.insert(0,str(Path.cwd()/"tests"))
import dd_dispatch
import test_event as ev
from dd_lanes import expect, snapshot


@contextmanager
def generation(elf, root, mode):
    with ev.adopt_orphans(), subprocess.Popen(
            [elf, "--allow-files", ".", "--", "sockets", mode], cwd=root,
            env={}, start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0) as p:
        try:
            if not select.select([p.stdout], [], [], 20)[0]:
                raise TimeoutError("missing port")
            port = p.stdout.readline()
            assert port.strip().isdigit(), (port,p.communicate(timeout=2))
            yield p, int(port)
        finally:
            count = ev.drain_group(p)
        assert not count, ("orphaned children",count)


def request(stack, port, route):
    conn = stack.enter_context(socket.create_connection(("127.0.0.1",port),timeout=10))
    conn.sendall(f"GET /{route} HTTP/1.1\r\nHost: fixture.example.com\r\nAccept-Encoding: gzip\r\nConnection: close\r\n\r\n".encode())
    return conn


def drop(proc, conn, lane):
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii",1,0))
    conn.close()
    expect(proc,str(lane).encode())


def response(conn, expected):
    # Check that the owner delivers a complete sync flush before the trailer.
    with conn.makefile("rb") as stream:
        assert stream.readline(64) == b"HTTP/1.1 200 OK\r\n"
        lines = []
        while len(lines) < 12:
            line = stream.readline(256).lower()
            if line == b"\r\n":
                break
            lines.append(line)
        assert b"content-encoding: gzip\r\n" in lines and b"transfer-encoding: chunked\r\n" in lines
        decoder = zlib.decompressobj(31)
        for i in range(2):
            n = int(stream.readline(20),16)
            assert 0 < n < 8192
            assert decoder.decompress(stream.read(n)) == (b"" if i else expected)
            assert decoder.eof == bool(i) and not decoder.unused_data
            assert stream.read(2) == b"\r\n"
        assert stream.read(6) == b"0\r\n\r\n"


def readback(stack, proc, port, revision):
    expect(proc,str(revision).encode())
    response(request(stack,port,"read"), b"last" if revision == 102 else b"previous")
    out,err = proc.communicate(timeout=10)
    assert (proc.returncode,out,err) == (0,b"joined\n",b""),(proc.returncode,out,err)


def scenario(elf, src, root, mode):
    with ExitStack() as stack:
        paths,db = dd_dispatch.fixture(stack,root,src)
        other = stack.enter_context(closing(sqlite3.connect(paths[1],isolation_level=None,timeout=0)))
        other.execute("INSERT INTO memory_meta VALUES ('fixture','M','20',91,1)")
        other.execute("INSERT INTO memory_state VALUES ('fixture','M','20','item',?,'v1',0,91)",(b'"memory"',))
        old, new = [(100,100,b"previous")], [(102,102,b"last")]
        with generation(elf,root,"overlap") as (proc,port):
            first,last,point = (request(stack,port,k) for k in ("first","last","point"))
            expect(proc,b"parallel")
            children = dd_dispatch.children(proc)
            assert len(children) == 7
            for child in children:
                assert not any(str(f.readlink()).startswith("socket:") for f in Path(f"/proc/{child}/fd").iterdir())
            a, = dd_dispatch.owners(proc,paths[0])
            b, = dd_dispatch.owners(proc,paths[1])
            assert a != b and snapshot(db) == old
            if mode in ("before","lost","lost-point"):
                drop(proc,first,1)
            if mode in ("before","lost-point"):
                drop(proc,point,2)
            if mode in ("lost","lost-point"):
                dd_dispatch.kill_worker(proc,paths[int(mode=="lost-point")],elf)
            else:
                proc.stdin.write(b"commit\n")
                expect(proc,b"published")
                assert snapshot(db) == new
                if mode in ("after","lost-after"):
                    drop(proc,first,1)
                if mode == "after":
                    drop(proc,point,2)
                if mode == "normal":
                    point.shutdown(socket.SHUT_WR)
                    expect(proc,b"half-close")
                if mode == "lost-after":
                    dd_dispatch.kill_worker(proc,paths[0],elf)
                else:
                    proc.stdin.write(b"drain\n")
                    if mode == "normal":
                        response(first,b"success")
                    response(last,b"success")
                    if mode not in ("before","after"):
                        response(point,b"memory")
                    readback(stack,proc,port,102)
            if mode.startswith("lost"):
                # No lost write is acknowledged, even if already synchronized.
                assert last.recv(1) == b""
        expected = old if mode in ("lost","lost-point") else new
        assert snapshot(db) == expected
        assert other.execute("SELECT value,version FROM memory_state").fetchall() == [(b'"memory"',91)]
        wal = paths[0].with_name("shard-00.db-wal")
        before = wal.read_bytes()
        with generation(elf,root,"recover") as (fresh,port):
            readback(stack,fresh,port,expected[0][0])
        assert snapshot(db) == expected and wal.read_bytes() == before
        for conn in (db,other):
            assert conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0,0,0)
    for path in paths:
        with closing(sqlite3.connect(path)) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            if path == paths[0]:
                assert snapshot(conn) == expected
    print("PASS socket overlap",mode,flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 3 or not __debug__:
        raise SystemExit("requires an audited socket probe and staged server")
    stage,src = map(Path,sys.argv[1:])
    for mode in ("normal","before","after","lost","lost-point","lost-after"):
        with tempfile.TemporaryDirectory() as tmp:
            scenario(stage/"probe.elf",src,Path(tmp),mode)
    for mode in ("normal","rollback","cancel","lost","lost-after"):
        with tempfile.TemporaryDirectory() as tmp:
            dd_dispatch.check(stage/"probe.elf",src,Path(tmp),mode)

    import dd_mutations
    for mode,cut in (("group",None),("cancel",None),("cancel","abort"),("cancel","writing"),
                     ("cancel","frame"),("cancel","synced"),("cancel","published")):
        dd_mutations.check(stage/"probe.elf",mode,cut)
