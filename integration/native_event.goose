// Private trusted host only. The worker owns this handle across turns.
// Driver arguments live in a separate fixed buffer, never in guest memory.
import guest.driver;
import c_api.native;
extern fn gl_interrupt(lane: i64) -> u64;

fn dd_guest_reset(h: i64, lane: i64, fuel: u64, pages: u64) -> i64 {
    let word: u64 = if lane == SYNC_LANE { 0 } else { gl_interrupt(lane) };
    assert(lane == SYNC_LANE || word != 0);
    return wcapi::dd_dispatch(h as u64, guest::RESET, fuel, pages, word, 0);
}

fn dd_guest_read(h: i64, op: i64, pos: u64, dst: u8[:]) -> i64 {
    assert(op == guest::READ);
    return wcapi::dd_dispatch(h as u64, op, pos, 0, wcapi::address(dst), dst.len as u64);
}

fn dd_guest_write(h: i64, op: i64, pos: u64, src: const u8[:]) -> i64 {
    assert(op == guest::WRITE);
    return wcapi::dd_dispatch(h as u64, op, pos, 0, wcapi::address(src), src.len as u64);
}

fn dd_guest_step(h: i64, op: i64, a: u64, b: u64, words: u64[:]) -> i64 {
    if words.len == 0 {
        assert(op == guest::SNAPSHOT || op == guest::RESTORE || op == guest::CAN_REUSE);
        return wcapi::dd_dispatch(h as u64, op, a, b, 0, 0);
    }
    assert(words.len == 8 && op >= guest::RESUME && op <= guest::STATE);
    var buf: u8[64] = [0;64];
    let ptr = wcapi::address(buf);
    wcapi::save(ptr,words[0]);
    let rc = wcapi::dd_dispatch(h as u64, op, a, b, ptr, 64);
    for i in 8 { words[i] = wcapi::load(ptr+(i*8) as u64); }
    return rc;
}

// sent/received are parent-owned. owned is private to each worker process.
var sent: i64[9] = [0;9];
var received: i64[9] = [0;9];
var owned: i64 = 0;
var probing = false;

fn next_command(lane: i64, parked: bool) -> ScriptTask {
    loop {
        let msg = assemble(lane);
        if msg.key < 0 { assert(!parked); return msg; }
        assert(msg.lane == lane);
        if msg.stamp <= owned { write_stderr("duplicate\n"); continue; }
        if msg.key == 0 && (!parked || msg.resume_for != owned) { write_stderr("stale-resume\n"); continue; }
        assert(msg.stamp == owned+1 && parked == (msg.key == 0));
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
    // EXIT_MODULE
    let h = wcapi::dd_dispatch(0,guest::OPEN,0,0,wcapi::address(wasm),wasm.len as u64);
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
    assert(wcapi::dd_dispatch(h as u64,guest::CLOSE,0,0,0,0) == 0);
}
