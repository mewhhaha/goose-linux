// One serialized private control request. The pointer-free connection
// handle includes DD's generation. Keep the authenticated request in
// its bounded slot and parse it again before invoking the admin handler.
var rotation_handle: i64 = -1;
var rotation_deadline: i64 = 0;
var rotation_expired: bool = false;

fn defer_rotation(cidx: i64, req: const HttpRequest&) -> bool {
    if rotation_handle >= 0 {
        send_error(cidx, ERR_CONFLICT, "rotation pending", false, req.keep_alive);
        return true;
    }
    if rotation_expired {
        send_error(cidx, ERR_OVERLOADED, "rotation timed out", false, req.keep_alive);
        return true;
    }
    if g_fetch.active == 0 { return false; }
    rotation_handle = g_pool.conns[cidx].handle;
    rotation_deadline = clock_ns()+2000000000;
    g_pool.conns[cidx].fetch_deferred = true;
    write_stdout("draining\n");
    flush_stdout();
    return true;
}

fn resume_rotation(req: HttpRequest&) {
    if rotation_handle < 0 { return; }
    let expired = clock_ns() >= rotation_deadline;
    if !expired && g_fetch.active > 0 { return; }
    let idx = pool_find_by_handle(g_pool, rotation_handle);
    rotation_handle = -1;
    if idx < 0 { return; }
    assert(g_pool.conns[idx].role == ROLE_PRIVATE && g_pool.conns[idx].fetch_deferred);
    g_pool.conns[idx].fetch_deferred = false;
    rotation_expired = expired;
    process_connection_input(idx, req);
    rotation_expired = false;
}
