"""Opt-in provisioned server. Restrict catalog grants to the disposable bootstrap."""
from contextlib import closing, contextmanager
import http.client
import json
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
    server.write_text("import sqlite.sql_abi;\n"+text)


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
            def post(path, obj, *, reject=None):
                if not reject:
                    return api(private,token,path,obj)
                with closing(http.client.HTTPConnection("127.0.0.1",private,timeout=20)) as c:
                    c.request("POST",path,json.dumps(obj).encode(),
                              {"Authorization":"Bearer "+token,"Content-Type":"application/json"})
                    response = c.getresponse()
                    error = json.loads(response.read())
                    assert (response.status,error["error"]) == reject,error
            yield public, post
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


def run(elf,work,rollback):
    source = ev.javascript(work).decode()
    def deployment(version):
        return dict(name="fixture",source=source.replace("fallback",version),assets=[],server_modules=[],
                    config=dict(runtime="scriptw",public=True,bindings=[]),temporary=False)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with launch(elf,root) as (port,post):
            first = post("/v1/deploy",deployment("first"))["deployment_id"]
            route(port,"first")
            post("/v1/deploy",deployment("rejected"),reject=(400,"new module requires a new generation"))
            assert ev.read(port,"ok") == b"first"
        history = {first:deployment("first")["source"]}
        stock(root,first,history)
        with launch(elf,root) as (port,_):
            route(port,"first")
        with launch(elf,root) as (port,post):
            second = post("/v1/deploy",deployment("second"))["deployment_id"]
            assert second != first
            route(port,"second")
        history[second] = deployment("second")["source"]
        stock(root,second,history)
        with launch(elf,root) as (port,post):
            command = dict(worker="fixture",deployment_id=first)
            if rollback:
                result = post("/v1/admin/rollback",command)
                assert result["deployment_id"] == first
            else:
                post("/v1/admin/rollback",command,reject=(500,"failed to load deployment"))
                print("::warning::BLOCKED DD rt_rollback deployment lookup. Retaining current deployment.",flush=True)
            expected = "first" if rollback else "second"
            active = first if rollback else second
            route(port,expected)
        stock(root,active,history)
        with launch(elf,root) as (port,_):
            route(port,expected)
        stock(root,active,history)
        print("PASS authenticated deployment, restart, replacement and stock reopen",flush=True)


if __name__ == "__main__":
    if len(sys.argv) not in (2,3) or sys.argv[2:] not in ([],["--require-rollback"]) or not __debug__:
        raise SystemExit("requires a disposable registered server and assertions")
    run(Path(sys.argv[1]),Path.cwd(),len(sys.argv)==3)
