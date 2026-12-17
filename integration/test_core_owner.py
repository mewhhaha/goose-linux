"""Two Scriptw lanes on one DD core with executor-local acquisition."""
from pathlib import Path
import tempfile

import core_owner
import test_native_event as native
from native_audit import compile_and_audit


def select(ev, src):
    loader = ev.event_loop.replace(ev.LOADER, '    return register("fixture",data,true);',
                r'''    if !register("fixture",data,true) { return false; }
    return register("other","export default {fetch(req) { return new Response(\"alternate\"); }}",true);''')
    return core_owner.install(src, ev.event_loop.stage(src, loader, native=True, uuid=True))


def eviction(elf, source):
    # Keep the first lane parked at a real HTTP write boundary. Repeatedly
    # evict and open both module keys on the second lane, then let the
    # original continuation finish on the same core.
    from worker_usage import usage
    ev = native.ev
    leaders = []
    samples = []
    with tempfile.TemporaryFile() as log:
        with ev.server(elf, source, 41, deadline=20000, stderr=log, leaders=leaders, extra=("probe",)) as (port, stats):
            with ev.request(port, "bulk", body=ev.BLOCK, slow=True) as sock, ev.response(sock) as response:
                assert response.read(1) == ev.BLOCK[:1]
                for i in range(20):
                    assert ev.read(port, "ok", host="other.example.com") == b"alternate"
                    assert ev.read(port, "ok") == b"fallback"
                    if i in (2, 9, 19):
                        samples.append(usage(leaders[0]))
                assert response.read() == (ev.BLOCK*8)[1:]
        assert stats[0].waits > 0 and stats[0].parallel >= 2 and stats[0].cancelled == 0
        log.seek(0)
        lines = log.read().splitlines()
        assert lines.count(b"stale-eviction") == 39, lines[-30:]
        assert lines.count(b"opened") == lines.count(b"closed") == 41, lines
    pid, = samples[0]
    assert all(list(sample) == [pid] for sample in samples)
    fds, maps, rx, rss = zip(*(sample[pid] for sample in samples))
    assert len(set(fds)) == len(set(rx)) == 1 and max(maps)-min(maps) <= 2
    assert max(rss)-min(rss) <= 8192, rss
    print("one executor, two lanes, 41 balanced opens and closes", samples, flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        elf = compile_and_audit(work, event=True, event_stage=select)
        source = native.javascript(work)
        eviction(elf, source)
        native.isolated(elf, source, "native")
        native.probe(elf, source)
        native.disconnect(elf, source, workers=1)
        native.mixed(elf, source, "native")
