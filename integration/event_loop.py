"""Select the HTTP + Scriptw streaming path in pinned DD. No separate event loop."""
import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parent


def module(name):
    spec = importlib.util.spec_from_file_location(name, HERE / (name+".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def block(s, begin, end):
    i = s.index(begin)
    return s[i:s.index(end, i+len(begin))]


def replace(s, marker, text):
    if s.count(marker) != 1:
        raise ValueError(marker)
    return s.replace(marker, text)


def cut(s, begin, end, text=""):
    return replace(s, block(s, begin, end), text)


def loop(src, *, shutdown=False):
    dd = (src / "dd_server.goose").read_text()
    # Start from DD's actual state, routing, parser, accept and poll path.
    server = block(dd, "const ROLE_PUBLIC:", "fn env_or") + block(dd, "fn send_json(", "fn server_ready(")
    dispatch = block(dd, "fn execute_worker_http(", "    // 1. Static assets")
    dispatch += block(dd, "    // Direct Scriptw responses", "    if !w.is_wasm")
    server += dispatch + '    send_error(cidx,ERR_BAD_REQUEST,"Scriptw HTTP only",false,false);\n}\n'
    server += block(dd, "fn extract_public_worker_from_host", "fn main()")
    server = cut(server, '    if (m == "GET" || is_head) && path == "/readyz"', '    if path == "/v1"')
    server = cut(server, "    if g_pool.conns[cidx].mode == CONN_WS", "    loop {")
    server = cut(server, "        if !g_srv.draining &&", "        let raw = pool_slot_slice")
    server = cut(server, "        if g_pool.conns[cidx].role == ROLE_PRIVATE", "            route_public", "        {\n")
    server = cut(server, "        if g_pool.conns[cidx].mode == CONN_WS", "    }\n    // A client")
    server = replace(server, "        let _idx = pool_add_conn", """        assert(linux::send_buffer(tcp::descriptor(ch),16384) == 0);
        let _idx = pool_add_conn""")
    body = block(dd, "    var poll = tcp::PollSet", "    // Graceful shutdown")
    # No private listener, temporary deployments or JS runtime.
    body = replace(body, "        tcp::watch(poll, g_srv.private_listener, false);\n", "")
    check = "        if process::interrupted() { break; }\n"
    if body.count(check) != 2:
        raise ValueError("DD interruption contract changed")
    if not shutdown:
        body = body.replace(check, "")
    body = cut(body, "        if g_srv.drain_conn", "        let n = tcp::wait")
    body = replace(body, "        rt_expire_temporary_workers();\n", "")
    body = cut(body, "            if h == g_srv.private_listener", "            let cidx")
    body = cut(body, "                if closed && g_pool.conns[cidx].active", "            }\n        }\n        pump_js_http")
    body = replace(body, "js_wait_ms()", "5000")
    body = replace(body, "        pump_js_http();\n", "")
    body = cut(body, "        pump_drain();", "    }\n\n", """        if served >= expected && g_fetch.active == 0 && pool_active_count(g_pool) == 0 { break; }
""")
    server = replace(server, "            route_public(cidx, req, repeated);", """            route_public(cidx, req, repeated);
            if !g_pool.conns[cidx].fetch_deferred { served += 1; }""")
    return server, body


def connection(src):
    dd = (src / "dd_conn.goose").read_text()
    conn = block(dd, "const CONN_HTTP", "fn pool_begin_upgrade")
    conn += block(dd, "fn pool_close_conn", "fn pool_finish_script_upgrade")
    conn = cut(conn, "    pool_discard_upgrade(p, idx);", "    tcp::close(h);")
    conn = cut(conn, "    if old_sid > 0", "fn pool_queue_write", "}\n\n")
    conn += dd[dd.index("fn pool_active_count"):]
    return conn


def scheduler(src, codecs):
    dd = (src / "dd_scheduler.goose").read_text()
    s = block(dd, "const SCRIPTW_SLOTS", "fn end_memory(")
    s = replace(s, "SCRIPTW_SLOTS: i64 = 8", "SCRIPTW_SLOTS: i64 = 2")
    s = replace(s, "    memo_init();\n", "")
    s = cut(s, "    if logs.len > 0", "    if job.refused > 0")
    s = cut(s, "    if prepare_buffered(", "    pool_send_response(g_pool, job.conn, response[..]);",
            '    http_write_response(status,"",headers[..],result[offset..],job.head,job.keep,response);\n')
    s = cut(s, "    if job.wake_id > 0 {", "executor::expired(job.deadline) {\n        var response",
            "    if job.stream_handle < 0 && ")
    s = cut(s, "    } else if job.replay_write", "        finish_fetch(slot", "    } else {\n")
    s = replace(s, "    end_memory(slot);\n", "")
    s += block(dd, "fn submit_fetch(", "// Wake frames")
    s = cut(s, "    // A queued write", "    var rc = dd_scriptw_submit", "    var token = StorageToken {};\n")
    s = cut(s, "    if rc == SCRIPTW_COLD {", "    if rc != 0 {")
    s = replace(s, "    if g_srv.script_timeout_ms > 0 { dd_guest_interrupt(slot,0); }\n", "")
    s += block(dd, "fn queue_fetch(", "    if g_fetch.jobs[slot].deliver_failure")
    s = cut(s, "    let can_memoize =", "    let slot = admit_fetch", """    if input.len > MODULE_PART {
        send_error(cidx,ERR_BAD_REQUEST,"request too large",false,false);
        return;
    }
""")
    s = cut(s, "    if can_memoize {", "    let w = g_rt.workers[worker];")
    s = cut(s, "    if op == SCRIPTW_RELEASE_READ", "    if op < 0")
    s += '    assert(false);\n}\n'
    s += block(dd, "fn fetch_wait_ms(", "        if job.state == FETCH_JS &&")
    s += "    }\n}\n" + block(dd, "fn expire_idle_fetches()", "fn poll_batch(")
    s += block(dd, "fn pump_fetches()", "fn drain_fetches()")
    s = cut(s, "        if poll_batch(", "        wake_fetches();")
    s = cut(s, "        var retry = false;", "fn watch_fetch_writes", "        break;\n    }\n}\n\n")
    s = replace(s, "            if reply.transfer.observer >= 0 { let _ = sql_memory_unpin(reply.transfer.observer); }\n", "")
    s = replace(s, "    pump_encodings();\n", "")
    s = replace(s, "        stream_write(slot, op, a);", """        if op == SCRIPTW_STREAM_START { started += 1; } else { emitted += 1; }
        stream_write(slot, op, a);""")
    s = replace(s, "        g_fetch.jobs[slot].state = FETCH_TIMER;", "        timers += 1;\n        g_fetch.jobs[slot].state = FETCH_TIMER;")
    s = replace(s, "        g_fetch.jobs[slot].state = FETCH_WRITE;", "        waiting += 1;\n        g_fetch.jobs[slot].state = FETCH_WRITE;")
    s = replace(s, "    g_fetch.jobs[slot].state = FETCH_JS;\n    let job", """    if status == -3 { cancelled += 1; }
    g_fetch.jobs[slot].state = FETCH_JS;
    let job""")
    s = replace(s, "        waiting += 1;", """        waiting += 1;
        peak = max(peak,g_pool.slots[conn.out_slot].len);
        assert(peak <= 65536);""")
    if not codecs:
        s = cut(s, "        if codec > 0 && reserve_encoding()", "            submit_fetch(slot, 0, \"\", -3);",
                "        if codec < 0 || (codec > 0 && job.encoding.required) {\n            g_fetch.jobs[slot].refused = 406;\n")
        s = cut(s, "        if job.codec > 0 {\n            g_fetch.jobs", "        http_write_chunk(data, wire);")
        s = cut(s, "            if job.codec > 0 {", "            if live")
        s = cut(s, "        if job.codec > 0 {", "        var end:")
    else:
        s = codecs(s)
    return s


def stage(src, loader, codecs=None, *, native=False, uuid=False, shutdown=False):
    worker = (src / "dd_worker.goose").read_text()
    wasm = (src / "dd_wasm.goose").read_text()
    compiler = block(wasm, "const READABLE_JS:", "var g_pool_wasm") + block(wasm, "fn scriptw_compile(", "const DD_LOG")
    runtime = block(worker, "struct WorkerEntry", "struct StreamOutAction")
    runtime += block(worker, "fn rt_push_str(", "fn rt_record_console(")
    runtime += block(worker, "fn rt_worker_active", "// --- Static asset lookup")
    runtime += block(worker, "fn scriptw_request(", "// --- Invoke a worker's fetch")
    host = module("scriptw").worker(src, streams=True, native=native, uuid=uuid)
    server, body = loop(src, shutdown=shutdown)
    driver = (HERE / "event_driver.goose").read_text().replace("// DD_POLL", body)
    if shutdown:
        driver = "import platform.process;\n" + replace(driver, "fn main() {",
                       "fn main() {\n    process::install_signals();")
        driver = replace(driver, "if served >= expected && g_fetch.active == 0 && pool_active_count(g_pool) == 0 { break; }",
                         'if served == expected && g_fetch.active == 0 && pool_active_count(g_pool) == 0 { write_stderr("quiescent\\n"); }')
        driver = replace(driver, "    tcp::close(g_srv.public_listener);",
                         "    assert(process::interrupted());\n    tcp::close(g_srv.public_listener);")
    entry = src / "event_server.goose"
    entry.write_text("\n".join([host, compiler, runtime, connection(src), server,
                                scheduler(src, codecs), loader, driver]))
    return entry
