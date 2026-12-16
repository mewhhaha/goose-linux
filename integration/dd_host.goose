// A bounded, process-isolated direct-worker host. Only the parent owns PIDs.
// Each child serves one request with DD's HTTP and interpreter code.
import std;
import os;
import base64;
import json;
import platform.tcp;
import dd_http;
import dd_common;
import deploy;
import dd_wasm;
import wtime.runtime.engine;
import linux.fd;
import linux.worker;
import linux.poll;
import runtime.executor;

const MAX_CHILDREN: i64 = 8;
const REQUEST_MS: i64 = 1000;

struct Child {
    pid: i64 = -1,
    channel: i64 = -1,
    deadline: i64 = 0,
    slot: i64 = -1,
}

fn request_json(req: const HttpRequest&, out: u8[>..]&) {
    out.append("{\"method\":");
    json::format_string(out, req.method);
    out.append(",\"url\":");
    json::format_string(out, req.target);
    out.append(",\"headers\":[");
    for i in req.headers.len {
        let h = req.headers[i];
        if i > 0 { out.push(','); }
        out.push('[');
        json::format_string(out, req.hdr_buf[h.name_off..h.name_off+h.name_len]);
        out.push(',');
        json::format_string(out, req.hdr_buf[h.val_off..h.val_off+h.val_len]);
        out.push(']');
    }
    out.append("],\"body_b64\":\"");
    base64::encode(out, req.body);
    out.append("\"}");
}

fn peer_ready(peer: i64, writing: bool) -> bool {
    var set = tcp::PollSet {};
    if writing { tcp::watch_write(set, peer); }
    else { tcp::watch(set, peer, false); }
    return tcp::wait(set, -1) > 0 && tcp::ready(set, 0) > 0;
}

fn serve_request(peer: i64, live: const Deployment&) {
    var wire: u8[>..] = [];
    var req = HttpRequest {};
    var buf: u8[4096] = [0; 4096];
    var status: i64 = 400;
    var response: u8[>..] = [];
    var fields: u8[>..] = [];
    while wire.len < 65536 {
        if !peer_ready(peer, false) { return; }
        let n = tcp::read(peer, buf);
        if n == -1 { continue; }
        if n <= 0 { return; }
        wire.append(buf[..n]);
        let parsed = http_parse_request(wire, 32768, req);
        if parsed == 0 { continue; }
        if parsed < 0 { break; }
        if live.control {
            var host: u8[>..] = [];
            var worker: u8[>..] = [];
            if !http_req_header(req, "host", host) { break; }
            if req.path[..] == "/v1" || ascii_starts_with(req.path[..], "/v1/") ||
               !extract_public_worker_from_host(host, worker) || worker[..] != live.name[..] {
                status = 404;
                break;
            }
            req.target.clear();
            req.target.append("http://");
            req.target.append(ascii_trim(host));
            req.target.append(req.path);
            if req.query.len > 0 { req.target.push('?'); req.target.append(req.query); }
        } else if req.path[..] != "/invoke" || req.method[..] != "POST" { break; }
        var input: u8[>..] = [];
        var err: u8[>..] = [];
        request_json(req, input);
        var module_id = live.module_id;
        if !wrt::module_handle_valid(g_wtime, module_id) { module_id = wasm_compile(live.guest, err); }
        if module_id.index >= 0 && rt_run_wasm(module_id, input, response, err) {
            status = 200;
            if live.control {
                var body: u8[>..] = [];
                var ws: u8[>..] = [];
                if !decode_response(response, status, fields, body, ws, err) || ws.len > 0 {
                    fields.clear(); body.clear(); status = 500;
                }
                response.clear();
                response.append(body);
            }
        }
        else { status = 500; response.clear(); }
        break;
    }
    wire.clear();
    http_write_response(status, if live.control { "" } else { "application/json" }, fields, response, req.method[..] == "HEAD", false, wire);
    var sent: i64 = 0;
    while sent < wire.len {
        if !peer_ready(peer, true) { return; }
        let n = tcp::write(peer, wire[sent..]);
        if n < 0 { return; }
        sent += n;
    }
}

fn release(c: Child&, cancel: bool) -> bool {
    let rc = if cancel { linux::cancel(c.pid) } else { linux::join(c.pid) };
    let closed = linux::close(c.channel);
    c = Child {};
    return rc >= 0 && closed == 0;
}

fn serve(listener: i64, stop: i64, live: Deployment&) -> bool {
    var children: Child[8] = [Child {}; 8];
    var set = linux::PollSet {};
    var ok = true;
    while ok {
        linux::reset(set);
        let shutdown = linux::watch(set, stop, linux::READ);
        let control = if live.control { linux::watch(set, 0, if live.outgoing.len == 0 { linux::READ } else { linux::WRITE }) } else { -1 };
        var free: i64 = -1;
        var timeout: i64 = -1;
        for i in MAX_CHILDREN {
            let c = &children[i];
            if c.pid < 0 { free = i; continue; }
            c.slot = linux::watch(set, c.channel, linux::READ);
            let ms = executor::wait_ms(c.deadline, REQUEST_MS);
            if timeout < 0 || ms < timeout { timeout = ms; }
        }
        let accept_slot = if free >= 0 { linux::watch(set, tcp::descriptor(listener), linux::READ) } else { -1 };
        let rc = linux::wait(set, timeout);
        if rc == linux::INTR { continue; }
        if rc < 0 { ok = false; break; }
        if linux::ready(set, shutdown) != 0 { break; }
        for i in MAX_CHILDREN {
            let c = &children[i];
            if c.pid < 0 { continue; }
            let expired = executor::expired(c.deadline);
            if expired || linux::ready(set, c.slot) != 0 {
                if !release(c, expired) { ok = false; }
            }
        }
        if live.control && linux::ready(set, control) != 0 && !advance_control(live) { break; }
        if !ok || free < 0 || linux::ready(set, accept_slot) == 0 { continue; }
        let peer = tcp::accept(listener);
        if peer == -2 { continue; }
        if peer < 0 { ok = false; break; }
        let pid, channel = linux::fork_worker();
        if pid == 0 {
            tcp::close(listener);
            let _ = linux::close(stop);
            for c in children { if c.pid > 0 { let _ = linux::close(c.channel); } }
            if live.control { let _ = linux::close(0); }
            serve_request(peer, live);
            tcp::close(peer);
            // Keep the channel open until process exit so a hangup implies
            // that it is safe for the parent to perform a blocking join.
            exit(0);
        }
        tcp::close(peer);
        if pid < 0 { ok = false; break; }
        children[free] = Child { pid, channel, executor::deadline(REQUEST_MS), -1 };
    }
    for i in MAX_CHILDREN {
        if children[i].pid > 0 && !release(children[i], true) { ok = false; }
    }
    return ok;
}

fn main() {
    let argv = args();
    var live = Deployment {};
    live.control = argv.len == 2 && argv[1] == "--control";
    if !live.control {
        var err: u8[>..] = [];
        if argv.len != 1 || !read_stdin(live.guest, 1048577) || live.guest.len > 1048576 { exit(2); }
        live.module_id = wasm_compile(live.guest, err);
        if live.module_id.index < 0 || !wasm_check_worker(live.module_id, err) { write_stderr(err); exit(2); }
    }
    let stop = linux::shutdown_fd();
    if stop < 0 { exit(1); }
    let listener = tcp::listen("127.0.0.1:0");
    if listener < 0 { let _ = linux::close(stop); exit(1); }
    var line: u8[>..] = [];
    format(line, tcp::local_port(listener), "\n");
    write_stdout(line);
    let ok = serve(listener, stop, live);
    tcp::close(listener);
    if linux::close(stop) < 0 || !ok { exit(1); }
}
