"""Add generation control to a disposable native DD event loop."""
from event_loop import HERE, cut, replace


def install(entry, *, committed=False, core=False):
    if core:
        import core_owner
        core_owner.install(entry.parent, entry)
    s = entry.read_text()
    s = replace(s, "fn main() {", "fn serve_generation(control: i64) {")
    # Close authority descriptors in validation, Scriptw and codec workers.
    if core:
        marker = "thread_fn script_core(core: i64, pin: i64) {"
        s = replace(s, marker, marker+"\n    close_management();")
    for name in ["script_thread", "stream_worker"]:
        marker = f"thread_fn {name}(lane: i64) {{"
        if name == "script_thread" or marker in s:
            s = replace(s, marker, marker+"\n    close_management();")
    s = replace(s, "if !load_routes() { script_shutdown(); exit(2); }", """
    if !load_routes() {
        script_shutdown();
        let _ = signal_generation(control,"E");
        return;
    }
    if !signal_generation(control,"R") || command(control,30000) != 'B' {
        script_shutdown();
        return;
    }""")
    s = cut(s, "    g_srv.public_listener = tcp::listen(", "    var poll = tcp::PollSet", """
    let admin = tcp::handle(control);
    var accepting = false;
    var drain: i64 = 0;
    assert(signal_generation(control,"B"));
    """)
    s = replace(s, "        tcp::watch(poll, g_srv.public_listener, false);", """
        tcp::watch(poll,admin,false);
        if accepting { tcp::watch(poll,g_srv.public_listener,false); }""")
    s = replace(s, "        let n = tcp::wait(poll, wait_ms);", """
        if drain > 0 {
            wait_ms = min(wait_ms,max(1,executor::wait_ms(drain,100)));
        }
        let n = tcp::wait(poll, wait_ms);""")
    s = replace(s, "            if h == g_srv.public_listener {", """
            if h == admin {
                let op = command(control,100);
                if op == 'P' && accepting {
                    accepting = false;
                    assert(signal_generation(control,"P"));
                } else if op == 'G' && !accepting && drain == 0 {
                    assert(signal_generation(control,"G"));
                    accepting = true;
                } else {
                    assert(op == 'D' || op == 'X' || op < 0);
                    accepting = false;
                    drain = executor::deadline(expected);
                }
                continue;
            }
            if h == g_srv.public_listener {
                if !accepting { continue; }""")
    s = replace(s, "        if served >= expected && g_fetch.active == 0 && pool_active_count(g_pool) == 0 { break; }", """
        if drain > 0 {
            for i in SCRIPTW_SLOTS {
                let job = g_fetch.jobs[i];
                if job.state != FETCH_FREE && job.deadline > drain { g_fetch.jobs[i].deadline = drain; }
            }
            if executor::expired(drain) {
                for c,i in g_pool.conns {
                    if c.active && !c.fetch_pending { pool_close_conn(g_pool,i); }
                }
            }
            if g_fetch.active == 0 && pool_active_count(g_pool) == 0 { break; }
        }""")
    s = replace(s, "    assert(served == expected && g_fetch.active == 0 && g_fetch.input_bytes == 0);",
                "    assert(drain > 0 && g_fetch.active == 0 && g_fetch.input_bytes == 0);")
    s = replace(s, "    tcp::close(g_srv.public_listener);", "")
    s = s[:s.index("    line.clear();", s.index("    assert(completion::shutdown()"))] + "}\n"
    supervisor = (HERE/"generation.goose").read_text()
    if committed:
        # The extra byte distinguishes oversize SOCK_SEQPACKET datagrams.
        supervisor = replace(supervisor, "var request: u8[10] = [0;10];",
                             "var request: u8[>..] = []; request.resize(65537,0);")
        supervisor = replace(supervisor, "if size != 9 || id != serial {",
                             "if id != serial || size > 65536 || size < 9 || (op != 'S' && size != 9) {")
        supervisor = replace(supervisor, "                serve_generation(fd);",
                             "                committed.append(request[9..size]);\n                serve_generation(fd);")
    entry.write_text(s+supervisor)
    return entry
