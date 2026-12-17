"""L31. The DD compiler, Scriptw process workers and original native driver."""
import hashlib
import math
import os
from pathlib import Path
import socket
import statistics
import struct
import tempfile
import time
import uuid

import test_event as ev
from worker_usage import usage
from native_audit import compile_and_audit

ROUNDS = 20


def javascript(work):
    return ev.javascript(work).replace(b'    if (req.url.endsWith("/bulk"))', b'''
    if (req.url.endsWith("/uuid")) {
      console.log("worker");
      return new Response(crypto.randomUUID());
    }
    if (req.url.endsWith("/spin")) { console.log("spin"); while (true) {} }
    if (req.url.endsWith("/bulk"))''')


def probe(elf, source):
    with tempfile.TemporaryFile() as log:
        with ev.server(elf, source, 6, deadline=2500, stderr=log, extra=("probe",)) as (port, stats):
            assert ev.read(port, "ok") == b"fallback"
            first = uuid.UUID(ev.read(port, "uuid").decode())
            assert first.version == 4
            assert ev.read(port, "spin", 504) == b"Scriptw deadline exceeded"
            assert ev.read(port, "stream") == ev.FIRST+ev.TAIL
            second = uuid.UUID(ev.read(port, "uuid").decode())
            assert second.version == 4 and second != first
            assert ev.read(port, "ok") == b"fallback"
        log.seek(0)
        lines = log.read().splitlines()
        for token in (b"opened", b"closed", b"interrupt", b"epoch", b"isolated-tail"):
            assert lines.count(token) == 1, lines
        assert lines.index(b"epoch") < lines.index(b"closed")
        for token in (b"event 1", b"event 2", b"event 3", b"event 4"):
            assert token in lines, lines
        # One duplicate and one wrong token for every suspended reply,
        # one stale result before every valid worker message.
        suspended = stats[0].timers + stats[0].started + stats[0].emitted
        assert suspended == 5, stats
        assert lines.count(b"stale-resume") == lines.count(b"duplicate") == suspended, lines
        assert lines.count(b"stale-result") == 2*(6+suspended), lines
        print("epoch trap, stale messages, console, clock, UUID and clean reuse", flush=True)


def disconnect(elf, source, *, workers=2):
    # The guest logs from inside /spin. Wait for that import to execute
    # before resetting the connection, with ample time before the deadline.
    def wait_for(token, count):
        limit = time.monotonic()+5
        while time.monotonic() < limit:
            marks = os.pread(log.fileno(), 1 << 20, 0).splitlines()
            if marks.count(token) >= count:
                return
            time.sleep(.005)
        raise AssertionError((token, count, marks[-20:]))

    with tempfile.TemporaryFile() as log:
        leaders, samples = [], []
        with ev.server(elf, source, ROUNDS*3+2+1280, deadline=20000, stderr=log,
                       extra=("probe",), leaders=leaders) as (port, stats):
            assert ev.read(port, "ok") == b"fallback"
            for turn in range(1, ROUNDS+1):
                with ev.request(port, "spin") as spin:
                    wait_for(b"event 1", turn)
                    assert ev.read(port, "healthz") == b'{"ok":true}'
                    spin.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                wait_for(b"epoch", turn)
                wait_for(b"reset-reaped", turn)
                with ev.request(port, "ok") as client:
                    client.shutdown(socket.SHUT_WR)
                    with ev.response(client) as r:
                        assert r.read() == b"fallback"
                if turn in (5,10,20):
                    samples.append(usage(leaders[0]))
            for i in range(1280):
                assert ev.read(port,"ok") == b"fallback"
                if i in (255, 767, 1279):
                    samples.append(usage(leaders[0]))
            assert ev.read(port,"healthz") == b'{"ok":true}'
            print("PID: (fds, mappings, executable, RSS KiB)", samples, flush=True)
        log.seek(0)
        lines = log.read().splitlines()
        assert stats[0].cancelled == ROUNDS
        assert len(samples[0]) == workers and all(s.keys() == samples[0].keys() for s in samples)
        for pid in samples[0]:
            fds, maps, rx, rss = zip(*(sample[pid] for sample in samples))
            assert len(set(fds)) == len(set(rx)) == 1 and max(maps)-min(maps) <= 2
            assert max(rss)-min(rss) <= 8192, rss
        assert lines.count(b"epoch") == lines.count(b"socket-reset") == ROUNDS
        assert b"interrupt" not in lines
        assert lines.count(b"opened") == lines.count(b"closed") == 1
        print(ROUNDS, "CPU resets, half-close replies and lane reuse", flush=True)


def summary(side, case, values):
    values = sorted(v * 1000 for v in values)
    print(side, case, "n", len(values), "p50/p95/max ms",
          *(round(v, 2) for v in (statistics.median(values), values[math.ceil(.95*len(values))-1], values[-1])),
          flush=True)


def mixed(elf, source, side):
    # Same input, one executor permit, two workers, one constrained receive
    # window. Never read ahead to make room for the fast request.
    held, reset, large = [], [], []
    with tempfile.TemporaryFile() as log:
        with ev.server(elf, source, 4*(ROUNDS+1)+2, stderr=log) as (port, stats):
            assert uuid.UUID(ev.read(port, "uuid").decode()).version == 4
            assert ev.read(port, "stream") == ev.FIRST+ev.TAIL
            for turn in range(ROUNDS+1):
                body = bytes([turn])+ev.BLOCK[1:]
                start = time.perf_counter()
                with ev.request(port, "bulk", body=body, slow=True) as s, ev.response(s) as r:
                    assert r.read(1) == body[:1]
                    ready = time.perf_counter()
                    assert ev.read(port, "ok") == b"fallback"
                    done = time.perf_counter()
                    assert r.read() == (body*8)[1:]
                end = time.perf_counter()
                with ev.request(port, "bulk", body=body, slow=True) as s, ev.response(s) as r:
                    assert r.read(1) == body[:1]
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                then = time.perf_counter()
                assert ev.read(port, "ok") == b"fallback"
                if turn:
                    reset.append(time.perf_counter()-then)
                    held.append(done-ready)
                    large.append(end-start)
        result, = stats
        assert result.parallel >= ROUNDS+1 and result.cancelled >= ROUNDS+1 and result.waits
        assert result.peak <= 65536
        log.seek(0)
        lines = log.read().splitlines()
        if side == "native":
            assert sorted(lines) == [b"closed"]*2+[b"opened"]*2, lines
        else:
            assert not lines, lines
    for case, values in (("held", held), ("after_reset", reset), ("bulk", large)):
        summary(side, case, values)



def isolated(elf, source, side):
    # The state object is reachable from the module's global environment.
    # Reuse the same lane and dirty both it and a fresh large allocation.
    marker = b"export default {async fetch(req) {"
    assert source.count(marker) == 1
    js = source.replace(marker, b"""const state = {value: 0};
    export default {async fetch(req) {
      if (req.url.endsWith("/dirty") || req.url.endsWith("/clean")) {
        const data = new Uint8Array(2097152);
        if (data[2097151] !== 0 || state.value !== 0) return new Response("leaked");
        if (req.url.endsWith("/dirty")) {
          state.value = 42;
          data[2097151] = 91;
          if (data[2097151] === 91 && state.value === 42) return new Response("written");
        }
        return new Response("clean");
      }""")
    with tempfile.TemporaryFile() as log:
        extra = ("probe",) if side == "native" else ()
        with ev.server(elf, js, 16, stderr=log, extra=extra) as (port, stats):
            for _ in range(8):
                assert ev.read(port, "dirty") == b"written"
                assert ev.read(port, "clean") == b"clean"
        assert not stats[0].cancelled
        if side == "native":
            log.seek(0)
            lines = log.read().splitlines()
            assert lines.count(b"opened") == lines.count(b"closed") == 1, lines[-20:]
            replies = lines[lines.index(b"opened")+1:lines.index(b"closed")]
            assert replies.count(b"restored") == 16, replies
    print(side, "isolated 16 requests with dirty module state and 2 MiB arrays", flush=True)


def main():
    if not __debug__:
        raise SystemExit("Python assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        native = compile_and_audit(work, event=True)
        source = javascript(work)
        print("JS SHA256", hashlib.sha256(source).hexdigest(), "CPUs", sorted(os.sched_getaffinity(0)))
        isolated(native, source, "native")
        probe(native, source)
        disconnect(native, source)
        ev.verify(native, source)
        mixed(native, source, "native")
        src = work / "fixture/server"
        entry = ev.event_loop.stage(src, ev.LOADER, uuid=True)
        def interpreted(elf):
            isolated(elf, source, "interpreted")
            mixed(elf, source, "interpreted")
        ev.audit(entry, interpreted, large_host=True)


if __name__ == "__main__":
    main()
