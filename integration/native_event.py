"""Select the real DD native Scriptw driver for the L24 server."""
import shutil

from event_loop import block, replace, cut
from dd import ROOT


def prepare_driver(tree, src):
    # The native driver surfaces imports as numbered events. Reject any
    # attempt to use the ordinary callback path for these definitions.
    # Only the build-time decoder reads the large trusted host. No
    # guest engine or isolated worker gets a larger instruction limit.
    linker = tree / "src/c_api_link.goose"
    linker.write_text(replace(linker.read_text(), "let limits = wtype::limits_default();",
                              "var limits = wtype::limits_default(); limits.max_instructions = 16000000;"))
    # compile_x64_with_linker can emit a trap for an unrecognized
    # import. Reject those up front, including for the full DD selector.
    guard = (ROOT/"integration/import_guard.goose").read_text()
    linker.write_text("import aot.standalone_imports;\nimport aot.options;\nimport aot.x64_process;\n"+
                      replace(linker.read_text(), "    check(waot::compile_x64_with_linker(",
                              guard+"    check(waot::compile_x64_with_linker("))
    api = tree / "src/c_api/linker.goose"
    s = api.read_text()
    s = replace(s, "export fn wtime_linker_define_func(", "fn define_dd_event(")
    s = replace(s, 'if func == 0 { return error("null callback passed to wtime_linker_define_func"); }',
                'if func != 0 || finalizer != 0 || user < 1 || user > 4 { return error("invalid DD event"); }')
    s = replace(s, "    let def = load(bindings+8+8*id);",
                '    let def = load(bindings+8+8*id);\n    if load(def+HOST_CALL) == 0 { return error("DD event requires dd_dispatch"); }')
    api.write_text(s)
    dest = tree / "src/guest"
    shutil.copyfile(src / "runtime/notify.goose", dest / "notify.goose")
    driver = (src / "guest/driver.goose").read_text()
    driver = replace(driver, "    if status != 0 { return guest::TRAP; }",
                     '    if status == 0x7fff0002 { write_stderr("epoch\\n"); }\n    if status != 0 { return guest::TRAP; }')
    driver = driver.replace("import std;", "import std;\nimport os;")
    (dest / "driver.goose").write_text(replace(driver, "wtime_linker_define_func(", "define_dd_event("))
    aot = tree / "src/aot"
    proc = aot / "x64_process.goose"
    proc.write_text(replace(proc.read_text(), 'name == "gl_sndbuf" ||',
                            'name == "gl_interrupt" || name == "gl_sndbuf" ||'))
    with (aot / "support/runner.goose").open("a") as out:
        out.write("""
// The first 1024 bytes are worker slots. The queue staging starts at 4096.
export fn gl_interrupt(lane: i64) -> i64 {
    return gl_lane_word(lane);
}
""")


def install(tree, src):
    prepare_driver(tree, src)
    dest = tree / "src/guest"
    (tree / "src/scriptw").symlink_to(src / "scriptw")
    for path in src.glob("dd_*.js"):
        shutil.copyfile(path, dest / path.name)
    names = ["http_encoding", "dd_common", "dd_http", "dd_crypto"]
    if (src / "sqlite.goose").exists():
        (tree / "src/sqlite").symlink_to(src / "sqlite")
        names.append("sqlite")
    if (src / "codecs").is_dir():
        # The optional paired DD encoding selector owns these sources.
        # Keep the same trusted linker and trace on both host variants.
        (tree / "src/codecs").symlink_to(src / "codecs")
        names.append("dd_encoding")
    for name in names:
        text = (src / (name+".goose")).read_text()
        (dest / (name+".goose")).write_text(modules(text))
    host = modules((src / "event_server.goose").read_text())
    host = replace(host, '    let mode = "0";', '    let mode = "required";')
    # All routes are immutable for the lifetime of the listener. Compile
    # once before clone. Workers resolve a key in their own private copy.
    host = cut(host, "    while script_cache.modules.len >= SCRIPT_MODULES", "    let native: i64 = 0;", """
    if bytes.len > COLD_MAX || script_cache.modules.len >= SCRIPT_MODULES ||
       script_cache.bytes.len + bytes.len > SCRIPT_CODE_LIMIT {
        err.append("immutable route set too large");
        return false;
    }
""")
    host = replace(host, "    let native: i64 = 0;\n    let tag: u64 = 0;", """
    var native: i64 = 0;
    var tag: u64 = 0;
    if !eng.modules[0].has_start && eng.modules[0].memories_len == 1 &&
        eng.modules[0].imported_tags == 0 && eng.modules[0].imports_len == 4 {
        for ex in eng.pool.exports {
            if ex.kind == wtype::ExternalKind.Tag && wdec::mod_slice(eng.pool,ex.name) == "dd_bridge" {
                tag = ex.index;
                native = dd_guest_open(0,tag,bytes,0);
                break;
            }
        }
    }
    if native <= 0 { err.append("native template unavailable"); return false; }""")
    host = replace(host, "    script_cache.bytes.append(bytes);", """    script_cache.bytes.append(bytes);
    inherited = [Template {};8];
    for item,i in script_cache.modules { inherited[i] = Template { item.key,item.native,item.tag }; }""")
    host = replace(host, "    assert(entry.native == 0);",
                   "    dd_guest_close(entry.native);")
    host = cut(host, "        if msg.native == 0 {", "        return true;", """
        script_cache.native_loads += 1;
""")
    host = cut(host, '        let native = task.native;', '        while task.key == key {', """
        assert(task.native == 0 && task.code_len == 0);
        var module = wrt::ModuleHandle {};
        let err = wtype::err_ok();
        var native: i64 = 0;
        for entry in inherited {
            if entry.key != key { continue; }
            native = dd_guest_open(entry.native,entry.tag,"",0);
            break;
        }
        assert(native > 0);
        write_stderr("opened\\n");
""")
    # Validation precedes publication. A fresh process sees the newly
    # prepared generation, with no stale globals from earlier validations.
    host = replace(host, '    script_unpack(reply.message,a,b,c);', """
    let stop = ScriptTask { key: -1, .. };
    script_send(SYNC_LANE,stop);
    thread_wait(script_threads[SYNC_LANE]);
    script_threads[SYNC_LANE] = -1;
    script_keys[SYNC_LANE] = 0;
    script_unpack(reply.message,a,b,c);""")
    host = replace(host, "    var task = script_receive(lane);",
                   "    owned = received[lane];\n    var task = script_receive(lane);")
    host = replace(host, "        assert(native == 0);",
                   '        dd_guest_close(native);\n        write_stderr("closed\\n");')
    drop = "    while script_cache.modules.len > 0 { script_remove(script_cache.modules.len-1); }"
    host = replace(host, drop, "")
    host = replace(host, "        script_threads[lane] = -1;\n    }\n}",
                   "        script_threads[lane] = -1;\n    }\n"+drop+"\n}")
    host = sequences(host, src)
    host = disconnect(fault_probe(host))
    host += (ROOT / "integration/guest_owner.goose").read_text()
    host += (ROOT / "integration/native_event.goose").read_text()
    host = replace(host, "        return wcapi::dd_dispatch(guests[i].ptr,op,a,b,0,0);", """
        let rc = wcapi::dd_dispatch(guests[i].ptr,op,a,b,0,0);
        if probing && op == guest::RESTORE && rc == 0 { write_stderr("restored\\n"); }
        return rc;""")
    growth = growth_module()
    host = replace(host, "// GROW_MODULE", f"let module: u8[{len(growth)}] = {list(growth)};")
    wasm = exit_module()
    host = replace(host, "// EXIT_MODULE", f"let wasm: u8[{len(wasm)}] = {list(wasm)};")
    host = replace(host, "    init_fetches();", "    init_fetches();\n    if probing { check_exit(); }")
    host = replace(host, "                let e = script_read(s,io,ptr,len,buf);",
                   '                if len > MODULE_PART-buf.len { return wrt::host_error("stream packet too large"); }\n'
                   '                let e = script_read(s,io,ptr,len,buf);')
    (dest / "dd_host.goose").write_text(host)


def modules(text):
    for name in ("sqlite", "dd_common", "dd_http", "dd_crypto", "http_encoding", "dd_encoding"):
        text = text.replace(f"import {name};", f"import guest.{name};")
    return text.replace("import runtime.notify;", "import guest.notify;").replace("import wtime.", "import ").replace("import runtime.executor;", "import guest.executor;").replace('embed_file("dd_', 'embed_file("guest/dd_')


def sequences(host, src):
    # Each command consumes exactly one turn. The worker returns the same
    # stamp in its event. A resume must name the outstanding suspension.
    host = replace(host, 'struct ScriptTask {', '''struct ScriptTask {
    stamp: i64 = 0,
    resume_for: i64 = 0,''')
    host = replace(host, 'struct ScriptResult {', 'struct ScriptResult {\n    stamp: i64,')
    host = replace(host, 'ScriptResult { lane, op,', 'ScriptResult { owned, lane, op,')
    host = replace(host, "        script_send(lane,msg);", """        assert(sent[lane] == received[lane] && sent[lane] < 9223372036854775791);
        if key == 0 { msg.resume_for = received[lane]; }
        sent[lane] = if sent[lane] == 0 { 16+lane } else { sent[lane]+16 };
        msg.stamp = sent[lane];
        if lane != SYNC_LANE { dd_guest_interrupt(lane,0); }
        script_send(lane,msg);""")
    host = replace(host, '    let reply = qget<SyncResult>();', """    let reply = qget<SyncResult>();
    assert(reply.message.lane == SYNC_LANE && reply.message.stamp == sent[SYNC_LANE]);
    received[SYNC_LANE] = reply.message.stamp;""")
    host = replace(host, "fn script_send(lane: i64, msg: const ScriptTask&) {",
                   """fn script_send(lane: i64, msg: const ScriptTask&) {
    assert(msg.code_len == 0 && msg.native == 0 && msg.data.len <= MODULE_PART);""")
    host = replace(host, 'let reply = script_receive(lane);', 'let reply = next_command(lane,true);')
    assert host.count("task = script_receive(lane);") == 3
    host = host.replace("task = script_receive(lane);", "task = next_command(lane,false);")
    host = replace(host, '            g_fetch.local_reads += reply.local_reads;', '''            let lane = reply.lane;
            assert(lane >= 0 && lane < SCRIPTW_SLOTS);
            if reply.stamp != sent[lane] || reply.stamp <= received[lane] { write_stderr("stale-result\\n"); continue; }
            received[lane] = reply.stamp;
            g_fetch.local_reads += reply.local_reads;''')
    # Restore the native deadline branch of DD's scheduler. Only the
    # parent can set the interrupt. Each fresh submission clears it.
    dd = (src / "dd_scheduler.goose").read_text()
    interrupt = block(dd, '        if job.state == FETCH_JS && !job.interrupted', '        if job.state != FETCH_WAIT')
    interrupt = replace(interrupt, 'dd_guest_interrupt(slot,1);',
                        'assert(sent[slot] > received[slot]); dd_guest_interrupt(slot,1); write_stderr("interrupt\\n");')
    return replace(host, '    }\n}\nfn expire_idle_fetches()', interrupt+'    }\n}\nfn expire_idle_fetches()')


def fault_probe(s):
    # Only the explicit third test argument enables injected traffic. Keep
    # it out of the real workload. Raise fuel to separate epoch from fuel.
    s = replace(s, '        let key = task.key;', '        let key = task.key;\n        probing = fault_mode();')
    s = replace(s, '        cfg.features.stack_switching = true;',
                '''        cfg.features.stack_switching = true;
        if probing { cfg.limits.fuel = 100000000000; }''')
    s = replace(s, '    let expected = setting(1);', '''    let expected = setting(1);
    probing = fault_mode();''')
    s = replace(s, '        script_send(lane,msg);', '''        if probing && key == 0 {
            var stale = ScriptTask { stamp: msg.stamp, resume_for: msg.resume_for-1,
                                     lane: lane, key: 0, status: -3, .. };
            script_send(lane,stale);
            stale.stamp -= 16;
            script_send(lane,stale);
        }
        script_send(lane,msg);''')
    s = replace(s, '        assert(qput(msg));', '''        if probing {
            var stale = copy(msg);
            stale.stamp -= 16;
            stale.op = -1;
            assert(qput(stale));
            stale = copy(msg);
            stale.lane = 1-msg.lane;
            assert(qput(stale));
        }
        assert(qput(msg));''')
    s = replace(s, '        let n = if event == 1', '''        if probing {
            var tag: u8[>..] = [];
            format(tag,"event ",event,"\\n");
            write_stderr(tag);
        }
        let n = if event == 1''')
    return s


def exit_module():
    # Minimal negative control. The only path through dd_fetch calls
    # wasi_snapshot_preview1.proc_exit(13). No memory or store is shared.
    def vec(data):
        assert len(data) < 128
        return bytes([len(data)]) + data

    return (b"\0asm\1\0\0\0" +
            b"\1" + vec(bytes.fromhex("02 60 01 7f 00 60 02 7f 7f 01 7e")) +
            b"\2" + vec(b"\1" + vec(b"wasi_snapshot_preview1")+vec(b"proc_exit")+b"\0\0") +
            b"\3" + vec(b"\1\1") + b"\5" + vec(b"\1\0\1") +
            b"\7" + vec(b"\1" + vec(b"dd_fetch")+b"\0\1") +
            b"\x0a" + vec(b"\1" + vec(bytes.fromhex("00 41 0d 10 00 42 00 0b"))))


def disconnect(host):
    host = replace(host, "if status == -3 { cancelled", "if status == -3 && !g_fetch.jobs[slot].aborted { cancelled")
    host = replace(host, '    interrupted: bool = false,', '''    interrupted: bool = false,
    client: i64 = -1,
    aborted: bool = false,''')
    host = replace(host, "    g_fetch.active += 1;", "    g_fetch.jobs[slot].client = g_pool.conns[cidx].handle;\n    g_fetch.active += 1;")
    host = replace(host, '        watch_fetch_writes(poll);',
                   '        watch_fetch_writes(poll);\n        watch_running(poll);')
    host = replace(host, '        for i in poll.handles.len {',
                   '        check_running(poll);\n        for i in poll.handles.len {')
    # Keep the descriptor and lane reserved until the terminal reply. A
    # suspension racing the signal must still consume one cancellation.
    host = replace(host, '    if op < 0 || op == 5 { complete_fetch', '''    if g_fetch.jobs[slot].aborted && op >= 0 && op != 5 {
        submit_fetch(slot, 0, "", -3);
        return;
    }
    if op < 0 || op == 5 { complete_fetch''')
    host = replace(host, '    if job.stream_handle < 0 && executor::expired(job.deadline) {',
                   '''    if job.aborted {
        if job.stream_handle >= 0 { finish_fetch(slot,job,-1,"","",""); }
        else if g_pool.conns[job.conn].handle == job.client { pool_close_conn(g_pool,job.conn); }
    } else if job.stream_handle < 0 && executor::expired(job.deadline) {''')
    host = replace(host, '    if job.wake_id > 0 { return; }',
                   '    if job.aborted && probing { write_stderr("reset-reaped\\n"); }\n    if job.aborted || job.wake_id > 0 { return; }')
    return host


def growth_module():
    # One-page minimum. dd_fetch grows by the first argument and returns
    # the previous size as unsigned i64. No allocator or host imports.
    def vec(data):
        assert len(data) < 128
        return bytes([len(data)])+data

    body = bytes.fromhex("00 20 00 40 00 ad 0b")
    return (b"\0asm\1\0\0\0" +
            b"\1" + vec(bytes.fromhex("01 60 02 7f 7f 01 7e")) +
            b"\3" + vec(bytes.fromhex("01 00")) +
            b"\5" + vec(bytes.fromhex("01 01 01 04")) +
            b"\7" + vec(b"\x02\x08dd_fetch\0\0\x06memory\x02\0") +
            b"\x0a" + vec(b"\1" + vec(body)))
