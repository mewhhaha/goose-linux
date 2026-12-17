"""Opt-in provisioned server. Restrict catalog grants to the disposable bootstrap."""
from contextlib import closing, contextmanager
from concurrent.futures import ThreadPoolExecutor
from test_dd import children
import http.client
import json
import os
import signal
import shutil
import socket
import sqlite3
import struct
import sys
import zlib
from pathlib import Path
import secrets
import select
import subprocess
import tempfile
import time

import test_event as ev
from event_loop import replace
from test_handoff import api, free_port


def install_workers(dest, src):
    from dd_batch_stage import groups
    from dd_observer import definition
    # Only the supervisor provisions a catalog. A queued shard always
    # resolves beneath the same preopen without mkdir or symlink following.
    storage = dest/"dd_storage.goose"
    scheduler = dest/"dd_scheduler.goose"
    sched = scheduler.read_text()
    text = storage.read_text()
    projected = groups(text,sched,src)
    # Give every dispatch process an independent queue namespace. Keep
    # DD's actual job selection and SQL execution in the staged worker.
    text = text[:text.index("var db_threads:")] + definition(text,"fn dd_db_submit(") + "\n"
    for name in ("commit_step","apply_staged_group","stage_nodes","group_nodes","valid_group"):
        text += "\n"+definition(projected,"fn "+name+"(")+"\n"
    if "let socket_effect =" in projected:
        # Grouped commands already reserve a version for a socket-only
        # operation. The caller publishes actions only on a fresh receipt.
        call = definition(projected, "fn commit_step(")
        text = replace(text, call, replace(call, ", socket_effect, replay, version);", ", replay, version);"))
    text = "import sqlite.sql_abi;\n"+text+"\n"+Path(__file__).with_name("live_memory.goose").read_text()
    text = replace(text,"""    let db = dd_db_open(path[..]);
    if db < 0 { return -1; }
    if !init_state_shard_schema(db) {""","""    ddsql::allow_writes = true;
    ddsql::allow_checkpoints = true;
    ddsql::allow_storage_init = true;
    let db = dd_db_open(path[..]);
    ddsql::allow_storage_init = false;
    ddsql::allow_checkpoints = false;
    ddsql::allow_writes = false;
    if db < 0 { return -1; }
    if !init_state_shard_schema(db) {""")
    text = replace(text,"struct SqlJob {","struct SqlJob {\n    cut: i64 = 0,")
    # A startup-only barrier holds one ready guest callback until a
    # second distinct entity has finished its own snapshot. After release
    # DD alone chooses, orders and encodes the adjacent commits.
    sched = replace(sched,"// A callback owns its entity", """const FETCH_GROUP_HOLD: i64 = 8;
var held_callback: i64 = -1;

// A callback owns its entity""")
    sched = replace(sched, "    g_fetch.jobs[slot] = job;\n}\n\nconst FETCH_GROUP_HOLD", r"""    g_fetch.jobs[slot] = job;
    if loss_cut >= 4 && pending_commit(slot) {
        if held_callback < 0 {
            held_callback = slot;
            g_fetch.jobs[slot].state = FETCH_GROUP_HOLD;
            write_stdout("callback ready\n");
            flush_stdout();
        } else {
            assert(g_fetch.jobs[held_callback].shard == job.shard);
            g_fetch.jobs[held_callback].state = FETCH_WAIT;
            held_callback = -1;
        }
    }
}

const FETCH_GROUP_HOLD""")
    sched = replace(sched,"SqlJob { db: db, token: shard,", "SqlJob { db: shard+1, token: shard,")
    sched = replace(sched, "        if db < 0 || !qput(request) {", """        if pending_write {
            if loss_cut >= 4 { assert(request.group_count == 2); }
            request.cut = loss_cut;
            loss_cut = 0;
        }
        if quarantined[shard] || db < 0 || !qput(request) {""")
    sched = replace(sched, "        if pending_commit(slot) && pending_commit(next_waiter(shard)) {",
                    """        let pending_write = pending_commit(slot);
        if pending_write && pending_commit(next_waiter(shard)) {""")
    sched = replace(sched, "    let rc = if db < 0 { -1 } else { dd_db_submit",
                    "    let rc = if quarantined[shard] || db < 0 { -1 } else { dd_db_submit")
    sched = replace(sched, "        if db >= 0 && memo_memory_point(",
                    "        if !quarantined[shard] && db >= 0 && memo_memory_point(")
    sched = replace(sched, "    if g_fetch.jobs[first].op == 4 {",
                    """    if memory.floor < 0 {
        if g_fetch.jobs[first].op != 2 || !resolve_put(shard) {
            quarantined[shard] = true;
            g_memo.enabled = false;
        }
    }
    if g_fetch.jobs[first].op == 4 {""")
    sched = replace(sched, "        if ok {\n            g_storage.shard_versions[shard] = memory.floor;",
                    """        if ok || memory.committed > 0 {
            g_storage.shard_versions[shard] = memory.floor;""")
    sched = replace(sched, "fn start_batch(shard: i64) -> bool {",
                    "fn start_batch(shard: i64) -> bool {\n    if available_sql() < 0 && any_sql() { return true; }")
    sched = replace(sched, "!qput(request)", "!submit_sql(request)")
    sched = replace(sched,"tcp::wait(poll, fetch_wait_ms(250))","wait_sql(poll, fetch_wait_ms(250))")
    sched = replace(sched,"        for i in slots { pool_slot_consume(g_pending, i, g_pending.slots[i].len); }",
                    """        remember_put(shard,slots[0],slots.len);
        for i in slots { pool_slot_consume(g_pending, i, g_pending.slots[i].len); }""")
    sched = replace(sched,"            g_storage.committed_commands += count;",
                    "            confirm_put(shard);\n            g_storage.committed_commands += count;")
    # Scriptw interprets a negative KV get as a cache miss. Terminate
    # the suspended fetch on storage failure before the guest can act
    # on a fabricated missing key.
    sched = replace(sched, "        if !job.same_read {", """        if !ok {
            g_fetch.jobs[slot].can_memoize = false;
            script_evict(slot);
            complete_fetch(slot,-1,"KV storage unavailable","","");
            continue;
        }
        if !job.same_read {""")
    sched += "\nimport sqlite.sql_abi;\nimport sqlite.kv;\n"+Path(__file__).with_name("live_kv.goose").read_text()
    scheduler.write_text(sched+"\nvar quarantined: bool[STATE_SHARDS] = [false;STATE_SHARDS];\n")
    text = replace(text,"thread_fn sql_worker() {","fn sql_worker(channel: i64) {")
    text = replace(text,"return if qput(SqlJob", "var item = SqlJob")
    text = replace(text,"batch: copy(owned), .. }) { 0 }","""batch: copy(owned), .. };
    if item.write && kv_cut != 0 {
        if kv_seed { kv_seed = false; }
        else { item.cut = kv_cut; kv_cut = 0; }
    }
    return if submit_sql(item) { 0 }""")
    text = replace(text,"SqlJob { db: db, token: token,", "SqlJob { db: token+1, token: token,")
    text = replace(text,"""        let job = qget<SqlJob>();
        if job.db == 0 { return; }""","""        var record: u8[>..] = [];
        if !get_packet(channel,record,-1) || record[..] == "x" { return; }
        let serial = get_i64_le(record,0);
        var job = decode_record(record[..]);
        assert(job.token >= 0 && job.token < STATE_SHARDS && job.db == job.token+1);
        let pos = job.name_len+job.key_end;
        if job.memory {
            assert(job.name_len > 0 && job.binding_len > 0 && job.binding_len <= job.key_end &&
                   pos < job.batch.len && job.expected >= -1);
            let data = job.batch[job.name_len..];
            assert(state_shard_index(job.batch[..job.name_len],data[..job.binding_len],
                   data[job.binding_len..job.key_end]) == job.token);
        }
        let commit = job.group_count > 1 || (job.memory && job.batch[pos] == 'c');
        job.db = local_shard(job.token,commit || job.write);""")
    text = replace(text,"        var memory = MemoryResult {};\n        if job.memory {","""        var memory = MemoryResult {};
        if job.db <= 0 { ok = false; }
        else if commit { ok = route_commit(channel,job,memory,rows); }
        else if job.memory {""")
    text = replace(text,"""            if job.group_count > 1 { ok = apply_memory_group(job,memory,rows); }
            else { ok = db_batch(job.db, job.write, job.batch[..], rows); }""",
                   "            ok = db_batch(job.db, job.write, job.batch[..], rows);")
    text = replace(text, """        let token = if ok { job.token } else { -2 - job.token };
        assert(qput(SqlDone { token, memory, copy(rows) }));
        dd_notify();""","""        sql_result(record,serial,job.token,ok,memory,rows[..]);
        assert(linux::write(channel,record[..]) == record.len);
        if job.cut == 2 || job.cut == 5 || job.cut == 7 { assert(ok); stop_writer(channel); }
        assert(linux::write(channel,record[..8]) == 8);""")
    text = replace(text,'                if ok { ok = dd_db_exec(job.db, "COMMIT", "") >= 0; }',
                   """                if ok && job.cut == 6 { stop_writer(channel); }
                if ok { ok = dd_db_exec(job.db, "COMMIT", "") >= 0; }""")
    text += "\nvar kv_cut: i64 = 0;\nvar kv_seed: bool = true;\n"
    text += "\n"+Path(__file__).with_name("sql_channels.goose").read_text()
    storage.write_text(replace(text,"        if !ok { rows.clear(); }","""        if job.db > 0 {
            assert(ddsql::owner(job.db) >= 0);
            dd_db_close(job.db);
        }
        if !ok { rows.clear(); }"""))


def watch_sql(src):
    # Register the channels after the optional store-generation watcher.
    server = src/"dd_server.goose"
    server.write_text(replace(server.read_text(), "let n = tcp::wait(poll, wait_ms);",
                              "let n = wait_sql(poll, wait_ms);"))


def install_snapshot(src):
    import js_context
    js_context.install(src)
    isolates = src/"dd_isolates.goose"
    text = replace(isolates.read_text(),"    assert(qput(msg));\n    dd_notify();\n    let result = js_get_answer(js_self);","""    msg.generation = snapshot_instance;
    msg.origin = es.request_stream;
    if op == 5 {
        snapshot_serial++;
        msg.num = snapshot_serial;
    }
    assert(qput(msg));
    dd_notify();
    let result = if op == 5 { receive_snapshot(js_self,msg.num,msg.origin) } else { js_get_answer(js_self) };
    if op == 23 { release_fetch(es,msg.id); }""")
    text = replace(text,"            js_send_answer(slot, answer);","""            if msg.op == 5 { send_snapshot(msg,answer); }
            else { js_send_answer(slot, answer); }""")
    # The registered thread entry already receives the trusted slot instance.
    text = replace(text, "    js_self = slot;", "    snapshot_instance = instance;\n    js_self = slot;")
    text = replace(text,"            if !js_slots[slot].aborted { js_bridge(msg, answer); }",
                   """            if js_owner_live(msg) {
                js_bridge(msg,answer);
            } else { answer.kind = VK_NULL; }""")
    text = replace(text,"        js_slots[slot].due = msg.third;",
                   "        js_slots[slot].due = msg.third;\n        observe_suspension(slot,msg);")
    text += "\n"+Path(__file__).with_name("js_snapshot.goose").read_text()
    text += "\n"+Path(__file__).with_name("snapshot_cuts.goose").read_text()
    text = replace(text,"        let lane = js_slots[req.slot];","""        wait_for_reset(req,peer,pos,total);
        let lane = js_slots[req.slot];""")
    text = replace(text,"        if end == total { return; }","""        if end == total {
            if test_async_cuts || test_suspended_cuts { report_cut("delivered",req.slot,req.generation,req.origin); }
            if test_snapshot_cuts {
                assert(!test_cut_next);
                report_cut("complete",req.slot,req.generation,end);
                test_cut_next = true;
            }
            return;
        }""")
    text = replace(text,"    thread_wait(lane.thread);\n    js_slots[slot] = JsSlot {};","""    thread_wait(lane.thread);
    if test_retiring_slot == slot {
        test_retiring_slot = -1;
        report_cut("joined",slot,lane.thread,0);
    }
    js_slots[slot] = JsSlot {};""")
    isolates.write_text(text)
    server = src/"dd_server.goose"
    server.write_text(replace(server.read_text(),'        else if s == "--test-stage-loss"',
                       '''        else if s == "--test-snapshot-cuts" { test_snapshot_cuts = true; }
        else if s == "--test-suspended-cuts" { test_suspended_cuts = true; }
        else if s == "--test-async-cuts" { test_async_cuts = true; }
        else if s == "--test-list-cancel" { test_list_cancel = true; }
        else if s == "--test-stage-loss"'''))



def install(src, *, fault_controls=True):
    server = src/"dd_server.goose"
    text = replace(server.read_text(),"    if !rt_init(g_srv.data_dir[..], false, false) {", """    assert(g_srv.data_dir.len == 0 && g_srv.private_token.len > 0);
    let _events = tcp::completion_fd();
    start_sql_workers();
    ddsql::allow_writes = true;
    ddsql::allow_checkpoints = true;
    ddsql::allow_control_init = true;
    ddsql::allow_storage_init = true;
    let initialized = rt_init(g_srv.data_dir[..],false,false);
    ddsql::allow_storage_init = false;
    ddsql::allow_control_init = false;
    ddsql::allow_writes = false;
    ddsql::allow_checkpoints = false;
    if !initialized {""")
    text = replace(text, "    if !ascii_starts_with(path, \"/v1/invoke/\") { drain_fetches(); }",
                   """    let rotating = m == "POST" && (path == "/v1/deploy" || path == "/v1/admin/rollback");
    if rotating && defer_rotation(cidx,req) { return; }
    if !ascii_starts_with(path, "/v1/invoke/") { drain_fetches(); }
    if rotating { retire_executors(); }""")
    if fault_controls:
        text = replace(text,'        if s == "--help" || s == "-h" {', """
        if s == "--test-launcher" { show_launcher = true; }
        else if s == "--test-stage-loss" { loss_cut = 1; }
        else if s == "--test-receipt-loss" { loss_cut = 2; }
        else if s == "--test-unkeyed-loss" { loss_cut = 3; }
        else if s == "--test-group-stage" { loss_cut = 4; }
        else if s == "--test-group-receipt" { loss_cut = 5; }
        else if s == "--test-kv-queued" { kv_cut = 9; }
        else if s == "--test-kv-stage" { kv_cut = 6; }
        else if s == "--test-kv-receipt" { kv_cut = 7; }
        else if s == "--test-kv-unknown" { kv_cut = 7; kv_seed = false; }
        else if s == "--help" || s == "-h" {""")
        text = replace(text, "    init_fetches();","    g_srv.script_timeout_ms = 5000;\n    init_fetches();")
    text = replace(text,"        pump_drain();","        pump_drain();\n        resume_rotation(req);")
    text = replace(text,"        var wait_ms = fetch_wait_ms(poll_ms);","""        var wait_ms = fetch_wait_ms(poll_ms);
        if rotation_handle >= 0 {
            let left = max(0,(rotation_deadline-clock_ns()+999999)/1000000);
            if wait_ms < 0 || left < wait_ms { wait_ms = left; }
        }""")
    rotation = Path(__file__).with_name("rotation.goose").read_text()
    if not fault_controls:
        rotation = replace(rotation, '    write_stdout("draining\\n");\n    flush_stdout();\n', "")
    server.write_text("import sqlite.sql_abi;\n"+text+rotation)
    scheduler = src/"dd_scheduler.goose"
    scheduler.write_text(scheduler.read_text()+"""
// The event loop has exclusive admission while handling the control
// request. No lane can resume after its old core inbox is reused.
fn retire_executors() {
    assert(g_fetch.active == 0);
    for slot in SCRIPTW_SLOTS {
        assert(g_fetch.jobs[slot].state == FETCH_FREE);
        g_fetch.idle_since[slot] = 0;
    }
    for busy in g_fetch.busy { assert(!busy); }
    for lane in sql_channels { assert(lane.shard < 0); }
    join_script_executors();
    let _,pending = qpoll<ScriptResult>();
    assert(!pending);
}
""")
    tcp = src/"platform/tcp.goose"
    code = tcp.read_text()
    for address in ("LOOPBACK", "LOOPBACK6"):
        call = f"linux::listen(linux::{address}, port, 64)"
        code = replace(code, "return "+call+";", "return remember_socket("+call+");")
    accepted = "    let n = remember_socket(linux::accept(fd));"
    if fault_controls:
        accepted += "\n    if n >= 0 { assert(linux::send_buffer(n,4096) == 0); }"
    code = replace(code, "    let n = linux::accept(fd);", accepted)
    code = replace(code,"fn socket_close(fd: i64) {","fn socket_close(fd: i64) { forget_socket(fd);")
    tcp.write_text(code + Path(__file__).with_name("socket_owners.goose").read_text())
    for name,entries in (("scriptw/host.goose",("script_core(core: i64, pin: i64)", "script_thread(lane: i64)")),
                         ("dd_encoder.goose" if (src/"dd_encoder.goose").is_file() else "dd_encoding.goose",("encoding_worker(lane: i64)",))):
        target = src/name
        code = target.read_text()
        if "import platform.tcp;" not in code:
            code = "import platform.tcp;\n"+code
        for entry in entries:
            marker = "thread_fn "+entry+" {"
            code = replace(code,marker,marker+"\n    tcp::detach_server_sockets();")
        target.write_text(code)


def read_templates(proc,elf):
    assert select.select([proc.stdout],[],[],5)[0]
    proc.launcher,proc.backup = map(int,proc.stdout.readline().split())
    assert proc.launcher != proc.backup
    for pid in (proc.launcher,proc.backup):
        assert str(pid) in children(proc)
        assert Path("/proc",str(pid),"exe").samefile(elf)
        assert os.getpgid(pid) == proc.pid


@contextmanager
def launch(elf, root, cut=0, *, report_launcher=False, read_cut=None):
    public, private = free_port(), free_port()
    while public == private:
        private = free_port()
    token = secrets.token_hex(24)
    args = [elf,"--allow-files",".","--","--bind-public-addr",f"127.0.0.1:{public}",
            "--bind-private-addr",f"127.0.0.1:{private}","--private-token",token,
            "--data-dir","","--public-base-domain","example.com"]
    if read_cut is not None:
        assert not cut and not report_launcher and read_cut in ("snapshot","async","suspended","list")
        args.extend(["--test-"+read_cut+"-cuts"] if read_cut!="list" else
                    ["--test-scoped-list","--test-list-cancel"])
    if report_launcher:
        args.append("--test-launcher")
    if cut:
        args.append({1:"--test-stage-loss",2:"--test-receipt-loss",3:"--test-unkeyed-loss",
                     4:"--test-group-stage",5:"--test-group-receipt",
                     6:"--test-kv-stage",7:"--test-kv-receipt",8:"--test-kv-unknown",
                     9:"--test-kv-queued"}[cut])
    with ev.adopt_orphans(), subprocess.Popen(args,cwd=root,env={},start_new_session=True,
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0) as p:
        try:
            assert select.select([p.stderr],[],[],15)[0], "no startup banner"
            banner = p.stderr.readline()
            assert banner.startswith(b"dd_server (Goose): public=http://127.0.0.1:"),banner
            assert ev.read(public,"healthz")==b'{"ok":true}'
            assert ev.read(private,"healthz")==b'{"ok":true}'
            ev.read(private,"metrics",401)
            print("PASS loopback listeners and private authorization",flush=True)
            def post(path,obj,expected=200):
                if expected == 200:
                    return api(private,token,path,obj)
                with closing(http.client.HTTPConnection("127.0.0.1",private,timeout=5)) as conn:
                    conn.request("POST",path,json.dumps(obj).encode(),
                                 {"Authorization":"Bearer "+token,"Content-Type":"application/json"})
                    reply = conn.getresponse()
                    body = reply.read()
                    assert reply.status == expected,(reply.status,body[:128])
                    return body
            if report_launcher:
                read_templates(p,elf)
            yield public, post, p
            p.terminate()
            out,err = p.communicate(timeout=10)
            assert (p.returncode,out,err)==(0,b"",b""),(p.returncode,out,err[:256])
        finally:
            count = ev.drain_group(p)
        assert not count


def stock_memory(root, keys, *, paired=False):
    # Read a copy without the original shared index. Stock owns recovery.
    with tempfile.TemporaryDirectory() as tmp:
        src = root/"state/shard-12.db"
        dest = Path(tmp)/src.name
        shutil.copyfile(src,dest)
        wal = src.with_name(src.name+"-wal")
        if wal.exists():
            shutil.copyfile(wal,Path(tmp)/wal.name)
        with closing(sqlite3.connect(dest)) as db:
            def rows(query):
                return db.execute("SELECT "+query).fetchall()
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            count = len(keys)
            def value(n):
                return ('{"$dd":1,"o":[],"r":%d}' % n).encode()
            assert rows("* FROM state_floor") == [(1,count)]
            if paired and keys:
                commands = [("73","first",1),("86","second",2)]
                assert rows("* FROM memory_meta ORDER BY entity_key") == [
                    ("w","M",e,i,1) for e,_,i in commands]
                assert rows("* FROM memory_state ORDER BY entity_key") == [
                    ("w","M",e,"count",value(1),"v1",0,i) for e,_,i in commands]
                assert rows("* FROM memory_commands ORDER BY revision") == [
                    ("w","M",e,k,value(1),i) for e,k,i in commands]
                assert rows("entity_key,effect_id,revision,ordinal,kind,payload_blob,status,attempt_count "
                            "FROM memory_outbox ORDER BY revision") == [
                    (e,str(i)+":0",i,0,"counter",value(1),"pending",0) for e,_,i in commands]
                return
            assert rows("* FROM memory_meta") == ([("w","M","73",count,1)] if count else [])
            assert rows("* FROM memory_state") == ([("w","M","73","count",value(count),"v1",0,count)] if count else [])
            assert rows("* FROM memory_commands ORDER BY revision") == [
                ("w","M","73",key,value(i),i) for i,key in enumerate(keys,1)]
            assert rows("worker,binding,entity_key,effect_id,revision,ordinal,kind,payload_blob,status,"
                        "attempt_count FROM memory_outbox ORDER BY revision") == [
                ("w","M","73",str(i)+":0",i,0,"counter",value(i),"pending",0)
                for i in range(1,count+1)]


def stock(root,active,history,*,worker="fixture"):
    # Discard the shared index. Prove that an independent first owner
    # recovers the intended rows without touching the next server's files.
    with tempfile.TemporaryDirectory() as tmp:
        for basename in ("control.db","cache.db"):
            src = root/basename
            dst = Path(tmp)/basename
            shutil.copyfile(src,dst)
            wal = root/(basename+"-wal")
            if wal.exists():
                shutil.copyfile(wal,Path(tmp)/wal.name)
            with closing(sqlite3.connect(dst)) as db:
                assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                if basename == "control.db":
                    assert db.execute("SELECT worker_name,deployment_id FROM active_deployments").fetchall() == [(worker,active)]
                    assert dict(db.execute("SELECT deployment_id,source FROM deployments")) == history
                else:
                    assert db.execute("SELECT count(*) FROM cache_entries").fetchone() == (0,)


def workers(proc):
    ids = set(children(proc))
    assert len(ids) == 11, ids  # Two launchers, one core, four SQL supervisors, two reserves, two encoders.
    channels = 0
    for pid in ids:
        files = Path("/proc")/pid/"fd"
        n = sum(str(f.readlink()).startswith("socket:") for f in files.iterdir())
        assert n in (0,1,2), (pid,n)
        channels += n
    assert channels == 12,channels
    return ids


def footprint(proc):
    server = Path("/proc")/str(proc.pid)
    # An HTTP body can reach the client just before the server closes
    # its accepted fd. Wait only for that close, with the same deadline
    # as the request. No other descriptor or map gets a grace period.
    deadline = time.monotonic()+5
    while True:
        try:
            handles = sorted(str(f.readlink()) for f in (server/"fd").iterdir())
        except FileNotFoundError:
            handles = []
        if sum(h.startswith("socket:") for h in handles) == 10:
            break
        assert proc.poll() is None and time.monotonic() < deadline, handles
        time.sleep(.005)
    maps = (server/"maps").read_text().splitlines()
    # Compare anonymous executable extents without requiring fixed addresses.
    code = sorted(int(end,16)-int(start,16) for line in maps
                  if "x" in line.split()[1] and len(line.split()) == 5
                  for start,end in [line.split()[0].split("-")])
    return handles, code


def keepalive(sock):
    sock.sendall(b"GET /ok HTTP/1.1\r\nHost: w.example.com\r\nConnection: keep-alive\r\n\r\n")
    with ev.response(sock) as r:
        assert not r.will_close
        return r.read()


def rotate(port,proc,post,path,command,cancel):
    with socket.create_connection(("127.0.0.1",port),timeout=3) as peer:
        old = keepalive(peer)
        result = rotate_stream(port,proc,post,path,command,cancel,peer,old)
        assert keepalive(peer) == (b"second" if old == b"first" else b"first")
    return result


def rotate_stream(port,proc,post,path,command,cancel,peer,old):
    before = workers(proc)
    with ThreadPoolExecutor(1) as pool, ev.request(
            port,"mutate",host="w.example.com",encoding="gzip",body=ev.BLOCK,slow=True) as sock, ev.response(sock) as reply:
        assert reply.chunked and reply.getheader("Content-Encoding") == "gzip"
        decoder = zlib.decompressobj(31)
        prefix = decoder.decompress(reply.read(128))
        assert prefix and ev.BLOCK.startswith(prefix) and not decoder.eof
        result = pool.submit(post,path,command)
        assert select.select([proc.stdout],[],[],5)[0], "control request failed to enter drain"
        assert proc.stdout.readline() == b"draining\n" and not result.done()
        assert keepalive(peer) == old
        assert ev.read(port,"ok",host="w.example.com") == old and not result.done()
        if cancel:
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack("ii",1,0))
        else:
            assert prefix + decoder.decompress(reply.read()) == ev.BLOCK*8
            assert decoder.eof and not (decoder.unused_data or decoder.unconsumed_tail)
    response = result.result(timeout=12)
    remaining = set(children(proc))
    assert len(remaining)==10 and remaining < before, (before,remaining)
    for pid in remaining:
        for f in (Path("/proc")/pid/"fd").iterdir():
            assert "shard-" not in str(f.readlink()), (pid,f)
    return response["deployment_id"]


def route(port,version):
    assert ev.read(port,"ok",host="w.example.com") == version.encode()
    with ev.request(port,"bulk",host="w.example.com",encoding="gzip",body=ev.BLOCK,slow=True) as sock, ev.response(sock) as reply:
        assert reply.chunked and reply.getheader("Content-Encoding") == "gzip"
        assert reply.read(3) == b"\x1f\x8b\x08"
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack("ii",1,0))
    assert ev.read(port,"ok",host="w.example.com") == version.encode()
    with ev.request(port,"bulk",host="w.example.com",encoding="gzip",body=ev.BLOCK) as sock, ev.response(sock) as reply:
        assert reply.chunked and reply.getheader("Content-Encoding") == "gzip"
        decoder = zlib.decompressobj(31)
        assert decoder.decompress(reply.read()) == ev.BLOCK*8
        assert decoder.eof and not (decoder.unused_data or decoder.unconsumed_tail)
    print("PASS reset and subsequent gzip",version,flush=True)


def milestone(proc, label):
    available = select.select([proc.stdout,proc.stderr],[],[],4)[0]
    if proc.stderr in available:
        raise AssertionError((label,proc.stderr.read(380)))
    assert proc.stdout in available, (label,proc.poll())
    actual = proc.stdout.readline()
    assert actual == label+b"\n", (label,actual)


def writer_pid(proc,elf):
    assert select.select([proc.stdout],[],[],5)[0]
    expected = int(proc.stdout.readline())
    milestone(proc,b"writer paused")
    # Only the disposable server's four SQL supervisors can have children.
    direct = children(proc)
    matches = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")",1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if fields[1] not in direct or int(stat.parent.name) != expected:
            continue
        child = stat.parent
        writer = int(child.name)
        assert (child/"exe").samefile(elf)
        assert os.getpgid(writer) == proc.pid
        targets = [str(fd.readlink()) for fd in (child/"fd").iterdir()]
        assert sum(path.startswith("socket:") for path in targets) == 1, targets
        matches.append(writer)
    writer, = matches
    return writer


def loss(elf, deployment, cut):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        first_deploy = deployment("first")
        if cut == 3:
            first_deploy["source"] = replace(first_deploy["source"],',{idempotencyKey:retry?"second":"first"}',"")
        with launch(elf,root,cut) as (port,post,proc):
            first = post("/v1/deploy",first_deploy)["deployment_id"]
            route(port,"first")
            original = workers(proc)
            with ThreadPoolExecutor(2) as pool:
                pending = pool.submit(ev.read,port,"count",500,host="w.example.com")
                writer = writer_pid(proc,elf)
                activation = pool.submit(post,"/v1/deploy",deployment("second"))
                milestone(proc,b"draining")
                assert not (pending.done() or activation.done())
                os.kill(writer,signal.SIGKILL)
                milestone(proc,{1:b"prior",2:b"discarded published receipt",3:b"quarantined"}[cut])
                assert b"Memory operation failed" in pending.result(timeout=5)
                second = activation.result(timeout=15)["deployment_id"]
            assert not Path("/proc",str(writer)).exists()
            remaining = set(children(proc))
            assert len(remaining)==10 and remaining < original
            route(port,"second")
            expected = b"second/2" if cut==2 else b"second/1"
            if cut == 3:
                for _ in range(2):
                    assert b"Memory operation failed" in ev.read(port,"count",500,host="w.example.com")
            else:
                for _ in range(2):
                    assert ev.read(port,"count",host="w.example.com") == expected
            history = {first:first_deploy["source"],second:deployment("second")["source"]}
            keys = ["first","second"] if cut==2 else ["second"]
        stock(root,second,history,worker="w")
        if cut == 3:
            stock_memory(root,[])
        else:
            stock_memory(root,keys)
        with launch(elf,root) as (port,post,proc):
            route(port,"second")
            assert ev.read(port,"count",host="w.example.com") == expected
            command = dict(worker="w",deployment_id=first)
            assert rotate(port,proc,post,"/v1/admin/rollback",command,True) == first
            route(port,"first")
            if cut==2:
                # The interrupted command is read via its durable receipt.
                assert ev.read(port,"count",host="w.example.com") == b"first/1"
        stock(root,first,history,worker="w")
        stock_memory(root,keys)
        print("PASS SIGKILL, activation, shard reuse, restart and rollback",cut,flush=True)



def dispatchers(proc, elf):
    direct = children(proc)
    rows = {}
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = path.read_text().rsplit(")",1)[1].split()
            if fields[1] not in direct or fields[0] == "Z":
                continue
            child = path.parent
            assert (child/"exe").samefile(elf)
            assert os.getpgid(int(child.name)) == proc.pid
            sockets = [str(fd.readlink()) for fd in (child/"fd").iterdir()]
            if sum(s.startswith("socket:") for s in sockets) != 1:
                continue
            assert fields[1] not in rows
            rows[fields[1]] = int(child.name)
        except (FileNotFoundError,ProcessLookupError):
            continue
    return rows


def lose_supervisor(proc,elf,pid):
    child = Path("/proc")/pid
    assert pid in children(proc) and (child/"exe").samefile(elf)
    assert os.getpgid(int(pid)) == proc.pid and pid in dispatchers(proc,elf)
    os.kill(int(pid),signal.SIGKILL)


def replacement(proc,elf,prior,lost):
    deadline = time.monotonic()+5
    while True:
        current = dispatchers(proc,elf)
        if len(current) == 4 and lost not in current:
            break
        assert time.monotonic() < deadline, (prior,current)
        time.sleep(.01)
    assert not Path("/proc",lost).exists()
    assert not Path("/proc",str(prior[lost])).exists()
    assert all(current.get(p) == v for p,v in prior.items() if p != lost)
    return current


@contextmanager
def hold_supply(proc):
    # Stop only the clean launcher of this disposable process group.
    assert str(proc.launcher) in children(proc)
    assert os.getpgid(proc.launcher) == proc.pid
    os.kill(proc.launcher,signal.SIGSTOP)
    try:
        deadline = time.monotonic()+3
        while Path("/proc",str(proc.launcher),"stat").read_text().rsplit(")",1)[1].split()[0] != "T":
            assert time.monotonic() < deadline
            time.sleep(.005)
        yield
    finally:
        if str(proc.launcher) in children(proc):
            os.kill(proc.launcher,signal.SIGCONT)


def empty_reserves(proc,elf):
    lanes = dispatchers(proc,elf)
    for _ in range(2):
        lost = sorted(lanes)[0]
        lose_supervisor(proc,elf,lost)
        lanes = replacement(proc,elf,lanes,lost)
    return lanes


def full_pool(proc,elf,expected):
    deadline = time.monotonic()+5
    while True:
        lanes = dispatchers(proc,elf)
        if len(lanes) == 4 and len(children(proc)) == expected:
            return lanes
        assert proc.poll() is None and time.monotonic() < deadline, (lanes,children(proc))
        time.sleep(.01)


def bounded_snapshot(proc):
    handles,maps = footprint(proc)
    return sorted("socket" if h.startswith("socket:") else h for h in handles),maps


def idle_replacement(elf, deployment):
    # No in-flight SQL work or completion event can wake the supervisors.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cmd = deployment("first")
        with launch(elf,root,report_launcher=True) as (port,post,proc):
            active = post("/v1/deploy",cmd)["deployment_id"]
            route(port,"first")
            assert ev.read(port,"count",host="w.example.com") == b"first/1"
            ids = workers(proc)
            stable = footprint(proc)
            lanes = dispatchers(proc,elf)
            assert len(lanes) == 4
            for _ in range(2):
                for supervisor in sorted(lanes):
                    old = lanes[supervisor]
                    os.kill(old,signal.SIGKILL)
                    deadline = time.monotonic()+4
                    while True:
                        current = dispatchers(proc,elf)
                        if current.keys() == lanes.keys() and current[supervisor] != old:
                            break
                        assert time.monotonic() < deadline, (lanes,current)
                        time.sleep(.01)
                    assert not Path("/proc",str(old)).exists()
                    assert all(current[k] == v for k,v in lanes.items() if k != supervisor)
                    lanes = current
                    assert ev.read(port,"count",host="w.example.com") == b"first/1"
                    assert workers(proc) == ids
            assert footprint(proc) == stable
            baseline = bounded_snapshot(proc)
            for cycle in range(3):
                with socket.create_connection(("127.0.0.1",port),timeout=4) as peer:
                    assert keepalive(peer) == b"first"
                    with hold_supply(proc):
                        if cycle == 1:
                            # An idle reserve can disappear before promotion.
                            lanes = dispatchers(proc,elf)
                            unused = set(children(proc))-set(lanes)-{str(proc.launcher),str(proc.backup)}
                            spares = [p for p in unused if any(str(f.readlink()).startswith("socket:")
                                      for f in Path("/proc",p,"fd").iterdir())]
                            assert len(spares) == 2
                            for pid in spares:
                                assert Path("/proc",pid,"exe").samefile(elf)
                                assert os.getpgid(int(pid)) == proc.pid and pid in children(proc)
                                os.kill(int(pid),signal.SIGKILL)
                            deadline = time.monotonic()+4
                            while any(Path("/proc",p).exists() for p in spares):
                                assert time.monotonic() < deadline
                                time.sleep(.01)
                            assert dispatchers(proc,elf) == lanes
                        else:
                            lanes = empty_reserves(proc,elf)
                        assert len(children(proc)) == 9
                        for pid in list(lanes):
                            lose_supervisor(proc,elf,pid)
                        deadline = time.monotonic()+5
                        while len(children(proc)) != 5 or any(Path("/proc",str(p)).exists()
                                                                for p in lanes.values()):
                            assert proc.poll() is None and time.monotonic() < deadline
                            time.sleep(.01)
                        assert not dispatchers(proc,elf)
                        assert keepalive(peer) == b"first"
                        assert b"Memory operation failed" in ev.read(port,"retry",500,host="w.example.com")
                        assert keepalive(peer) == b"first"
                    full_pool(proc,elf,11)
                    workers(proc)
                    assert keepalive(peer) == b"first"
                    assert ev.read(port,"count",host="w.example.com") == b"first/1"
                assert bounded_snapshot(proc) == baseline
            for mode in ("idle","passive","pending"):
                with socket.create_connection(("127.0.0.1",port),timeout=4) as peer:
                    assert keepalive(peer) == b"first"
                    lanes = dispatchers(proc,elf)
                    lost,successor = proc.launcher,proc.backup
                    if mode == "passive":
                        lost,successor = successor,lost
                    assert str(lost) in children(proc) and os.getpgid(lost) == proc.pid
                    assert Path("/proc",str(lost),"exe").samefile(elf)
                    if mode == "pending":
                        with hold_supply(proc):
                            lanes = empty_reserves(proc,elf)
                            assert keepalive(peer) == b"first"
                            os.kill(lost,signal.SIGKILL)
                    else:
                        os.kill(lost,signal.SIGKILL)
                    read_templates(proc,elf)
                    assert proc.launcher == successor and not Path("/proc",str(lost)).exists()
                    assert full_pool(proc,elf,11) == lanes
                    assert keepalive(peer) == b"first"
                    assert ev.read(port,"count",host="w.example.com") == b"first/1"
                assert bounded_snapshot(proc) == baseline
            print("PASS active, passive and pending launcher loss, same peer and SQL lanes",flush=True)
        stock(root,active,{active:cmd["source"]},worker="w")
        stock_memory(root,["first"])
        print("PASS eight idle dispatcher losses, three complete SQL pool exhaustions and refills, stable descriptors and keep-alive",flush=True)


def grouped_loss(elf, deployment, cut, *, outer=False):
    # 73 and 86 hash to shard 12 for w/M. Hold one ready callback at
    # the test barrier so both enter DD's ordinary adjacent-commit branch.
    cmd = deployment("first")
    cmd["source"] = replace(cmd["source"], 'env.M.get("73")', 'env.M.get(retry?"86":"73")')
    def request(port,path,status=200):
        return ev.read(port,path,status,host="w.example.com")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with launch(elf,root,cut) as (port,post,proc):
            first = post("/v1/deploy",cmd)["deployment_id"]
            route(port,"first")
            with ThreadPoolExecutor(2) as pool, ev.request(
                    port,"bulk",host="w.example.com",encoding="gzip",body=ev.BLOCK,slow=True
                    ) as client, ev.response(client) as reply:
                assert reply.chunked and reply.getheader("Content-Encoding") == "gzip"
                prefix = reply.read(128)
                a = pool.submit(request,port,"count",500)
                milestone(proc,b"callback ready")
                b = pool.submit(request,port,"retry",500)
                assert not a.done() and not b.done()
                assert request(port,"ok") == b"first"
                original = dispatchers(proc,elf)
                victim = writer_pid(proc,elf)
                assert victim in original.values()
                supervisor, = (p for p,v in original.items() if v == victim)
                if outer:
                    lose_supervisor(proc,elf,supervisor)
                else:
                    os.kill(victim,signal.SIGKILL)
                    milestone(proc,b"prior" if cut==4 else b"discarded published receipt")
                for pending in a,b:
                    assert b"Memory operation failed" in pending.result(timeout=5)
                assert zlib.decompress(prefix+reply.read(),31) == ev.BLOCK*8
                if outer:
                    replacement(proc,elf,original,supervisor)
                else:
                    updated = dispatchers(proc,elf)
                    assert original.keys() == updated.keys() and set(original.values())-set(updated.values()) == {victim}
            assert request(port,"ok") == b"first"
            if cut==5:
                assert request(port,"count") == request(port,"retry") == b"first/1"
        stock(root,first,{first:cmd["source"]},worker="w")
        stock_memory(root,[] if cut==4 else ["first","second"],paired=True)
        with launch(elf,root) as (port,_,_):
            assert request(port,"count") == request(port,"retry") == b"first/1"
        stock_memory(root,["first","second"],paired=True)
        print("PASS grouped callback loss, existing gzip client, stock rows and restart",cut,"outer" if outer else "inner",flush=True)


def occupied(elf,deployment):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cmd = deployment("first")
        with launch(elf,root) as (port,post,proc):
            active = post("/v1/deploy",cmd)["deployment_id"]
            path = "/v1/deploy"
            with ThreadPoolExecutor(1) as pool, ev.request(
                    port,"bulk",host="w.example.com",encoding="gzip",body=ev.BLOCK,slow=True
                    ) as client, ev.response(client) as reply:
                prefix = reply.read(128)
                pending = pool.submit(post,path,deployment("second"),503)
                milestone(proc,b"draining")
                assert b"rotation pending" in post(path,deployment("other"),409)
                assert ev.read(port,"ok",host="w.example.com") == b"first"
                assert b"rotation timed out" in pending.result(timeout=4)
                assert zlib.decompress(prefix+reply.read(),31) == ev.BLOCK*8
            route(port,"first")
        stock(root,active,{active:cmd["source"]},worker="w")
        print("PASS competing rotation rejected, timed-out rotation left history unchanged",flush=True)


def run(elf,work):
    source = ev.javascript(work).decode()
    source = replace(source, 'fetch(req) {\n    if (req.url.endsWith("/bulk")) {', """fetch(req,env) {
    const mutate=req.url.endsWith("/mutate");
    const retry=req.url.endsWith("/retry");
    if (mutate || retry || req.url.endsWith("/count")) {
      const r=await env.M.get("73").atomic(tx=>{
        const n=(tx.get("count")||0)+1;
        tx.put("count",n);
        tx.emit("counter",n);
        return n;
      },{idempotencyKey:retry?"second":"fallback"});
      if (!mutate) return new Response("fallback/"+String(r));
    }
    if (mutate || req.url.endsWith("/bulk")) {""")

    def deployment(version):
        return dict(name="w",source=source.replace("fallback",version),assets=[],server_modules=[],
                    config=dict(runtime="scriptw",public=True,bindings=[dict(type="memory",binding="M")]),
                    temporary=False)

    from kv_loss import check_kv
    check_kv(elf,work)
    occupied(elf,deployment)
    idle_replacement(elf,deployment)
    for cut in (4,5):
        grouped_loss(elf,deployment,cut)
        grouped_loss(elf,deployment,cut,outer=True)
    for cut in (1,2,3):
        loss(elf,deployment,cut)

    def replay(port):
        assert ev.read(port,"retry",host="w.example.com") == b"first/2"
        assert ev.read(port,"count",host="w.example.com") == b"first/1"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with launch(elf,root) as (port,post,proc):
            first = post("/v1/deploy",deployment("first"))["deployment_id"]
            route(port,"first")
            second = rotate(port,proc,post,"/v1/deploy",deployment("second"),False)
            assert first != second
            route(port,"second")
        history = {first:deployment("first")["source"],second:deployment("second")["source"]}
        stock(root,second,history,worker="w")
        stock_memory(root,["first"])
        with launch(elf,root) as (port,post,proc):
            route(port,"second")
            command = dict(worker="w",deployment_id=first)
            assert rotate(port,proc,post,"/v1/admin/rollback",command,True)==first
            route(port,"first")
            replay(port)
            # Rotate between both existing IDs without a fresh supervisor.
            # Reuse each old receipt during both drain and reset.
            steady = footprint(proc)
            assert steady[1], "expected anonymous native code"
            for cycle in range(3):
                for target,version in ((second,"second"),(first,"first")):
                    command = dict(worker="w",deployment_id=target)
                    cancel = (cycle%2 == 0) == (target == second)
                    assert rotate(port,proc,post,"/v1/admin/rollback",command,cancel) == target
                    route(port,version)
                    if target == first:
                        replay(port)
                        observed = footprint(proc)
                        assert observed == steady, (observed,steady)
            print("PASS six further warm rollbacks, stable supervisor fds and anonymous code bytes",
                  len(steady[0]),sum(steady[1]),flush=True)
        stock(root,first,history,worker="w")
        stock_memory(root,["first","second"])
        with launch(elf,root) as (port,_,proc):
            route(port,"first")
            workers(proc)
            replay(port)
        stock(root,first,history,worker="w")
        stock_memory(root,["first","second"])
        print("PASS deployed Memory, lost response, both receipts and stock shard recovery",flush=True)
        print("PASS authenticated warm deployment, drain, rollback, reset, restart and stock reopen",flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not __debug__:
        raise SystemExit("requires a disposable registered server and assertions")
    run(Path(sys.argv[1]),Path.cwd())
