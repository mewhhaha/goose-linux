"""Pair DD's actual memory64 statement calls with the read-only Goose SQLite owner."""
from contextlib import closing
from pathlib import Path
import re
import select
import sqlite3
import subprocess
import sys
import tempfile

import dd
from sql_registration import build


def observer(elf, root, db):
    path = Path(root)/"shard.db"
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, isolation_level=None)) as ref, \
         subprocess.Popen([elf, "--allow-files", ".", "--", "disposable-observe", path.name],
                          cwd=root, env={}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as p:
        def step(op, want=0):
            p.stdin.write(op.encode()+b"\n")
            p.stdin.flush()
            assert select.select([p.stdout], [], [], 5)[0], op
            actual = p.stdout.readline()
            assert actual == f"{want}\n".encode(), (op, actual, want)

        def version():
            return ref.execute("PRAGMA data_version").fetchone()[0]

        try:
            first = version()
            step("checkpoint", -1)
            step("m-pin", 1)
            step("m-pin", 0)
            step("m-held", 1)
            step("m-wait")
            step("m-second")
            step("m-cancel")
            step("m-unpin", 1)
            step("m-pin", 0)
            step("m-cancel2")
            step("m-pin", 1)
            step("m-unpin")
            step("m-held")
            step("direct", -1)
            step("grant", first)
            for _ in range(32):
                step("sample", first)
            db.executescript("BEGIN IMMEDIATE; UPDATE state_floor SET version=0;")
            step("token", version())
            db.rollback()
            step("queue")
            step("delete")
            step("sample", -1)
            step("cancel")
            step("token", -1)
            db.execute("UPDATE state_floor SET version=4294967315")
            step("release")
            assert version() == first+1
            step("token", version())
            step("floor", 4294967315)
            step("close")
            step("token", -1)
            assert all(path.name not in str(fd.readlink()) for fd in Path(f"/proc/{p.pid}/fd").iterdir())
            assert str(path)+"-shm" not in Path(f"/proc/{p.pid}/maps").read_text()
            step("reopen")
            step("token", -1)
            step("underflow")
            step("sample", -1)
            step("close")
            assert p.communicate(timeout=5) == (b"", b"") and p.returncode == 0
        finally:
            if p.poll() is None:
                p.kill()
    print("DD grant, pending suppression, stock commit, close and invalidation passed")


def verify(elf, src):
    with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(Path(tmp)/"shard.db",isolation_level=None)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        db.execute("PRAGMA wal_autocheckpoint=0")
        sql = (src/"dd_storage.goose").read_text()
        for table in ("state_floor","worker_kv","memory_state","memory_meta","memory_commands","memory_outbox"):
            ddl, = re.findall('"('+"CREATE TABLE IF NOT EXISTS "+table+' [^"]+)"',sql)
            db.execute(ddl)
        db.execute("INSERT INTO state_floor VALUES(1,4294967313)")
        db.executemany("INSERT INTO memory_meta VALUES('w','b',?,?,1)",[("a\0b",101),("",102),("-123",103)])
        def run(mode, want):
            p = subprocess.run([elf,"--allow-files",".","--",mode,"shard.db"], cwd=tmp, capture_output=True,
                               timeout=10, env={})
            assert (p.returncode,p.stdout,p.stderr) == (0,want,b""), p
        # Only the independent process reads WAL bytes. Opening another
        # descriptor here would drop the oracle's process-owned locks on close.
        def persistent():
            return [subprocess.check_output(["cat", Path(tmp)/name], timeout=5)
                    for name in ("shard.db", "shard.db-wal")]

        before = persistent()
        run("read",b"4294967313\n")
        run("errors",b"4294967313")
        query = "SELECT max_version FROM memory_meta WHERE worker='w' AND binding='b' AND entity_key=?"
        expected = []
        for value in ("a\0b","absent","","a\0b",None,-123,b"a\0b",None):
            row = db.execute(query,(value,)).fetchone()
            expected.append(str(row[0] if row else 0))
        run("meta",("\n".join(expected)+"\n").encode())
        assert persistent() == before
        for mode in ("owners","capacity","pin"):
            with subprocess.Popen([elf,"--allow-files",".","--",mode,"shard.db"], cwd=tmp, env={},
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
                try:
                    assert select.select([p.stderr],[],[],10)[0] and p.stderr.readline() == b"ready\n"
                    if mode == "pin":
                        db.execute("UPDATE state_floor SET version=4294967314")
                        _, end, copied = db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                        assert copied < end
                    else:
                        assert all("shard.db" not in str(fd.readlink()) for fd in Path(f"/proc/{p.pid}/fd").iterdir())
                        assert "shard.db-shm" not in Path(f"/proc/{p.pid}/maps").read_text()
                    want = b"4294967313\n4294967314\n" if mode == "pin" else b""
                    assert p.communicate(b"go\n",timeout=10) == (want,b"") and p.returncode == 0
                finally:
                    if p.poll() is None:
                        p.kill()
        observer(elf, tmp, db)
        assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0,0,0)
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        print("DD floor, memory versions, stale owners, rejection and stock WAL pin passed")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    if len(sys.argv) == 4 and sys.argv[1] == "--oracle":
        verify(Path(sys.argv[2]),Path(sys.argv[3]))
    elif len(sys.argv) == 2:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            src = dd.unpack_dd(work)/"src"
            elf = build(work,sys.argv[1],src)
            subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -B "$@"',
                            "gate",Path(__file__).resolve(),"--oracle",elf,src],cwd=work,check=True,timeout=100)
    else:
        raise SystemExit("REQUIRED usage: python3 integration/test_sql_owner.py /path/to/private/goose-sqlite")
