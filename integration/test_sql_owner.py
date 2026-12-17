"""Pair DD's actual memory64 statement calls with the read-only Goose SQLite owner."""
from contextlib import closing
import io
import os
from pathlib import Path
import re
import select
import sqlite3
import subprocess
import sys
import tarfile
import tempfile

import dd
sys.path.insert(0, str(dd.ROOT / 'tests'))
from audit import check_trace, static_elf

OWNER = "957538277c44ed500fd01301995f5f1a7278fab1"
UNBOUND = {"dd_db_checkpoint", "sql_observer", "sql_pending_write", "sql_memory_pending",
           "sql_memory_pinned", "sql_memory_try_pin", "sql_memory_unpin", "sql_version"}


def build(work, checkout, src):
    data = subprocess.check_output(["git", "-C", checkout, "archive", OWNER, "sqlite", "sqlite.goose",
                                    "tests/dd/sql_trace.goose", "vendor/dd-abi",
                                    "scripts/dd_link.py", "scripts/reference.sh"])
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(work, filter="data")
    catalog = dd.ROOT/"integration/sql_abi.tsv"
    if catalog.read_bytes() != (work/"vendor/dd-abi/sql_abi.tsv").read_bytes():
        raise ValueError("memory64 ABI mismatch")
    # The sibling owns SQL, signature checks and intrinsic lowering. Supply
    # this checkout's pager sources, tools and Linux runner to that build.
    (work/"vendor/goose-linux").symlink_to(dd.ROOT)
    tools = work/"toolchain/linux"
    tools.mkdir(parents=True)
    for path in dd.OUT.glob("*.tar.gz"):
        (tools/path.name).symlink_to(path)
    (work/"out").mkdir()
    trace = work/"calls"
    opt = os.environ.get("GOOSE_OPT","-O2")
    assert opt in ("-O0","-O2")
    subprocess.run(["strace","-f","-qq","-s","1024","-e","trace=execve,execveat,open,openat,openat2",
                    "-o",trace,sys.executable,"scripts/dd_link.py",src,opt], cwd=work,
                   env=dict(os.environ, GOOSEW_DAEMON="0"), check=True, timeout=180)
    names = check_trace(trace)
    elf = work/"out/dd-sql"
    static_elf(elf)
    sys.path.insert(0,str(work/"scripts"))
    import dd_link
    assert set(dd_link.CATALOG_TYPES)-dd_link.FLOOR == UNBOUND
    dd_link.check(elf.with_suffix(".unlinked.wasm"), {n: dd_link.CATALOG_TYPES[n] for n in dd_link.FLOOR})
    dd_link.check(elf.with_suffix(".wasm"), {})
    print("SQL owner", OWNER, sorted(names), "unavailable", sorted(UNBOUND))
    return elf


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
