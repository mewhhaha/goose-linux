"""Compare DD reads on identical disposable stock snapshots. Linux x86-64."""
from contextlib import closing, contextmanager, ExitStack
from hashlib import sha256
from http.client import HTTPConnection
import json
from math import ceil
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

import live_registered as live
from test_handoff import stock, free_port, STOCK

MEMORY = '''export default {async fetch(req,env) {
 const m=env.M.get("73");
 if(req.url.endsWith("/seed"))return new Response(String(await m.atomic(tx=>{tx.put("a",1);return 1;})));
 const key=req.url.endsWith("/prev")?"k0999":"k1000";
 return new Response(String(await m.read(tx=>tx.get(key))));
}};'''
LIST = '''export default {async fetch(req,env) {
 return Response.json(await env.STORE.list({prefix:"k",cursor:"k090000",limit:10}));
}};'''


def command(mode):
    listing = mode == "list"
    config = dict(public=True,bindings=[dict(type="kv",binding="STORE") if listing else dict(type="memory",binding="M")])
    if mode in ("point","compact"):
        config["runtime"] = "scriptw"
    return dict(name="w",source=LIST if listing else MEMORY,assets=[],server_modules=[],
                config=config,temporary=False)


def call(port, path):
    with closing(HTTPConnection("127.0.0.1",port,timeout=10)) as client:
        client.request("GET","/"+path,headers={"Host":"w.example.com","Connection":"close"})
        response = client.getresponse()
        return response.status,response.read()


def shard(key):
    fields = (b"w",b"STORE",key.encode())
    return sha256(b"".join(len(v).to_bytes(8,"big")+v for v in fields)).digest()[0] & 31


def value(i):
    return ("%04d"%i+"x"*147).encode()


def encoded(i):
    return b'{"$dd":1,"o":[],"r":"'+value(i)+b'"}'


def prepare(root, exe, mode, size, *, deployment=None):
    with stock(exe,root) as (port,_,post):
        post("/v1/deploy",command("point"))
        assert call(port,"seed") == (200,b"1")
        if mode not in ("point","compact"):
            post("/v1/deploy",deployment if deployment is not None else command(mode))
    state = root/"data/state"
    template = state/"shard-12.db"
    with closing(sqlite3.connect(template)) as conn, conn:
        assert conn.execute("SELECT * FROM state_floor").fetchall() == [(1,1)]
        conn.execute("DELETE FROM memory_state")
        if mode == "list":
            conn.execute("DELETE FROM memory_meta")
        else:
            conn.executemany('INSERT INTO memory_state VALUES(?,?,?,?,?,?,?,?)',
                             (("w","M","73",f"k{i:04d}",encoded(i),"v1",0,1) for i in range(1001-size,1001)))
    # Use DD's real routing for the background rows. Keep the compact
    # 1000-field database as a separate control for the image path.
    if mode == "list" or (size == 1000 and mode != "compact"):
        groups = [[] for _ in range(32)]
        for i in range(100000):
            key = f"k{i:06d}"
            bucket = shard(key)
            if mode == "list" or bucket == 12:
                groups[bucket].append(("w","STORE",key,value(i%1000),"text",int(i%101==99),1))
        base = template.read_bytes()
        for i,rows in enumerate(groups):
            path = state/f"shard-{i:02d}.db"
            if mode != "list" and i != 12:
                continue
            path.write_bytes(base)
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.executemany("INSERT INTO worker_kv VALUES(?,?,?,?,?,?,?)",rows)
    files = sorted(path for path in state.glob("shard-*.db"))
    assert len(files) == (32 if mode=="list" else 1)
    for path in files:
        assert (path.stat().st_size > 128*4096) == (size>=1000 and mode!="compact")
    return [path.name for path in files]


@contextmanager
def pinned(db,frames):
    # Only the floor changes. Keep the first WAL snapshot live while
    # advancing the floor monotonically to the same visible value.
    with closing(sqlite3.connect(db)) as reader, closing(sqlite3.connect(db)) as writer:
        assert writer.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        writer.execute("PRAGMA wal_autocheckpoint=0")
        assert writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0,0,0)
        for i in range(frames):
            writer.execute("UPDATE state_floor SET version=?",(35-frames+i,))
            writer.commit()
            if i == 0:
                reader.execute("BEGIN")
                assert reader.execute("SELECT version FROM state_floor").fetchone() == (35-frames,)
        wal = Path(str(db)+"-wal")
        def check():
            assert reader.execute("SELECT version FROM state_floor").fetchone() == (35-frames,)
            assert writer.execute("SELECT version FROM state_floor").fetchone() == (34,)
            assert wal.stat().st_size == 32+4120*frames, wal.stat().st_size
            assert writer.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        check()
        yield
        check()


def install_scope(src):
    """Opt-in coverage for a single synchronous list, never across requests."""
    from event_loop import replace
    worker = src/"dd_worker.goose"
    call = "state_kv_list_json(g_storage, w[..], b[..], prefix[..], limit, cursor[..], out)"
    text = replace(worker.read_text(), "        if !"+call+" {", """        var scoped = test_read_scope;
        for id in g_storage.shard_dbs {
            if id < 0 { scoped = false; break; }
        }
        let generation = js_slots[msg.slot].instance;
        let token = if scoped { ddsql::begin_reads_v1(generation) } else { 0 };
        if scoped && token <= 0 { reply.kind = VK_NULL; return; }
        let listed = """+call+""";
        if scoped && test_list_cancel {
            test_list_cancel = false;
            test_retiring_slot = msg.slot;
            js_abort(msg.slot,"cancel list before delivery");
        }
        let lane = js_slots[msg.slot];
        let deliver = listed && js_owner_live(msg) && generation > 0 && !lane.aborted && !lane.retiring && lane.instance == generation;
        let released = if scoped { ddsql::end_reads_v1(generation, token, deliver) } else { 1 };
        // Never reuse an executor with uncertain read-mark ownership.
        assert(released >= 0);
        if scoped && test_retiring_slot == msg.slot {
            assert(released == 0);
            report_cut("discard",msg.slot,generation,token);
        }
        if !deliver || released != 1 {""")
    worker.write_text("import sqlite.sql_abi;\nvar test_read_scope: bool = false;\n"+text)
    server = src/"dd_server.goose"
    server.write_text(replace(server.read_text(),'        if s == "--test-launcher"',
                       '''        if s == "--test-scoped-list" { test_read_scope = true; }
        else if s == "--test-launcher"'''))


@contextmanager
def serve(binary,root,reference,trace,scoped=False,events=None,leaders=None):
    public,private = free_port(),free_port()
    while public == private:
        private = free_port()
    args = [binary] if reference else [binary,"--allow-files",".","--"]
    args.extend(["--bind-public-addr",f"127.0.0.1:{public}","--bind-private-addr",f"127.0.0.1:{private}",
                 "--private-token",secrets.token_hex(24),"--data-dir",str(root) if reference else "",
                 "--public-base-domain","example.com"])
    if scoped:
        assert not reference
        args.append("--test-scoped-list")
    if trace:
        args = ["/usr/bin/strace","-qq","-ff","-yy","-s","0","-e","trace=pread64,read,mmap","-o",trace/"calls",*args]
    env = {"DD_SCRIPTW_NATIVE":"0","PATH":os.environ["PATH"]} if reference else {}
    with live.ev.adopt_orphans(), subprocess.Popen(args,cwd=root,env=env,start_new_session=True,
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
        try:
            end = time.monotonic()+20
            while True:
                if proc.poll() is not None:
                    raise AssertionError((proc.returncode,proc.stderr.read()[:180]))
                try:
                    assert call(public,"healthz") == (200,b'{"ok":true}')
                    break
                except ConnectionRefusedError:
                    assert time.monotonic() < end
                    time.sleep(.01)
            if leaders is not None:
                leaders.append(proc.pid)
            yield public
            pid = proc.pid
            if trace:
                child, = live.children(proc)
                pid = int(child)
                assert Path("/proc",child,"exe").samefile(binary) and os.getpgid(pid)==proc.pid
            os.kill(pid,signal.SIGTERM)
            out,err = proc.communicate(timeout=15)
            if events is not None:
                events.extend(out.splitlines())
            assert proc.returncode == 0,(proc.returncode,out[:100],err[:160])
        finally:
            count = live.ev.drain_group(proc)
        assert count == 0


def offsets(folder):
    # Separate logs keep an unrelated blocking read in another worker
    # from splitting a pread across unfinished/resumed records.
    marks = {path:path.stat().st_size for path in folder.glob("calls.*")}
    assert marks
    return marks


def run(root,exe,reference,mode,size,files,frames,trace,n,scoped=False,*,events=None,durations=None,wal_maps=None,meter=None):
    with tempfile.TemporaryDirectory() as tmp:
        if trace:
            trace = Path(tmp)/"trace"
            trace.mkdir()
        data = Path(tmp)/"data"
        shutil.copytree(root/"data",data)
        # Release stock readers only after the last HTTP response. DD
        # can then checkpoint all 32 shards during graceful shutdown.
        with ExitStack() as servers, ExitStack() as stack:
            for file in files:
                stack.enter_context(pinned(data/"state"/file,frames))
            leaders = []
            port = servers.enter_context(serve(exe,data,reference,trace,scoped,events,leaders))
            if trace:
                start_io = offsets(trace)
            start = time.perf_counter_ns()
            cold = call(port,"read")
            cold_ms = round((time.perf_counter_ns()-start)/1e6,3)
            if trace:
                cold_counts = io_counts(trace,start_io)
            warm = [cold,call(port,"prev")]
            if trace:
                before = offsets(trace)
            samples = []
            if meter:
                meter(leaders[0])
            for i in range(n):
                key = 999 if i%2 else 1000
                start = time.perf_counter_ns()
                status,body = call(port,"prev" if i%2 else "read")
                samples.append((time.perf_counter_ns()-start)/1e6)
                assert (status,body) == warm[i%2],(mode,status,body[:120])
                if status == 200:
                    if mode=="list":
                        expected = [dict(key=f"k{i:06d}",value=value(i%1000).decode())
                                    for i in range(90001,90020) if i%101 != 99][:10]
                        assert json.loads(body)==expected,body[:160]
                    else:
                        assert body == value(key),body[:160]
                else:
                    assert not reference and status == 500 and (mode!="point" or size==1000), (status,body[:120])
                    error = {"list":b"KV list failed","point":b"Memory operation failed","compact":b"Memory operation failed",
                             "default":b"memory snapshot load failed"}[mode]
                    assert error in body,body[:140]
                if i == 0:
                    first = status
                assert first == status
            if meter:
                meter(leaders[0])
            if trace:
                if wal_maps is not None:
                    for log,end in offsets(trace).items():
                        for line in log.read_bytes()[before.get(log,0):end].splitlines():
                            if (line.startswith(b"mmap(") and b"/state/shard-" in line
                                    and b".db-wal>" in line and b" = -" not in line):
                                assert b"PROT_READ, MAP_SHARED," in line and b", 0x1000)" in line,line
                                wal_maps.append(int(line.split(b", ")[1]))
                return status,io_counts(trace,before),cold_counts
    if durations is not None:
        durations.extend(samples)
    samples.sort()
    return status,[round(samples[ceil(p*n)-1],3) for p in (.5,.95)],cold_ms


def io_counts(trace,before):
    records = []
    for log,end in offsets(trace).items():
        records.extend(log.read_bytes()[before.get(log,0):end].splitlines())
    counts = [0,0,0,0]
    for line in records:
        match = re.search(rb'(?:pread64|read)\(\d+<[^>]+/state/shard-\d+\.db(-wal)?>',line)
        if match:
            completed = re.search(rb' = (\d+)$',line)
            assert completed,line
            amount = int(completed[1])
            assert amount >= 0
            index = 2 if match[1] else 0
            counts[index] += 1
            counts[index+1] += amount
    return counts


def series(stock_dd,builds,modes):
    assert sha256(stock_dd.read_bytes()).hexdigest() == STOCK
    for mode,size in modes:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = prepare(root,stock_dd,mode,size)
            for frames in (1,33):
                ordinary = None
                for label,elf in [("stock",stock_dd),*builds]:
                    if label=="scoped" and mode!="list":
                        continue
                    args = (root,elf,label=="stock",mode,size,files,frames)
                    status,latency,cold = run(*args,None,31,label=="scoped")
                    traced,counts,initial = run(*args,True,4,label=="scoped")
                    assert traced==status
                    # Separate negative controls from comparable latency.
                    supported = label!="L70" or size==10
                    assert status == (200 if supported else 500),(mode,label,status)
                    if label=="L70" and supported:
                        assert counts[1] == 4*12*4096 and counts[3] == 4*(32+4120*frames),counts
                    if label=="indexed" and supported:
                        ordinary = initial,counts[:2]
                        statements = 42 if mode=="list" else 1
                        pages = 224 if mode=="list" else 61 if mode=="default" else 7 if size==1000 else 5
                        assert counts[1] == 4*4096*pages,counts
                        assert counts[3] == 4*statements*(32+4120*frames), counts
                    if label=="scoped":
                        assert ordinary == (initial,counts[:2]), (ordinary,initial,counts)
                        assert 0 < counts[1] <= 4*4096*300, counts
                        assert counts[3] == 4*(32*(32+4120*frames)+10*32), counts
                    print(mode,size,frames,label,"HTTP",status,"first ms",cold,"first base/WAL calls/bytes",initial,"p50/p95 ms" if supported else "BLOCKED error p50/p95 ms",latency,
                          "base calls/bytes, WAL calls/bytes per request",[v/4 for v in counts],flush=True)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv)!=4:
        raise SystemExit("Use full_dd_native.py --persist --deployment --read-cost STOCK_DD")
    if sqlite3.sqlite_version != "3.46.1":
        raise SystemExit("requires pinned stock SQLite")
    stock_dd,control,indexed = map(Path,sys.argv[1:])
    print("::notice::Historical L70 remains an explicit 500 control for large shards. Indexed Memory and KV require HTTP 200.")
    from read_freshness import verify
    verify(stock_dd,indexed)
    series(stock_dd,[("L70",control),("indexed",indexed),("scoped",indexed)],
           [("point",10),("compact",1000),("point",1000),("default",1000),("list",100000)])
