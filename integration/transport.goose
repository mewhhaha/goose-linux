// Test-only poll adapter. All accepted descriptors stay in the parent.
import dd_http;
import dd_common;
import platform.tcp;
import linux.tcp;
import linux.fd;
import linux.wakeup;

var wake: i64 = -1;
var owner: i64 = 0;
fn dd_notify() { assert(linux::notify(wake) == 0); }

// DD's public dd_fetch frame from rt_run_wasm. This fixture reads the
// body at the end of the frame, independently of variable header sizes.
fn pack(req: const HttpRequest&, data: u8[>..]&) {
    put_u32_le(data,req.method.len as u32);
    put_u32_le(data,req.target.len as u32);
    put_u32_le(data,req.headers.len as u32);
    put_u32_le(data,req.body.len as u32);
    data.append(req.method);
    data.append(req.target);
    for h in req.headers {
        put_u32_le(data,h.name_len as u32);
        put_u32_le(data,h.val_len as u32);
        data.append(req.hdr_buf[h.name_off..h.name_off+h.name_len]);
        data.append(req.hdr_buf[h.val_off..h.val_off+h.val_len]);
    }
    data.append(req.body);
    assert(data.len <= 65536);
}

fn failed_write(lane: i64) {
    script_publish(lane,-1,0,0,StorageToken {},"","","");
}

fn emit(lane: i64, data: const u8[:], last: bool) -> bool {
    assert(data.len > 0 && data.len <= 61440);
    script_publish(lane,if last { -2 } else { SCRIPTW_STREAM_CHUNK },0,0,StorageToken {},data,"","");
    if last { return true; }
    let ack = script_receive(lane);
    assert(ack.lane == lane && ack.key == 0 && (ack.status == owner || ack.status == -owner));
    if ack.status < 0 { failed_write(lane); return false; }
    return true;
}

struct Channel {
    id: i64 = -1,
    previous: i64 = -1,
    deadline: i64 = 0,
    active: bool = false,
    cancelled: bool = false,
    final: bool = false,
    offset: i64 = 0,
    bytes: u8[..61440] = "",
}

var completed: i64 = 0;
var aborted: i64 = 0;
var expired: i64 = 0;
var stale: i64 = 0;
var paused: i64 = 0;
var rejected: i64 = 0;
var cancelled: i64 = 0;
var peak: i64 = 0;

fn retire(c: Channel&) {
    if !c.cancelled { tcp::close(c.id); }
    c.previous = c.id;
    c.id = -1;
    c.bytes.clear();
    c.offset = 0;
    c.deadline = 0;
    c.active = false;
    c.final = false;
    c.cancelled = false;
    completed += 1;
}

fn credit(c: Channel&, lane: i64) {
    assert(c.active && !c.final && c.bytes.len > 0);
    let ack = ScriptTask { lane: lane, status: if c.cancelled { -c.id } else { c.id }, .. };
    script_send(lane,ack);
    c.bytes.clear();
    c.offset = 0;
}

fn abort_peer(c: Channel&, lane: i64, timeout: bool) {
    if timeout { expired += 1; } else { aborted += 1; }
    tcp::close(c.id);
    c.cancelled = true;
    if !c.active || c.final { retire(c); return; }
    // Keep ownership until the worker returns its terminal message.
    c.deadline = executor::deadline(3000);
    if c.bytes.len > 0 { credit(c,lane); }
}

fn flush_peer(c: Channel&, lane: i64) {
    if executor::expired(c.deadline) { abort_peer(c,lane,true); return; }
    let n = tcp::write(c.id,c.bytes[c.offset..]);
    if n < 0 { abort_peer(c,lane,false); return; }
    c.offset += n;
    if c.offset < c.bytes.len { paused += 1; return; }
    if c.final { retire(c); } else { credit(c,lane); }
}

fn receive(c: Channel&, msg: const ScriptResult&) {
    if msg.handle != c.id || !c.active { stale += 1; return; }
    assert(c.bytes.len == 0 && msg.data.len == msg.first && msg.first <= 61440);
    if msg.op == -1 {
        if c.cancelled { cancelled += 1; } else { rejected += 1; }
        retire(c);
        return;
    }
    assert(msg.op == -2 || msg.op == SCRIPTW_STREAM_CHUNK);
    c.final = msg.op == -2;
    assert(msg.first > 0);
    if c.cancelled && c.final { retire(c); return; }
    c.bytes.append(msg.data);
    peak = max(peak,c.bytes.len);
    if c.cancelled { credit(c,msg.lane); return; }
    flush_peer(c,msg.lane);
}

fn read_peer(c: Channel&, lane: i64, inject: bool) {
    var buf: u8[8192] = [0;8192];
    let n = tcp::read(c.id,buf);
    if n == -1 { return; }
    if n <= 0 || c.active { abort_peer(c,lane,false); return; }
    if c.bytes.len+n > 53248 { rejected += 1; retire(c); return; }
    c.bytes.append(buf[..n]);
    var req = HttpRequest {};
    let rc = http_parse_request(c.bytes,49152,req);
    if rc == 0 { return; }
    if rc < 0 || req.consumed != c.bytes.len || req.method[..] != "POST" ||
        req.headers.len > 64 || req.body.len == 0 || req.body.len%8 != 0 {
        rejected += 1;
        retire(c);
        return;
    }
    if inject && c.previous > 0 && tcp::descriptor(c.previous) == tcp::descriptor(c.id) {
        // Replay an old completion through the actual result queue.
        var old = ScriptResult { handle: c.previous, lane: lane, op: -2, first: 3, .. };
        old.data.append("old");
        assert(qput(old));
        dd_notify();
    }
    c.active = true;
    assert(dd_scriptw_submit(lane,1,c.bytes,c.id,c.deadline,false,StorageToken {}) == 0);
    c.bytes.clear();
}

fn number(i: i64) -> i64 {
    var s: u8[>..] = [];
    arg(i,s);
    assert(s.len > 0 && s.len <= 6);
    var n: i64 = 0;
    for b in s { assert(b >= '0' && b <= '9'); n = n*10+(b-'0') as i64; }
    return n;
}

fn main() {
    // GUEST
    let count = number(1);
    let timeout = number(2);
    let inject = arg_count() > 3;
    assert(timeout > 0 && count > 0);
    assert(linux::send_buffer(-1,8192) == linux::BAD_FD);
    assert(linux::send_buffer(0,0) == linux::INVALID);
    wake = linux::wakeup();
    assert(wake >= 0);
    executor::init(2);
    qlimit<ScriptResult>(4);
    var err: u8[>..] = [];
    assert(script_prepare(1,wasm,err));
    var lanes: Channel[2] = [Channel {};2];
    for lane in 2 {
        script_threads[lane] = thread_spawn(script_thread,lane);
    }
    let listener = tcp::listen("127.0.0.1:0");
    assert(listener > 0);
    var line: u8[>..] = [];
    format(line,tcp::local_port(listener),"\n");
    write_stdout(line);
    var set = tcp::PollSet {};
    var accepted: i64 = 0;
    while completed < count {
        tcp::reset(set);
        tcp::watch(set,wake,false);
        var free: i64 = -1;
        var ms: i64 = 30000;
        for i in 2 {
            if lanes[i].id < 0 {
                if free < 0 { free = i; }
                continue;
            }
            if !lanes[i].cancelled { tcp::watch(set,lanes[i].id,lanes[i].active && lanes[i].bytes.len > 0); }
            ms = executor::wait_ms(lanes[i].deadline,ms);
        }
        if free >= 0 && accepted < count { tcp::watch(set,listener,false); }
        assert(tcp::wait(set,ms) >= 0);
        for i in 2 {
            if lanes[i].id >= 0 && executor::expired(lanes[i].deadline) {
                assert(!lanes[i].cancelled);
                abort_peer(lanes[i],i,true);
            }
        }
        for j in set.handles.len {
            let mask = tcp::ready(set,j);
            if mask == 0 { continue; }
            let id = set.handles[j];
            if id == wake {
                assert(linux::drain(wake) == 0);
                loop {
                    let msg, ok = qpoll<ScriptResult>();
                    if !ok { break; }
                    assert(msg.lane >= 0 && msg.lane < 2);
                    receive(lanes[msg.lane],msg);
                }
            } else if id == listener {
                let peer = tcp::accept(listener);
                if peer == -2 { continue; }
                assert(peer > 0 && free >= 0);
                assert(linux::send_buffer(tcp::descriptor(peer),16384) == 0);
                lanes[free].id = peer;
                lanes[free].deadline = executor::deadline(timeout);
                accepted += 1;
            } else {
                for i in 2 {
                    if lanes[i].id != id || lanes[i].cancelled { continue; }
                    if (mask & tcp::CLOSED) != 0 { abort_peer(lanes[i],i,false); }
                    else if (mask & tcp::READ) != 0 { read_peer(lanes[i],i,inject); }
                    else if (mask & tcp::WRITE) != 0 && lanes[i].bytes.len > 0 { flush_peer(lanes[i],i); }
                }
            }
        }
    }
    tcp::close(listener);
    script_shutdown();
    assert(linux::close(wake) == 0);
    line.clear();
    format(line,completed," ",aborted," ",expired," ",cancelled," ",stale," ",paused," ",rejected," ",peak,"\n");
    write_stdout(line);
}
