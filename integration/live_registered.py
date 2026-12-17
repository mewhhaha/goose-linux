"""Opt-in provisioned server. Restrict catalog grants to the disposable bootstrap."""
from contextlib import closing, contextmanager
from concurrent.futures import ThreadPoolExecutor
from test_dd import children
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

import test_event as ev
from event_loop import replace
from test_handoff import api, free_port


def install(src):
    server = src/"dd_server.goose"
    text = replace(server.read_text(),"    if !rt_init(g_srv.data_dir[..], false, false) {", """    assert(g_srv.data_dir.len == 0 && g_srv.private_token.len > 0);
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
    if rotating && g_fetch.active > 0 { write_stdout("draining\\n"); flush_stdout(); }
    if !ascii_starts_with(path, "/v1/invoke/") { drain_fetches(); }
    if rotating { retire_executors(); }""")
    text = replace(text, "    init_fetches();","    g_srv.script_timeout_ms = 5000;\n    init_fetches();")
    server.write_text("import sqlite.sql_abi;\n"+text)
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
    join_script_executors();
    let _,pending = qpoll<ScriptResult>();
    assert(!pending);
}
""")
    tcp = src/"platform/tcp.goose"
    code = replace(tcp.read_text(),"return linux::listen(linux::LOOPBACK, port, 64);",
                   "return remember_socket(linux::listen(linux::LOOPBACK, port, 64));")
    code = replace(code,"    let n = linux::accept(fd);","""    let n = remember_socket(linux::accept(fd));
    if n >= 0 { assert(linux::send_buffer(n,4096) == 0); }""")
    code = replace(code,"fn socket_close(fd: i64) {","fn socket_close(fd: i64) { forget_socket(fd);")
    tcp.write_text(code + Path(__file__).with_name("socket_owners.goose").read_text())
    for name,entries in (("scriptw/host.goose",("script_core(core: i64, pin: i64)", "script_thread(lane: i64)")),
                         ("dd_encoding.goose",("encoding_worker(lane: i64)",))):
        target = src/name
        code = target.read_text()
        if "import platform.tcp;" not in code:
            code = "import platform.tcp;\n"+code
        for entry in entries:
            marker = "thread_fn "+entry+" {"
            code = replace(code,marker,marker+"\n    tcp::detach_server_sockets();")
        target.write_text(code)


@contextmanager
def launch(elf, root):
    public, private = free_port(), free_port()
    while public == private:
        private = free_port()
    token = secrets.token_hex(24)
    args = [elf,"--allow-files",".","--","--bind-public-addr",f"127.0.0.1:{public}",
            "--bind-private-addr",f"127.0.0.1:{private}","--private-token",token,
            "--data-dir","","--public-base-domain","example.com"]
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
            def post(path,obj):
                return api(private,token,path,obj)
            yield public, post, p
            p.terminate()
            out,err = p.communicate(timeout=10)
            assert (p.returncode,out,err)==(0,b"",b""),(p.returncode,out,err[:256])
        finally:
            count = ev.drain_group(p)
        assert not count


def stock(root,active,history):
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
                    assert db.execute("SELECT worker_name,deployment_id FROM active_deployments").fetchall() == [("fixture",active)]
                    assert dict(db.execute("SELECT deployment_id,source FROM deployments")) == history
                else:
                    assert db.execute("SELECT count(*) FROM cache_entries").fetchone() == (0,)


def workers(proc):
    ids = set(children(proc))
    assert len(ids) == 3, ids  # One native core, two persistent encoders.
    for pid in ids:
        files = Path("/proc")/pid/"fd"
        assert not any(str(f.readlink()).startswith("socket:") for f in files.iterdir()),pid
    return ids


def rotate(port,proc,post,path,command,cancel):
    before = workers(proc)
    with ThreadPoolExecutor(1) as pool, ev.request(
            port,"bulk",encoding="gzip",body=ev.BLOCK,slow=True) as sock, ev.response(sock) as reply:
        assert reply.chunked and reply.getheader("Content-Encoding") == "gzip"
        decoder = zlib.decompressobj(31)
        prefix = decoder.decompress(reply.read(128))
        assert prefix and ev.BLOCK.startswith(prefix) and not decoder.eof
        result = pool.submit(post,path,command)
        assert select.select([proc.stdout],[],[],5)[0], "control request failed to enter drain"
        assert proc.stdout.readline() == b"draining\n" and not result.done()
        if cancel:
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack("ii",1,0))
        else:
            assert prefix + decoder.decompress(reply.read()) == ev.BLOCK*8
            assert decoder.eof and not (decoder.unused_data or decoder.unconsumed_tail)
    response = result.result(timeout=12)
    encoders = set(children(proc))
    assert len(encoders)==2 and encoders < before, (before,encoders)
    return response["deployment_id"]


def route(port,version):
    assert ev.read(port,"ok") == version.encode()
    with ev.request(port,"bulk",encoding="gzip",body=ev.BLOCK,slow=True) as sock, ev.response(sock) as reply:
        assert reply.chunked and reply.getheader("Content-Encoding") == "gzip"
        assert reply.read(3) == b"\x1f\x8b\x08"
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack("ii",1,0))
    assert ev.read(port,"ok") == version.encode()
    with ev.request(port,"bulk",encoding="gzip",body=ev.BLOCK) as sock, ev.response(sock) as reply:
        assert reply.chunked and reply.getheader("Content-Encoding") == "gzip"
        decoder = zlib.decompressobj(31)
        assert decoder.decompress(reply.read()) == ev.BLOCK*8
        assert decoder.eof and not (decoder.unused_data or decoder.unconsumed_tail)
    print("PASS reset and subsequent gzip",version,flush=True)


def run(elf,work):
    source = ev.javascript(work).decode()
    def deployment(version):
        return dict(name="fixture",source=source.replace("fallback",version),assets=[],server_modules=[],
                    config=dict(runtime="scriptw",public=True,bindings=[]),temporary=False)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with launch(elf,root) as (port,post,proc):
            first = post("/v1/deploy",deployment("first"))["deployment_id"]
            route(port,"first")
            second = rotate(port,proc,post,"/v1/deploy",deployment("second"),False)
            assert first != second
            route(port,"second")
        history = {first:deployment("first")["source"],second:deployment("second")["source"]}
        stock(root,second,history)
        with launch(elf,root) as (port,post,proc):
            route(port,"second")
            command = dict(worker="fixture",deployment_id=first)
            assert rotate(port,proc,post,"/v1/admin/rollback",command,True)==first
            route(port,"first")
        stock(root,first,history)
        with launch(elf,root) as (port,_,proc):
            route(port,"first")
            workers(proc)
        stock(root,first,history)
        print("PASS authenticated warm deployment, drain, rollback, reset, restart and stock reopen",flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not __debug__:
        raise SystemExit("requires a disposable registered server and assertions")
    run(Path(sys.argv[1]),Path.cwd())
