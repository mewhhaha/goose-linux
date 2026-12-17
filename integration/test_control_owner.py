"""Strict DD control-plane SQL gate. A rejection is never release success."""
import argparse
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile

import dd
import live_dd
import sql_registration


def instrument(src, trace):
    storage = (src/"dd_storage.goose").read_text()
    def function(name):
        found, = re.findall(r"^fn "+name+r"\(.*?^}", storage, re.M | re.S)
        return found

    bodies = [function(name) for name in ("now_unix_ms", "init_control_schema",
              "ctrl_save_deployment", "ctrl_rollback", "ctrl_load_active_deployments")]
    queries = sorted(set(re.findall(r'"((?:CREATE |INSERT |SELECT )[^"]+)"', "\n".join(bodies))))
    if len(queries) != 7:
        raise ValueError("review pinned control statements")
    # Check prepare itself independently of transaction admission. A single
    # generic failed write would otherwise mask gains in query coverage.
    checks = "\n".join(f'    assert(sql_prepare(db,"{sql}") == -1);' for sql in queries)
    entry = '    let mode = argv[1];'
    if trace.count(entry) != 1:
        raise ValueError("unexpected owner entry")
    trace = trace.replace(entry, entry+'''
    if mode == "disposable-control" { probe_control(argv[2]); return; }''')
    return trace+"\n"+"\n".join(bodies)+'''
fn probe_control(id: const u8[:]) {
    ddsql::allow_writes = true;
    assert(dd_db_open("control.db") == -1);
    // Diagnose the first failed pragma before isolating later calls.
    // A raw owner here never enters a running server.
    let db = sql_open("control.db");
    assert(db > 0);
    let pragma = sql_prepare(db,"PRAGMA journal_mode=WAL");
    assert(pragma > 0 && sql_next(pragma) == -1);
    sql_finish(pragma);
    assert(dd_db_exec(db,"PRAGMA journal_mode=WAL","") == -1);
    dd_db_close(db);
    probe_operations(id);
}
fn probe_operations(id: const u8[:]) {
    let db = sql_open("control.db");
    assert(db > 0);
    var st = DdStorage {};
    st.control_db = db;
    var rows = SqlResult {};
    assert(!init_control_schema(db));
    assert(!ctrl_load_active_deployments(st,rows));
    assert(ctrl_rollback(st,"fixture",id) == -1);
    assert(!ctrl_save_deployment(st,"fixture","export default {}","{}","[]","[]",false,"",false,0,"candidate"));
    dd_db_close(db);
    check_plans();
}
fn check_plans() {
    let db = sql_open("control.db");
    assert(db > 0);
    assert(dd_db_exec(db,"PRAGMA synchronous=FULL","") >= 0);
''' + checks + '''
    assert(dd_db_exec(db,"PRAGMA foreign_keys=ON","") >= 0);
    dd_db_close(db);
    write_stdout("control statements rejected\\n");
}
'''


def verify(elf, oracle):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with live_dd.stock(oracle, root, public_ready=True) as (port, db, post):
            one = live_dd.deploy(post, "one")
            two = live_dd.deploy(post, "two")
            assert live_dd.ev.read(port,"ok") == b"two"
        with closing(sqlite3.connect(db, isolation_level=None)) as stock:
            assert stock.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            stock.execute("PRAGMA wal_autocheckpoint=0")
            # Ensure a live WAL after the stock process closed its last handle.
            stock.execute("UPDATE active_deployments SET updated_at_ms=updated_at_ms+1")
            files = (db, Path(str(db)+"-wal"))
            def image():
                # Do not drop this process's SQLite locks by closing extra fds.
                return [subprocess.check_output(["cat", p],timeout=5) for p in files]
            before = image()
            assert len(before[1]) > 32
            for _ in range(2):
                run = subprocess.run([elf,"--allow-files",".","--","disposable-control",one],
                                     cwd=db.parent, capture_output=True, timeout=10, env={})
                assert (run.returncode,run.stdout,run.stderr) == (0,b"control statements rejected\n",b""), run
                assert before == image()
                assert stock.execute("SELECT deployment_id FROM active_deployments").fetchall() == [(two,)]
                assert stock.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        with live_dd.stock(oracle,root,public_ready=True) as (port, _, post):
            assert live_dd.ev.read(port,"ok") == b"two"
            live_dd.rollback(post,one)
            assert live_dd.ev.read(port,"ok") == b"one"
        with live_dd.stock(oracle,root,public_ready=True) as (port, _, _):
            assert live_dd.ev.read(port,"ok") == b"one"
        print("::warning::BLOCKED Goose DD control SQL. Stock restart and rollback passed.")


def main(checkout, oracle):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        src = dd.unpack_dd(work)/"src"
        elf = sql_registration.build(work,checkout,src,instrument=instrument)
        subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -B "$@"',
                        "gate",Path(__file__).resolve(),"--oracle",elf,oracle.resolve()],
                       cwd=work,check=True,timeout=120)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    if len(sys.argv) == 4 and sys.argv[1] == "--oracle":
        verify(Path(sys.argv[2]),Path(sys.argv[3]))
    else:
        if len(sys.argv) == 1:
            raise SystemExit("REQUIRED usage: test_control_owner.py [--check-blocker] ../goose-sqlite /path/to/stock/dd_server")
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("checkout", type=Path)
        parser.add_argument("stock", type=Path)
        parser.add_argument("--check-blocker", action="store_true")
        args = parser.parse_args()
        main(args.checkout,args.stock)
        if not args.check_blocker:
            raise SystemExit(1)
