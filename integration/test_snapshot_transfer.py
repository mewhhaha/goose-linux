"""Cancellation on the actual callback and reply paths of a staged DD process."""
from contextlib import closing, ExitStack
from hashlib import sha256
import json
from pathlib import Path
import select
import socket
import sqlite3
import struct
import sys
import tempfile

import live_registered as live
import read_cost as io


def marker(proc, expected):
    assert select.select([proc.stdout],[],[],10)[0],("timeout",expected,proc.poll())
    line = proc.stdout.readline()
    if not line:
        raise AssertionError((expected,proc.poll(),proc.stderr.read(200)))
    tag,slot,instance,value = line.split()
    assert tag == expected,(line,expected)
    return int(slot),int(instance),int(value)


def revise(db,number):
    with closing(sqlite3.connect(db,timeout=1)) as conn:
        with conn:
            conn.execute("UPDATE state_floor SET version=?",(number,))
            conn.execute("UPDATE memory_meta SET max_version=?",(number,))
            row = conn.execute("UPDATE memory_state SET version=?,value=? WHERE item_key='k1000'",
                               (number,io.encoded(number)))
            assert row.rowcount==1
        assert conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()==(0,0,0)
        assert conn.execute("PRAGMA integrity_check").fetchall()==[("ok",)]


def snapshots(stock,exe,root):
    io.prepare(root,stock,"default",1000)
    data = root/"data"
    path = data/"state/shard-12.db"
    with live.launch(exe,data,read_cut="snapshot") as (port,_,proc):
        previous = 0
        baseline = None
        retired = set()
        for cycle in range(4):
            with live.ev.request(port,"read",host="w.example.com") as client:
                slot,instance,pos = marker(proc,b"cut")
                assert instance>0 and (not previous or instance==previous)
                assert pos == (61440 if cycle%2==0 else 184320),pos
                before = set(live.children(proc))
                # The loop is between chunks. SQLite must have released
                # the mark before queueing even the first chunk.
                revise(path,cycle+2)
                client.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack("ii",1,0))
            joined,worker,unused = marker(proc,b"joined")
            assert joined==slot and worker not in retired and unused==0
            retired.add(worker)
            remaining = set(live.children(proc))
            assert remaining < before and len(before-remaining)==1,(remaining,before)
            assert io.call(port,"healthz")== (200,b'{"ok":true}')
            assert io.call(port,"read")== (200,io.value(cycle+2))
            active,previous,length = marker(proc,b"complete")
            assert active==slot and previous>instance and length>pos
            current = set(live.children(proc))
            assert remaining < current and len(current)==len(before) and current!=before
            footprint = len(list(Path("/proc",str(proc.pid),"fd").iterdir()))
            if baseline is None:
                baseline = footprint
            assert footprint==baseline
            print("PASS snapshot reset",pos,"slot",slot,"generation",instance,"to",previous,
                  "fds",footprint,flush=True)
    with io.serve(exe,data,False,None) as port:
        assert io.call(port,"read")== (200,io.value(5))
        with live.ev.request(port,"read",host="w.example.com") as client:
            client.shutdown(socket.SHUT_WR)
            with live.ev.response(client) as reply:
                assert reply.read()==io.value(5)
    print("PASS final revision after server restart",flush=True)


def cancel_list(stock,exe,root):
    files = io.prepare(root,stock,"list",100000)
    data = root/"data"
    with live.launch(exe,data,read_cut="list") as (port,_,proc), ExitStack() as writers:
        handles = []
        for name in files:
            path = data/"state"/name
            db = writers.enter_context(closing(sqlite3.connect(path,timeout=1)))
            db.execute("PRAGMA wal_autocheckpoint=0")
            with db:
                db.execute("UPDATE state_floor SET version=2")
            assert Path(str(path)+"-wal").stat().st_size>32
            handles.append(db)
        expected = io.call(port,"read")
        assert expected[0]==200 and len(json.loads(expected[1]))==10
        before = set(live.children(proc))
        status,body = io.call(port,"read")
        assert status==500 and b"cancel list before delivery" in body,(status,body[:120])
        slot,instance,token = marker(proc,b"discard")
        assert instance>0 and token>0
        joined,_,_ = marker(proc,b"joined")
        assert slot==joined
        remaining = set(live.children(proc))
        assert remaining < before and len(before-remaining)==1
        assert len(handles)==32
        for conn in handles:
            assert conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()==(0,0,0)
        for _ in range(2):
            assert io.call(port,"read")==expected
        current = set(live.children(proc))
        assert remaining < current and len(current)==len(before) and current!=before
        print("PASS cancelled scoped list discarded, checkpoints and replacement",flush=True)


if __name__=="__main__":
    if not __debug__ or len(sys.argv)!=3 or sqlite3.sqlite_version!="3.46.1":
        raise SystemExit("requires pinned SQLite, stock DD and the registered server")
    stock,exe=map(Path,sys.argv[1:])
    assert sha256(stock.read_bytes()).hexdigest()==io.STOCK
    for case in (snapshots,cancel_list):
        with tempfile.TemporaryDirectory() as tmp:
            case(stock,exe,Path(tmp))
