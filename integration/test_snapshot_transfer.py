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


# The peer resolves the cancelled request's await. The abort listener then
# wakes the peer, which resolves a late reaction after op 23 dropped the pin.
# The survivor also performs its read inside a timer's microtask.
ASYNC = """let ready, start, seen, late, done, background;
const armed=new Promise(r=>{ready=r});
const gate=new Promise(r=>{start=r});
const stopped=new Promise(r=>{seen=r});
const after=new Promise(r=>{late=r});
const result=new Promise(r=>{done=r});
export default {async fetch(req,env,ctx) {
 const m=env.M.get("73");
 const read=()=>m.read(tx=>tx.get("k1000"));
 if(req.url.endsWith("/ping"))return new Response("alive");
 if(req.url.endsWith("/background")){
   background=new Promise(resolve=>setTimeout(resolve,1)).then(read);
   ctx.waitUntil(background);
   return new Response("started");
 }
 if(req.url.endsWith("/result"))return new Response(String(await background));
 if(req.url.endsWith("/read"))return new Response(String(await read()));
 const parked=req.url.endsWith("/park");
 if(parked || req.url.endsWith("/cancel")){
   setInterval(()=>{},60000);
   req.signal.addEventListener("abort",()=>seen());
   ready();
   await gate;
   let first=parked;
   if(!parked){
     try{await read()}catch(e){first=String(e).includes("snapshot load failed")}
   }
   after.then(async ()=>{
     setInterval(()=>{},60000);
     let rejected=false;
     try{await m.atomic(tx=>{tx.put("stale",1);return 1})}
     catch(e){rejected=String(e).includes("snapshot load failed")}
     done([first,req.signal.aborted,rejected].join(","));
   });
   await result;
   return new Response("stale");
 }
 await armed;
 start();
 await stopped;
 await new Promise(resolve=>setTimeout(resolve,1));
 late();
 const status=await result;
 const value=await new Promise((resolve,reject)=>{
    setTimeout(()=>queueMicrotask(()=>read().then(resolve,reject)),1);
 });
 return new Response(status+":"+value);
}};"""


def multiplex(stock,exe,root):
    deployment = dict(io.command("default"),source=ASYNC)
    io.prepare(root,stock,"default",1000,deployment=deployment)
    data = root/"data"
    path = data/"state/shard-12.db"
    host = "w.example.com"
    for version,mode in enumerate(("suspended","async"),2):
        parked = mode=="suspended"
        with live.launch(exe,data,read_cut=mode) as (port,_,proc):
            with ExitStack() as clients:
                def connect(route):
                    return clients.enter_context(live.ev.request(port,route,host=host))
                cancel = connect("park" if parked else "cancel")
                if parked:
                    slot,instance,sid = marker(proc,b"parked")
                other = connect("other")
                if parked:
                    lane,gen,other_sid = marker(proc,b"parked")
                    assert (lane,gen)==(slot,instance) and other_sid>sid
                else:
                    slot,instance,sid = marker(proc,b"async")
                assert instance>0 and sid>0
                before = set(live.children(proc))
                revise(path,version)
                cancel.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack("ii",1,0))
                cancel.close()
                with live.ev.response(other) as response:
                    body = response.read()
                    assert body==b"true,true,true:"+io.value(version),body[:80]
                lane,gen,peer = marker(proc,b"delivered")
                assert (lane,gen)==(slot,instance) and peer>0 and peer!=sid
            if parked:
                assert peer==other_sid
                assert marker(proc,b"idle")== (slot,instance,0)
                assert set(live.children(proc))==before
                # Outlive the initial HTTP response via the real DD pin, then
                # exceed the 256 concurrent-pin bound with sequential fetches.
                assert io.call(port,"background")== (200,b"started")
                lane,gen,job = marker(proc,b"delivered")
                assert (lane,gen)==(slot,instance) and job>peer
                assert io.call(port,"result")== (200,io.value(version))
                for _ in range(260):
                    assert io.call(port,"ping")== (200,b"alive")
                print("PASS waitUntil snapshot and 260 warm requests",flush=True)
            else:
                joined,_,_ = marker(proc,b"joined")
                assert joined==slot
                remaining = set(live.children(proc))
                assert remaining < before and len(before-remaining)==1
            assert io.call(port,"read")== (200,io.value(version))
            lane,gen,new = marker(proc,b"delivered")
            assert lane==slot and new>max(peer,sid)
            current = set(live.children(proc))
            if parked:
                assert gen==instance and current==before
            else:
                assert gen>instance and remaining < current and len(current)==len(before) and current!=before
            print("PASS",mode,"peer reset",sid,peer,"generation",instance,"to",gen,flush=True)
    with io.serve(exe,data,False,None) as port:
        assert io.call(port,"read")== (200,io.value(3))
    with io.stock(stock,root) as (port,_,_):
        assert io.call(port,"read")== (200,io.value(3))
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM state_floor").fetchall()==[(1,3)]
        assert db.execute("SELECT max_version FROM memory_meta").fetchall()==[(3,)]
        assert db.execute("SELECT item_key,value,version FROM memory_state ORDER BY item_key").fetchall()==[
            (f"k{i:04d}",io.encoded(i if i<1000 else 3),1 if i<1000 else 3) for i in range(1,1001)]
        assert db.execute("PRAGMA integrity_check").fetchall()==[("ok",)]
    print("PASS async candidate and stock restart, 1000 fields and versions",flush=True)


if __name__=="__main__":
    if not __debug__ or len(sys.argv)!=3 or sqlite3.sqlite_version!="3.46.1":
        raise SystemExit("requires pinned SQLite, stock DD and the registered server")
    stock,exe=map(Path,sys.argv[1:])
    assert sha256(stock.read_bytes()).hexdigest()==io.STOCK
    for case in (snapshots,cancel_list,multiplex):
        with tempfile.TemporaryDirectory() as tmp:
            case(stock,exe,Path(tmp))
