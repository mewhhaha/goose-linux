"""Persistent Scriptw KV. Compare failed HTTP outcomes to stock snapshots."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
import hashlib
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import tempfile

import dd
from live_registered import empty_reserves, full_pool, hold_supply
from live_registered import children, dispatchers, ev, launch, lose_supervisor, replacement, stock, writer_pid


def stock_kv(root, value, version):
    fields = (b"w", b"STORE", b"key")
    digest = hashlib.sha256(b"".join(len(v).to_bytes(8,"big")+v for v in fields)).digest()
    shard = digest[0] & 31
    path = root/f"state/shard-{shard:02d}.db"
    assert list((root/"state").glob("*.db")) == [path]
    with tempfile.TemporaryDirectory() as tmp:
        for suffix in ("","-wal"):
            src = path.with_name(path.name+suffix)
            if src.exists():
                shutil.copyfile(src,Path(tmp)/src.name)
        with closing(sqlite3.connect(Path(tmp)/path.name)) as db:
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            rows = db.execute("SELECT worker,binding,key,value,encoding,deleted,version FROM worker_kv").fetchall()
            assert rows == [("w","STORE","key",value,"text",0,version)],rows
            assert db.execute("SELECT singleton,version FROM state_floor").fetchall() == [(1,version)]


def check_kv(elf, work):
    source = (work/("dd-"+dd.REV)/"benchmarks/worker-http/kv.js").read_text()
    cmd = dict(name="w",source=source,assets=[],server_modules=[],temporary=False,
               config=dict(runtime="scriptw", public=True, bindings=[dict(type="kv",binding="STORE")]))
    a,b = b"a"*32,b"b"*32

    def call(port,name,status=200):
        return ev.read(port,name,status,host="w.example.com")

    cuts = ((9,True,False),(6,False,False),(7,False,False),(6,True,False),
            (7,True,False),(8,True,False),(7,True,True))
    schedules = [(c,o,x,False) for c,o,x in cuts]+[(c,o,x,True) for c,o,x in cuts if o]
    for cut,outer,conflict,empty in schedules:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Exercise every outer loss with zero cold capacity. The three
            # surviving dispatchers must not consume the failed intent.
            with launch(elf,root,cut,report_launcher=empty) as (port,post,proc):
                active = post("/v1/deploy",cmd)["deployment_id"]
                if cut != 8:
                    assert call(port,"a") == call(port,"read") == a
                with hold_supply(proc) if empty else nullcontext(), ThreadPoolExecutor(1) as pool:
                    if empty:
                        empty_reserves(proc,elf)
                    pending = pool.submit(call,port,"b",500)
                    victim = writer_pid(proc,elf)
                    lanes = dispatchers(proc,elf)
                    parent, = (pid for pid,v in lanes.items() if v == victim)
                    if empty:
                        assert len(children(proc)) == 7  # launchers, core and four lanes
                    if conflict:
                        # Stock writer commits after DD closed the database but
                        # before the queued provisional result is released.
                        path, = (root/"state").glob("*.db")
                        with closing(sqlite3.connect(path,timeout=1)) as db, db:
                            assert db.execute("UPDATE worker_kv SET value=? WHERE version=2",
                                              (b"intervening",)).rowcount == 1
                    if outer:
                        lose_supervisor(proc,elf,parent)
                    else:
                        os.kill(victim,signal.SIGKILL)
                    assert b"KV put failed" in pending.result(timeout=6)
                    if outer and not empty:
                        replacement(proc,elf,lanes,parent)
                    if empty:
                        remaining = dispatchers(proc,elf)
                        assert remaining == {k:v for k,v in lanes.items() if k != parent}
                        assert not Path("/proc",parent).exists()
                        assert not Path("/proc",str(victim)).exists()
                if empty:
                    full_pool(proc,elf,9)
                value,version = (a,1) if cut in (6,9) else (b,2 if cut==7 else 1)
                if conflict:
                    value = b"intervening"
                stock_kv(root,value,version)
                if cut==8 or conflict:
                    assert b"KV storage unavailable" in call(port,"read",500)
                    assert b"KV put failed" in call(port,"a",500)
                else:
                    assert call(port,"read") == value
                    value,version = (b if cut in (6,9) else a),version+1
                    assert call(port,"b" if cut in (6,9) else "a") == call(port,"read") == value
            stock(root,active,{active:source},worker="w")
            stock_kv(root,value,version)
            with launch(elf,root) as (port,_,_):
                assert call(port,"read") == value
                next_value = b if value == a else a
                assert call(port,"b" if value == a else "a") == call(port,"read") == next_value
            stock_kv(root,next_value,version+1)
            print("PASS DD KV lost reply, stock version and restart",cut,"outer" if outer else "inner","conflict" if conflict else "isolated",flush=True)
