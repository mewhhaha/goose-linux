"""Select DD's Scriptw worker path in a disposable pinned source tree."""
import runpy
from pathlib import Path


def interpreted(src, *, streams=False):
    return worker(src, streams=streams)


def worker(src, *, streams, native=False, uuid=False):
    if native and not streams:
        raise ValueError("native driver requires the streaming protocol")
    host = (src / "scriptw/host.goose").read_text()
    storage = (src / "scriptw/storage.goose").read_text()

    def cut(start, end, replacement=""):
        nonlocal host
        a = host.index(start)
        b = host.index(end, a)
        host = host[:a] + replacement + host[b:]

    def change(old, new):
        nonlocal host
        if host.count(old) != 1:
            raise ValueError(old)
        host = host.replace(old, new)

    # Keep the exact records, interpreter calls, worker, module cache and
    # submit/shutdown path. The streaming build also retains timer and stream suspension.
    cut("// Native lanes", "import std;")
    cut("import scriptw.storage;", "import binary;")
    cut("import dd_crypto;", "import os;", "import dd_crypto;\n" if uuid else "")
    cut("import runtime.notify;", "import runtime.executor;")
    cut("extern fn dd_guest_interrupt", "root struct ScriptIO",
        storage[storage.index("struct StorageToken"):storage.index("fn remember_row")] +
        storage[storage.index("struct KvEntry"):storage.index("fn remember_kv")])
    if not native:
        cut("    if io.native == 0 { return wrt::mem_read_slice", "fn script_write",
            "    return wrt::mem_read_slice(s,0,pos,len,dst);\n}\n\n")
        cut("    if io.native == 0 { return wrt::mem_write_slice", "fn script_host",
            "    return wrt::mem_write_slice(s,0,pos,src);\n}\n\n")
        cut("// A native yield", "fn script_call")
        cut("    if io.native != 0 {\n        let op", "    let ex, found")
    if streams:
        if uuid:
            change("    if op == 5 {", """    if op != 0 && op != 5 && op != SCRIPTW_STREAM_START && op != SCRIPTW_STREAM_CHUNK {
        return wrt::host_error("unsupported operation");
    }
    if op == 5 {""")
        else:
            cut("    if op == 5 {", "        var buf: u8[>..] = [];", """
    if op != 0 && op != SCRIPTW_STREAM_START && op != SCRIPTW_STREAM_CHUNK {
        return wrt::host_error("unsupported operation");
    }
    {
""")
        cut("        let memory = op == 4", "            if lane != SYNC_LANE { executor::release(); }",
            '        if buf.len > 49152 { return wrt::host_error("stream packet too large"); }\n        {\n')
        change("script_publish(lane,op,0,0,transfer,buf", "script_publish(lane,op,0,0,StorageToken {},buf")
        cut("            io.scheduled_read = lane !=", "            io.reply.append(reply.data);")
        if not native:
            cut("    if io.native != 0 { return script_native_call", "    s.stack.push(wtype::val_i32(status")
        change("    script_publish(lane,op,io.local_reads", """    if out.len+io.logs.len+io.errors.len > MODULE_PART {
        script_publish(lane,-1,0,0,StorageToken {},"result packet too large","","");
        return;
    }
    script_publish(lane,op,io.local_reads""")
        host += (Path(__file__).parent / "module_limits.goose").read_text()
        if not native:
            change("fn script_send(", "fn send_packet(")
            change("fn script_receive(", "fn receive_packet(")
            host += (Path(__file__).parent / "module_packets.goose").read_text()
    else:
        cut("fn script_resume", "// Modes 0/1")
    if not native:
        cut("        if io.native != 0 {\n            s.fuel_remaining", "            wrt::store_init", "        {\n")
        cut("            if io.native != 0 {\n                if dd_guest_step", "if s.mems[0].is_flat0", "            ")
    else:
        cut("            wrt::store_init(s,eng);", "        let empty: wtype::Value", "            assert(false);\n        }\n")
    cut("        if resume {", "            let size: wtype", "        assert(!resume);\n        {\n")
    if not streams:
        cut("        while r.kind == wrt::OutcomeKind.Suspended", "        if r.kind != wrt::OutcomeKind.Returned")
    if not native:
        cut("if script_state(eng,s,io,2)", "budget = eng.config.limits.fuel", "if script_state(eng,s,io,2) {\n                    ")
        cut("            } else if io.native != 0", "            } else if s.mems")
        if streams:
            cut("            } else if s.mems[0].is_flat0 && image.len", "            return wtype::err_ok();",
                "            } else if !restore_private_image(s,image[..]) { budget = 0; }\n")
            host += (Path(__file__).parent / "restore_dense.goose").read_text()
    change("if entry.native != 0 { dd_guest_close(entry.native); }", "assert(entry.native == 0);")
    cut("    var mode: u8[>..] = [];", "    script_cache.tick += 1;",
        "    let native: i64 = 0;\n    let tag: u64 = 0;\n")
    cut("        if entry.native != 0 {", "        if msg.native == 0")
    cut("    if io.pinned {", "    var op: i64 = -2;", "    assert(!io.pinned);\n")
    cut("fn retire_native", "thread_fn script_thread")
    cut('    var mode: u8[>..] = [];', "    var task = script_receive", '    let mode = "0";\n')
    change("if native != 0 { dd_guest_close(native); }", "assert(native == 0);")
    cut("    if core >= 0 {", "        if script_threads[lane] < 0",
        "    assert(core < 0);\n    {\n")
    if not native and "dd_guest_" in host:
        raise ValueError("unexpected native bridge")
    return host


def guest(src, operation):
    """Use DD's e2e sum function unchanged, with Scriptw lifecycle exports."""
    dd = runpy.run_path(src.parent / "tests/e2e.py")
    section, vec, name, length = (dd[k] for k in ("wasm_section", "wasm_vec", "wasm_str", "leb_u32"))
    worker = dd["build_wasm_sum_worker"]()
    # Pinned small module with a single, short function body.
    code = worker.index(b"\x0a", worker.index(b"dd_handle")+len("dd_handle"))
    if worker[code+2] != 1 or worker[code+3] != len(worker)-code-4:
        raise ValueError("unexpected sum fixture")
    fetch = {"sum": worker[code+4:], "loop": bytes.fromhex("00 03 40 0c 00 0b 00 0b"),
             "trap": bytes.fromhex("00 00 0b")}[operation]
    funcs = [bytes.fromhex("00 41 00 0b"), bytes.fromhex("00 41 20 0b"),
             bytes.fromhex("00 41 01 0b"), fetch]
    exports = [name("memory")+b"\x02\0"]
    exports += [name(k)+bytes([0, i]) for i, k in enumerate(("dd_init", "dd_alloc", "dd_state", "dd_fetch"))]
    return (worker[:8] + section(1, vec([bytes.fromhex(t) for t in
            ["60 00 01 7f", "60 01 7f 01 7f", "60 02 7f 7f 01 7e"]])) +
            section(3, vec([bytes([i]) for i in [0, 1, 1, 2]])) + section(5, b"\1\0\1") +
            section(7, vec(exports)) + section(10, vec([length(len(body))+body for body in funcs])))


def stage(src, entry):
    fixtures = ""
    for i, op in enumerate(("sum", "loop", "trap"), 1):
        wire = guest(src, op)
        fixtures += f"    let {op}_code: u8[{len(wire)}] = {list(wire)};\n"
        fixtures += f"    assert(script_prepare({i},{op}_code,err));\n"
    return entry.replace("// DD_SCRIPTW", interpreted(src)).replace("// DD_GUESTS", fixtures)
