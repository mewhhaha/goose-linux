"""L40. A serialized Goose SQL owner publishes to a new and stock catalogs."""
from contextlib import closing
import json
from pathlib import Path
import select
import sqlite3
import struct
import subprocess
import sys
import tempfile

import dd
import live_dd
import sql_registration

RESTORE = """SELECT a.worker_name,d.deployment_id,d.source,d.config_json,d.assets_json,
             d.server_modules_json,d.asset_headers,d.temporary,d.expires_at_ms
             FROM active_deployments a LEFT JOIN deployments d
             ON a.deployment_id=d.deployment_id AND a.worker_name=d.worker_name"""


def expected_frame(row):
    data = bytearray(struct.pack("<II",1,len(row)))
    for value in row:
        if value is None:
            data.append(0)
        elif isinstance(value,int):
            data.extend(struct.pack("<Bq",1,value))
        else:
            raw = value.encode()
            data.extend(struct.pack("<BI",3,len(raw)))
            data.extend(raw)
    return data


def interrupt(cmd, path):
    with subprocess.Popen([*cmd,"disposable-cut",path.name,"half48"],cwd=path.parent,
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env={}) as p:
        try:
            assert select.select([p.stderr],[],[],10)[0] and p.stderr.readline() == b"ready\n"
        finally:
            p.kill()
            assert p.communicate(timeout=5) == (b"",b"") and p.returncode == -9


def verify(elf, oracle, on_active=None, *, fresh=True):
    cmd = [elf,"--allow-files",".","--"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root/"data/control.db"
        wal = Path(str(path)+"-wal")

        def run(op, key="", source="", name="fixture"):
            p = subprocess.run([*cmd,"disposable-control",path.name,op,key,name,source],
                               cwd=path.parent,capture_output=True,timeout=12,env={})
            assert (p.returncode,p.stderr) == (0,b""), p
            return p.stdout

        settings = b"".join(expected_frame((v,)) for v in ("wal",2,1))
        if fresh:
            path.parent.mkdir()
            assert not list(path.parent.iterdir())
            first = "initial"
            assert run("start-save",first,live_dd.source("one")) == b"1\n"
            assert path.is_file() and wal.stat().st_size > 32
        else:
            with live_dd.stock(oracle, root, public_ready=True) as (port, db_path, post):
                assert path == db_path
                first = live_dd.deploy(post,"one")
                assert live_dd.ev.read(port,"ok") == b"one"
            assert run("init") == settings

        def snapshot(db):
            return {table: db.execute(f"SELECT rowid,* FROM {table} ORDER BY rowid").fetchall()
                    for table in ("sqlite_schema","deployments","active_deployments","deploy_tokens")}

        def files():
            # Opening another descriptor in the stock process could release its locks.
            return [subprocess.check_output(["cat",p],timeout=5) for p in (path,wal)]

        def check(db, key, version, phase=None):
            row, = db.execute(RESTORE).fetchall()
            assert row[:3] == ("fixture",key,live_dd.source(version))
            frame = run("restore")
            assert frame == expected_frame(row)
            detail = json.loads(run("get",key))["deployment"]
            assert detail["active"] and detail["deployment_id"] == key
            current = snapshot(db)
            for table in ("deployments","active_deployments"):
                indexed = db.execute(f"SELECT rowid,* FROM {table} INDEXED BY sqlite_autoindex_{table}_1").fetchall()
                assert sorted(indexed) == current[table]
            for table in ("sqlite_schema","deploy_tokens"):
                assert current[table] == original[table]
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            if phase and on_active:
                on_active(phase,version.encode(),key.encode(),frame)
            return current

        def provision(db):
            assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            db.execute("PRAGMA wal_autocheckpoint=0")
            assert wal.is_file()

        with closing(sqlite3.connect(path,isolation_level=None)) as db:
            provision(db)
            original = snapshot(db)
            check(db,first,"one","start")
            before = files()
            assert run("save",first,"duplicate") == b"0\n"
            assert files() == before
            db.execute("BEGIN")
            assert db.execute(RESTORE).fetchone()[1] == first
            assert run("save","candidate",live_dd.source("two")) == b"1\n"
            assert run("checkpoint") == b"-2\n"
            assert db.execute(RESTORE).fetchone()[1] == first
            db.rollback()
            committed = check(db,"candidate","two","replace")
            interrupt(cmd,path)
            assert check(db,"candidate","two","after-cut") == committed
            assert run("checkpoint") == b"0\n" and wal.stat().st_size == 0
            assert check(db,"candidate","two") == committed
        with live_dd.stock(oracle,root,public_ready=True) as (port,_,_):
            assert live_dd.ev.read(port,"ok") == b"two"
        assert run("init") == settings
        with closing(sqlite3.connect(path,isolation_level=None)) as db:
            assert snapshot(db) == committed
            provision(db)
            check(db,"candidate","two","restart")
            before = files()
            assert run("rollback",first,name="other") == b"0\n"
            assert files() == before
            assert run("rollback",first) == b"1\n"
            rolled = check(db,first,"one","rollback")
            assert rolled["deployments"] == committed["deployments"]
            assert run("checkpoint") == b"0\n" and wal.stat().st_size == 0
        with live_dd.stock(oracle,root,public_ready=True) as (port,_,_):
            assert live_dd.ev.read(port,"ok") == b"one"
        assert run("init") == settings
        with closing(sqlite3.connect(path,isolation_level=None)) as db:
            assert snapshot(db) == rolled
            provision(db)
            check(db,first,"one","recovered")
        print("fresh" if fresh else "stock", "Goose control commit, busy reader, interrupted reset, rollback and stock restart passed")


def build(work, checkout):
    src = dd.unpack_dd(work)/"src"
    return sql_registration.build(work,checkout,src,control=True)


def main(checkout, oracle):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        elf = build(work,checkout)
        subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -B "$@"',
                        "gate",Path(__file__).resolve(),"--oracle",elf,oracle.resolve()],
                       cwd=work,check=True,timeout=120)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    if len(sys.argv) == 4 and sys.argv[1] == "--oracle":
        verify(Path(sys.argv[2]),Path(sys.argv[3]),fresh=False)
        verify(Path(sys.argv[2]),Path(sys.argv[3]))
    elif len(sys.argv) == 3:
        main(Path(sys.argv[1]),Path(sys.argv[2]))
    else:
        raise SystemExit("REQUIRED usage: test_control_owner.py ../goose-sqlite /path/to/stock/dd_server")
