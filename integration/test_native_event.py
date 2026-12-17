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
from test_native_dd import compile_and_audit

ROUNDS = 20


def javascript(work):
    return ev.javascript(work).replace(b'    if (req.url.endsWith("/bulk"))', b'''
    if (req.url.endsWith("/uuid")) {
      console.log("worker");
      return new Response(crypto.randomUUID());
    }
    if (req.url.endsWith("/spin")) { while (true) {} }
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
        for token in (b"opened", b"closed", b"interrupt", b"epoch"):
            assert lines.count(token) == 1, lines
        assert lines.index(b"epoch") < lines.index(b"closed")
        for token in (b"event 1", b"event 2", b"event 3", b"event 4"):
            assert token in lines, lines
        # One duplicate and one wrong token for every suspended reply,
        # one stale result before every valid worker message.
        suspended = stats[0].timers + stats[0].started + stats[0].emitted
        assert suspended == 5, stats
        assert lines.count(b"stale-resume") == lines.count(b"duplicate") == suspended, lines
        assert lines.count(b"stale-result") == 6+suspended, lines
        print("epoch trap, stale messages, console, clock, UUID and clean reuse", flush=True)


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


def main():
    if not __debug__:
        raise SystemExit("Python assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        native = compile_and_audit(work, event=True)
        source = javascript(work)
        print("JS SHA256", hashlib.sha256(source).hexdigest(), "CPUs", sorted(os.sched_getaffinity(0)))
        probe(native, source)
        ev.verify(native, source)
        mixed(native, source, "native")
        src = work / "fixture/server"
        entry = ev.event_loop.stage(src, ev.LOADER, uuid=True)
        ev.audit(entry, lambda elf: mixed(elf, source, "interpreted"), large_host=True)


if __name__ == "__main__":
    main()
