"""Real DD control transactions and a single direct-AOT generation supervisor."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import select
import signal
import socket
import sqlite3
import struct
import subprocess
import tempfile
import time

import test_event as ev
from test_handoff import stock
from worker_usage import usage


def backup(db, target):
    candidate = target.with_suffix(".next")
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True)) as live, \
         closing(sqlite3.connect(candidate)) as dest:
        live.backup(dest)
        assert dest.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
        assert dest.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    candidate.replace(target)


class Server:
    def __init__(self, proc, channel, root):
        self.proc, self.channel = proc, channel
        self.path = root/"control.db"
        self.serial = 0
        self.port = self.receive("listen")

    def receive(self, expected):
        assert select.select([self.proc.stdout], [], [], 30)[0], expected
        line = self.proc.stdout.readline()
        assert line, (expected,self.proc.poll())
        label, value = line.decode().split()
        assert label == expected, (expected,line)
        return int(value)

    def command(self, op, expected, *, serial=None):
        self.channel.sendall(struct.pack("<cQ",op.encode(),self.serial if serial is None else serial))
        return self.receive(expected)

    def stage(self):
        pid = self.command("S","stage")
        self.serial += 1
        assert pid > 0
        return pid

    def ready(self, pid):
        assert self.command("R","ready") == pid

    def activate(self, pid):
        assert self.command("A","active") == pid

    def joined(self, pid):
        assert self.command("J","joined") == pid
        assert set(usage(self.proc.pid)) == {pid}

    def start(self):
        pid = self.stage()
        self.ready(pid)
        self.activate(pid)
        return pid


@contextmanager
def server(elf, root, *, drain=1200, probe=False, log=None):
    cmd = [elf, "--allow-files", ".", "--", str(drain), "20000", *(["probe"] if probe else [])]
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with parent, child, ev.adopt_orphans(), subprocess.Popen(
            cmd, cwd=root, stdin=child, stdout=subprocess.PIPE, stderr=log,
            start_new_session=True, env={}) as proc:
        child.close()
        try:
            host = Server(proc, parent, root)
            yield host
            assert host.command("Q","stopped") == 0
            assert proc.wait(timeout=5) == 0
        finally:
            abandoned = ev.drain_group(proc)
        assert abandoned == 0, ("orphaned generation workers",abandoned)


def source(version):
    return """export default {async fetch(req) {
      if (req.url.endsWith("/ok")) { return new Response("VERSION"); }
      const enc = new TextEncoder();
      const spin = req.url.endsWith("/spin");
      const hold = req.url.endsWith("/hold");
      const slow = req.url.endsWith("/slow");
      return new Response(new ReadableStream({
        start(c) {
          c.enqueue(enc.encode("VERSION-first"));
          setTimeout(() => {
            if (spin) { console.log("spin"); while (true) {} }
            c.enqueue(enc.encode("VERSION-last"));
            c.close();
          }, slow ? 30000 : hold ? 300 : 25);
        }
      }), {headers: {"Content-Type":"text/plain"}});
    }}""".replace("VERSION",version)


def deploy(post, version):
    return post("/v1/deploy", dict(name="fixture", source=source(version), assets=[], server_modules=[],
                                   config=dict(runtime="scriptw",public=True,bindings=[]),
                                   temporary=False))["deployment_id"]


def rollback(post, key):
    assert post("/v1/admin/rollback",dict(worker="fixture",deployment_id=key))["deployment_id"] == key


def sample(host, pid, workers):
    # Check the supervisor and entire active tree while it still serves.
    generation = usage(host.proc.pid)
    children = usage(pid)
    assert set(generation) == {pid} and len(children) == workers, (generation,children)
    root = Path(f"/proc/{host.proc.pid}")
    def sockets(proc):
        return {name for fd in (proc/"fd").iterdir() if fd.name not in ("0","1","2")
                and (name := str(fd.readlink())).startswith("socket:")}

    parent = sockets(root)
    current = sockets(Path(f"/proc/{pid}"))
    assert len(parent) == len(current) == 2 and len(parent & current) == 1, (parent,current)
    for child in children:
        assert not sockets(Path(f"/proc/{child}"))
    maps = (root/"maps").read_text().splitlines()
    return (len(list((root/"fd").iterdir())),len(maps), *generation[pid][:3],
            *(sum(row[i] for row in children.values()) for i in range(3)))


def interrupted(host, active, version):
    # Truncated input, failed validation, explicit discard, stale activation
    # and loss after successful preparation must leave the old loop serving.
    original = host.path.read_bytes()
    for image in (original[:80], original):
        host.path.write_bytes(image)
        if image == original:
            with closing(sqlite3.connect(host.path)) as db:
                db.execute("UPDATE deployments SET source = 'export default {'")
                db.commit()
        host.stage()
        assert host.command("R","failed") == active
        assert ev.read(host.port,"ok") == version
    host.path.write_bytes(original)
    for kill in (False,True):
        staged = host.stage()
        host.ready(staged)
        assert host.command("A","invalid",serial=host.serial-1) == active
        if kill:
            assert staged in usage(host.proc.pid)
            os.kill(staged,signal.SIGKILL)
            assert host.command("A","failed") == active
        else:
            assert host.command("X","aborted") == active
        host.joined(active)
        assert ev.read(host.port,"ok") == version


def exchange(host, old, new, pending):
    with ev.request(host.port,"hold") as s, ev.response(s) as r:
        assert r.read(len(old)+6) == old+b"-first"
        host.activate(pending)
        assert ev.read(host.port,"ok") == new
        assert r.read() == old+b"-last"


def exercise(elf, oracle, *, transition=exchange, workers=2, rounds=6):
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as ref, \
         stock(oracle, Path(ref), public_ready=True) as (port, db, post), \
         server(elf,Path(tmp)) as host:
        original = deploy(post,"one")
        backup(db,host.path)
        active = host.start()
        old = b"one"
        assert ev.read(host.port,"ok") == old
        samples = []
        for i in range(rounds):
            if i%2 == 0:
                deploy(post,"two")
                new = b"two"
            else:
                rollback(post,original)
                new = b"one"
            assert ev.read(port,"ok") == new
            backup(db,host.path)
            before = host.path.read_bytes()
            if i == 0:
                interrupted(host,active,old)
            else:
                aborted = host.stage()
                host.ready(aborted)
                assert host.command("X","aborted") == active
            pending = host.stage()
            assert ev.read(host.port,"ok") == old
            host.ready(pending)
            assert ev.read(host.port,"ok") == old
            retired = {active,*usage(active)}
            transition(host,old,new,pending)
            host.joined(pending)
            assert all(not Path(f"/proc/{pid}").exists() for pid in retired)
            assert host.path.read_bytes() == before and list(Path(tmp).iterdir()) == [host.path]
            old, active = new, pending
            samples.append(sample(host,active,workers))
            print("published",old,active,"resource counts",samples[-1],flush=True)
        for column in zip(*samples):
            assert max(column)-min(column) <= 1, samples
        print("repeated activation, rollback, abort and clean retirement passed",flush=True)


def wait_for(log, marker):
    deadline = time.monotonic()+5
    while time.monotonic() < deadline:
        lines = os.pread(log.fileno(), 1 << 20, 0).splitlines()
        if marker in lines:
            return
        time.sleep(.005)
    raise AssertionError((marker,lines[-12:]))


def cancel(elf, oracle, *, mode="identity", first=None, marker=b"event 1"):
    # Start a genuine infinite loop only after staging the replacement.
    # A 600 ms drain must interrupt the old loop before its 20 s deadline.
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as ref, \
         stock(oracle, Path(ref), public_ready=True) as (_, db, post), \
         tempfile.TemporaryFile() as log, server(elf,Path(tmp),drain=600,probe=True,log=log) as host:
        deploy(post,"old")
        backup(db,host.path)
        old = host.start()
        deploy(post,"new")
        backup(db,host.path)
        new = host.stage()
        host.ready(new)
        retired = {old,*usage(old)}
        with ev.request(host.port,"spin",mode) as s, ev.response(s) as r:
            assert r.chunked
            if first is None:
                assert r.fp.readline(64) == b"9\r\n"
                assert r.fp.read(11) == b"old-first\r\n"
            else:
                first(r,mode,b"old-first")
            wait_for(log,marker)
            start = time.monotonic()
            host.activate(new)
            assert ev.read(host.port,"ok") == b"new"
            host.joined(new)
            elapsed = time.monotonic()-start
            assert .55 <= elapsed < 4, elapsed
            assert not r.fp.read(1), "expired response was completed"
        assert all(not Path(f"/proc/{pid}").exists() for pid in retired)
        assert ev.read(host.port,"ok") == b"new"
        lines = os.pread(log.fileno(), 1 << 20, 0).splitlines()
        assert lines.count(b"epoch") == lines.count(b"interrupt") == 1, lines
        assert b"socket-reset" not in lines
        print("drain cancelled native guest",mode,round(elapsed*1000,2),"ms",flush=True)


def stream(port, mode):
    start = time.perf_counter_ns()
    with ev.request(port,"stream",mode) as client, ev.response(client) as response:
        assert response.chunked and response.read(9) == b"one-first"
        first = time.perf_counter_ns()
        assert response.read() == b"one-last"
    return (first-start)/1e6


def compare(elf, oracle, *, measure=stream, modes=("identity",)):
    # Always measure through the public listener. The stock private ready
    # endpoint and the candidate's listen/activation ACKs are not readiness.
    from statistics import median
    samples = {"native":[],"stock":[]}
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        with stock(oracle,base,public_ready=True) as (_, db, post):
            deploy(post,"one")
            backup(db,base/"backup.db")
        image = (base/"backup.db").read_bytes()
        for trial in range(3):
            for side in (("native","stock") if trial%2 else ("stock","native")):
                with tempfile.TemporaryDirectory() as fresh:
                    root = Path(fresh)
                    if side == "stock":
                        (root/"data").mkdir()
                        (root/"data/control.db").write_bytes(image)
                        run = stock(oracle,root,public_ready=True)
                    else:
                        (root/"control.db").write_bytes(image)
                        run = server(elf,root)
                    start = time.perf_counter_ns()
                    with run as handle:
                        if side == "stock":
                            port = handle[0]
                        else:
                            handle.start()
                            port = handle.port
                            assert ev.read(port,"healthz") == b'{"ok":true}'
                        ready = (time.perf_counter_ns()-start)/1e6
                        first = measure(port,"identity")
                        times = [ready,first,ready+first,*[measure(port,m) for m in modes]]
                        samples[side].append(times)
                        print("trial",trial,side,*[round(v,2) for v in times],flush=True)
    print("median ms public health, first decoded, launch through first, warm",*modes)
    for name,rows in samples.items():
        print(name,*[round(median(col),2) for col in zip(*rows,strict=True)],flush=True)
