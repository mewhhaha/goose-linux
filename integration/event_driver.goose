import json;
import dd_common;
import dd_http;
import http_encoding;
import platform.http;
import platform.tcp;
import linux.wakeup;
import linux.tcp;
import linux.fd;
import scriptw.model;
import scriptw.compiler;

var wake: i64 = -1;
fn dd_notify() { assert(linux::notify(wake) == 0); }

root struct Routes {
    workers: WorkerEntry[>..] = [],
    str_buf: u8[>..] = [],
}

var g_rt = Routes {};
var served: i64 = 0;
var cancelled: i64 = 0;
var peak: i64 = 0;
var waiting: i64 = 0;
var started: i64 = 0;
var emitted: i64 = 0;
var timers: i64 = 0;
fn now_unix_ms() -> i64 { return time_ns()/1000000; }

fn register(name: const u8[:], source: const u8[:], public: bool) -> bool {
    var normalized: u8[>..] = [];
    if !validate_worker_name(name,normalized) || name != normalized[..] ||
       rt_find_worker(name) >= 0 || g_rt.workers.len >= 4 || source.len > 65536 { return false; }
    let key = g_rt.workers.len+1;
    var err: u8[>..] = [];
    if !scriptw_compile(key,source,"",err) { write_stderr(err); return false; }
    let n = script_cache.modules[key-1].size;
    if n > COLD_MAX { return false; }
    let start, size = rt_push_str(name);
    g_rt.workers.push(WorkerEntry { active:true, name_off:start, name_len:size, scriptw_id:key,
        scriptw:true, is_wasm:true, is_public:public, .. });
    return true;
}

fn setting(index: i64) -> i64 {
    var text: u8[>..] = [];
    arg(index,text);
    var v: i64 = 0;
    assert(text.len <= 6);
    for c in text { assert(c >= '0' && c <= '9'); v = 10*v + (c-'0') as i64; }
    assert(v > 0);
    return v;
}

fn main() {
    let expected = setting(1);
    g_srv.script_timeout_ms = setting(2);
    g_srv.script_idle_ms = 0;
    g_srv.max_body_bytes = 40960;
    g_srv.public_base_domain.append("example.com");
    if !load_routes() { exit(2); }
    wake = linux::wakeup();
    assert(wake >= 0);
    init_fetches();
    // Accepted descriptors cannot leak into the interpreter processes.
    for lane in SCRIPTW_SLOTS { script_threads[lane] = thread_spawn(script_thread,lane); }
    g_srv.public_listener = tcp::listen("127.0.0.1:0");
    assert(g_srv.public_listener > 0);
    var line: u8[>..] = [];
    format(line,tcp::local_port(g_srv.public_listener)," ",script_cache.bytes.len,"\n");
    write_stdout(line);
    // DD_POLL
    assert(served == expected && g_fetch.active == 0 && g_fetch.input_bytes == 0);
    tcp::close(g_srv.public_listener);
    script_shutdown();
    assert(linux::close(wake) == 0);
    line.clear();
    format(line,served," ",started," ",emitted," ",timers," ",waiting," ",g_fetch.parallel_requests," ",cancelled," ",peak,"\n");
    write_stdout(line);
}
