"""Require private snapshot reuse across growth and fresh pages on regrowth."""
from pathlib import Path
import random
import tempfile

from event_loop import replace, stage
from test_event import LOADER, audit, dd, full_dd, javascript, read, server


def observe(entry):
    s = entry.read_text()
    s = replace(s, '        let init = script_call(eng,s,io,"dd_init",empty);',
                '        write_stderr("init\\n");\n        let init = script_call(eng,s,io,"dd_init",empty);')
    # Directly exercise the same wtime allocator after a real guest has
    # grown. Leave nonzero words in the discarded pages, then demand zeros.
    s = replace(s, '    s.fast_mem0.clear();', '''    let grew = image.len < s.fast_mem0.len;
    if grew {
        for i in image.len..s.fast_mem0.len { s.fast_mem0[i] = 0x12345678; }
    }
    s.fast_mem0.clear();''')
    s = replace(s, "    s.total_mem_bytes = bytes;", """    s.total_mem_bytes = bytes;
    if grew {
        let old, ok = wrt::mem_grow(s,0,mem.cur_pages-(bytes>>16));
        assert(ok && old == bytes>>16 && s.total_mem_bytes == mem.byte_len);
        for i in image.len..s.fast_mem0.len { assert(s.fast_mem0[i] == 0); }
        s.fast_mem0.resize(image.len,0);
        s.mems[0].cur_pages = old;
        s.mems[0].byte_len = bytes;
        s.total_mem_bytes = bytes;
        write_stderr("grew\\n");
    }""")
    entry.write_text(s)


def verify(elf, source):
    # A fresh JS heap is observable even if the same process and engine
    # serve several calls. No previous request bytes may survive.
    source = source.replace(b"export default", b"let turns = 0; export default")
    source = source.replace(b"async fetch(req) {", b'async fetch(req) { if (++turns !== 1) throw new Error("stale state");')
    with tempfile.TemporaryFile() as log:
        with server(elf, source, 5, stderr=log) as (port, result):
            for i in range(4):
                data = random.Random(i).randbytes(32768)
                assert read(port, "bulk", body=data) == data*8
            assert read(port, "ok") == b"fallback"
        log.seek(0)
        events = log.read().splitlines()
        assert events == [b"init"] + [b"grew"]*4, events[:20]
    print("one initialization, four private resets with verified zero-fill")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Python assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        src = full_dd.sources(work)
        dd.install_tcp(src)
        entry = stage(src, LOADER)
        observe(entry)
        audit(entry, lambda elf: verify(elf, javascript(work)), large_host=True)
