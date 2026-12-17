// sent/received are parent-owned. owned is private to each worker process.
var sent: i64[9] = [0;9];
var received: i64[9] = [0;9];
var owned: i64 = 0;
var probing = false;

fn next_command(lane: i64, parked: bool) -> ScriptTask {
    loop {
        let msg = script_receive(lane);
        if msg.key < 0 { assert(!parked); return msg; }
        if msg.lane != lane || msg.stamp%16 != lane { write_stderr("wrong-lane\n"); continue; }
        if msg.stamp <= owned { write_stderr("duplicate\n"); continue; }
        if msg.key == 0 && (!parked || msg.resume_for != owned) { write_stderr("stale-resume\n"); continue; }
        assert(msg.stamp == (if owned == 0 { 16+lane } else { owned+16 }) && parked == (msg.key == 0));
        owned = msg.stamp;
        return msg;
    }
}

fn fault_mode() -> bool {
    if arg_count() == 3 { return false; }
    var mode: u8[>..] = [];
    arg(3,mode);
    assert(arg_count() == 4 && mode[..] == "probe");
    return true;
}

// DD's normal fetch catches JS exceptions. Exercise its imported WASI
// exit separately and require a host error instead of process exit.
fn check_exit() {
    // Exercise the actual import against the exact addresses the guest
    // polls. There is no outstanding request when this probe runs.
    for lane in 8 {
        dd_guest_interrupt(lane,-1);
        dd_guest_interrupt(-1,1);
        dd_guest_interrupt(8,1);
        for j in 8 { assert(wcapi::load(gl_interrupt(j)) == (if lane == j { 0x7fff0002 } else { 0 })); }
        dd_guest_interrupt(lane,0);
        assert(wcapi::load(gl_interrupt(lane)) == 0);
    }
    // EXIT_MODULE
    let base = dd_guest_open(0,0,wasm,0);
    let h = dd_guest_open(base,0,"",0);
    dd_guest_close(base);
    assert(h > 0 && dd_guest_reset(h,0,10000,16) == 0);
    var buf: u8[1] = [0];
    assert(dd_guest_read(h,guest::READ,65536,buf) < 0);
    assert(dd_guest_write(h,guest::WRITE,65536,buf) < 0);
    var store = wrt::Store {};
    var io = ScriptIO { native: h, .. };
    store.fuel_remaining = 10000;
    let outcome = script_native_call(store,io,guest::FETCH,0,0);
    var error: u8[>..] = [];
    wtype::format_error(error,outcome.err);
    assert(error[..] == "Host: Scriptw exited");
    dd_guest_close(h);
    check_growth();
}

// Snapshot the command as well as DD's generation-tagged descriptor.
// POLLERR/HUP are returned even with an empty mask. An ordinary read EOF
// (including shutdown(SHUT_WR)) cannot cancel a response.
var reset_slot: i64[2] = [-1;2];
var reset_stamp: i64[2] = [0;2];
fn watch_running(poll: tcp::PollSet&) {
    for lane in SCRIPTW_SLOTS {
        reset_slot[lane] = -1;
        let job = g_fetch.jobs[lane];
        if job.state != FETCH_JS || job.interrupted || job.aborted { continue; }
        let conn = g_pool.conns[job.conn];
        if !conn.active || conn.handle != job.client { continue; }
        reset_slot[lane] = poll.handles.len;
        reset_stamp[lane] = sent[lane];
        poll.handles.push(job.client);
        poll.fds.push(tcp::descriptor(job.client));
    }
}

fn interrupt_reset(lane: i64, handle: i64, stamp: i64) -> bool {
    let job = g_fetch.jobs[lane];
    if job.state != FETCH_JS || job.interrupted || job.aborted ||
       stamp != sent[lane] || stamp <= received[lane] || job.client != handle ||
       g_pool.conns[job.conn].handle != handle { return false; }
    g_fetch.jobs[lane].aborted = true;
    cancelled += 1;
    g_fetch.jobs[lane].interrupted = true;
    dd_guest_interrupt(lane,1);
    if probing { write_stderr("socket-reset\n"); }
    return true;
}

fn check_running(poll: const tcp::PollSet&) {
    for lane in SCRIPTW_SLOTS {
        let i = reset_slot[lane];
        if i < 0 { continue; }
        let h = poll.handles[i];
        let stamp = reset_stamp[lane];
        if probing {
            assert(!interrupt_reset(lane,h,stamp-16));
            assert(!interrupt_reset(lane,h^(1 << 32),stamp));
        }
        if (tcp::ready(poll,i) & tcp::CLOSED) != 0 {
            assert(interrupt_reset(lane,h,stamp));
        }
    }
}

struct Template { key: i64 = 0, native: i64 = 0, tag: u64 = 0 }
var inherited: Template[8] = [Template {};8];

// A store reset and a snapshot restore are distinct guest operations.
// A shortened store must not disclose dirty bytes on the next grow.
fn check_growth() {
    // GROW_MODULE
    let base = dd_guest_open(0,0,module,0);
    assert(base > 0 && dd_guest_reset(base,0,10000,4) < 0);
    assert(dd_guest_open(base,0,"",8) == 0);
    let a = dd_guest_open(base,0,"",0);
    let b = dd_guest_open(base,0,"",1);
    assert(a > 0 && b > 0 && a != b);
    dd_guest_close(base);
    assert(dd_guest_open(base,0,"",0) == 0);
    var x: u8[1] = [0];
    assert(dd_guest_read(a,guest::READ,0,x) < 0);
    assert(dd_guest_reset(a,0,10000,4) == 0);
    assert(dd_guest_reset(a,1,10000,4) < 0);
    assert(dd_guest_reset(b,1,10000,4) == 0);
    assert(dd_guest_write(a,guest::WRITE,65535,"x") == 0);
    assert(dd_guest_step(a,guest::SNAPSHOT,0,0,[]) == 0);
    var words: u64[8] = [0;8];
    words[0] = 10000;
    assert(dd_guest_step(a,guest::RESUME,0,0,words) == -1);
    for i in 16 {
        assert(dd_guest_read(a,guest::READ,65536,x) < 0);
        assert(dd_guest_read(a,guest::READ,65535,x) == 0 && x[0] == 'x');
        assert(dd_guest_read(b,guest::READ,65535,x) == 0 && x[0] == 0);
        assert(dd_guest_step(a,guest::FETCH,3,0,words) == 0 && words[1] == 1);
        for page in 1..4 {
            let pos = (page * 65536) as u64;
            for offset in [0,1,4095,4096,32768,65535] {
                let at = pos + (offset as u64);
                assert(dd_guest_read(a,guest::READ,at,x) == 0 && x[0] == 0);
                assert(dd_guest_write(a,guest::WRITE,at,"D") == 0);
                assert(dd_guest_read(a,guest::READ,at,x) == 0 && x[0] == 'D');
            }
        }
        assert(dd_guest_write(a,guest::WRITE,65535,"y") == 0);
        if i < 15 { assert(dd_guest_step(a,guest::RESTORE,0,0,[]) == 0); }
    }
    assert(dd_guest_reset(a,0,10000,1) == 0);
    assert(dd_guest_step(a,guest::RESTORE,0,0,[]) < 0);
    assert(dd_guest_step(a,guest::FETCH,1,0,words) == 0 && words[1] == 0xffffffff);
    assert(dd_guest_read(a,guest::READ,65535,x) == 0 && x[0] == 0);
    assert(dd_guest_reset(a,0,10000,4) == 0);
    assert(dd_guest_step(a,guest::FETCH,3,0,words) == 0 && words[1] == 1);
    assert(dd_guest_read(a,guest::READ,262143,x) == 0 && x[0] == 0);
    dd_guest_close(a);
    let next = dd_guest_open(0,0,module,0);
    assert(next > b && dd_guest_reset(a,0,10000,4) < 0);
    assert(dd_guest_read(a,guest::READ,0,x) < 0);
    dd_guest_close(b);
    dd_guest_close(next);
    write_stderr("isolated-tail\n");
}
