"""Public DD reads across real stock commits and WAL restart boundaries."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile

import read_cost as io


def verify(stock,indexed):
    assert sha256(stock.read_bytes()).hexdigest()==io.STOCK
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        io.prepare(root,stock,"list",100000)
        expected = [dict(key=f"k{i:06d}",value=io.value(i%1000).decode())
                    for i in range(90001,90020) if i%101 != 99][:10]
        key = expected[0]["key"]
        assert key == "k090001"
        name = f"shard-{io.shard(key):02d}.db"
        for label,exe in (("stock",stock),("ordinary",indexed),("scoped",indexed)):
            with tempfile.TemporaryDirectory() as clone:
                data = Path(clone)/"data"
                shutil.copytree(root/"data",data)
                path = data/"state"/name
                with io.serve(exe,data,label=="stock",None,label=="scoped") as port, \
                     closing(sqlite3.connect(path,timeout=.5)) as db, closing(sqlite3.connect(path)) as old:
                    # The old stock transaction and writer remain independent
                    # of each other and the DD process throughout each epoch.
                    def read(value):
                        status,body=io.call(port,"read")
                        page = [dict(key=key,value=value.decode()),*expected[1:]]
                        assert status==200 and json.loads(body)==page,(label,status,body[:180])
                    def current(reader):
                        return reader.execute("SELECT value FROM worker_kv WHERE worker='w' AND binding='STORE' AND key=?",(key,)).fetchone()[0]
                    def write(n):
                        db.execute("UPDATE state_floor SET version=?",(n,))
                        row=db.execute("UPDATE worker_kv SET value=?,version=? WHERE worker='w' AND binding='STORE' AND key=?",(io.value(n),n,key))
                        assert row.rowcount==1
                        db.commit()
                    db.execute("PRAGMA wal_autocheckpoint=0")
                    read(io.value(1))
                    read(io.value(1))
                    assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()==(0,0,0)
                    for n in (2,4):
                        write(n)
                        old.execute("BEGIN")
                        assert current(old)==io.value(n)
                        read(io.value(n))
                        write(n+1)
                        assert current(old)==io.value(n) and current(db)==io.value(n+1)
                        read(io.value(n+1))
                        old.rollback()
                        assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()==(0,0,0)
                        read(io.value(n+1))
                    assert db.execute("PRAGMA integrity_check").fetchall()==[("ok",)]
                print("PASS",label,"fresh response after commit, pinned old reader, two WAL resets",flush=True)
