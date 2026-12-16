import std;
import json;
import base64;
import dd_common;
import dd_http;
import dd_wasm;
import linux.fd;
import linux.tcp;
import wtime.runtime.engine;

// One immutable generation is inherited by each fork. Only the parent
// replaces it, after full validation. Keep bytes for DD pool eviction.
root struct Deployment {
    name: u8[>..] = [],
    guest: u8[>..] = [],
    module_id: wrt::ModuleHandle = wrt::ModuleHandle {},
    generation: i64 = 0,
    control: bool = false,
    incoming: u8[>..] = [],
    outgoing: u8[>..] = [],
    sent: i64 = 0,
}

fn publish(req: const HttpRequest&, live: Deployment&, resp_body: u8[>..]&, err_out: u8[>..]&, restoring: bool = false) -> bool {
    if req.method[..] != "POST" || req.path[..] != "/v1/deploy" { return false; }
    // DD_PARSE
    // Control accepts temporary workers. Only offline restore may load
    // a persistent worker. Neither mode grants bindings.
    if temporary == restoring || !is_pub || has_ah || asset_count != 0 || !cfg_n { return false; }
    var field .= cfg_n.first;
    while field {
        if field.key == "bindings" {
            if field.first { return false; }
        } else if field.key == "cache" {
            let enabled = json::member(field, "enabled");
            if enabled { let b, _ = json::as_bool(enabled); if b { return false; } }
        } else if field.key != "public" { return false; }
        field .= field.next;
    }
    let server_modules_json = smods_json[..];
    // DD_MODULE
    if !is_wasm || wasm_bytes.len > 1048576 { return false; }
    let id = wasm_compile(wasm_bytes, err_out);
    if id.index < 0 || !wasm_check_worker(id, err_out) { return false; }
    live.guest.clear();
    live.guest.append(wasm_bytes);
    live.name.clear();
    live.name.append(norm_name);
    live.module_id = id;
    live.generation += 1;
    var dep_id: u8[>..] = [];
    format(dep_id, "local-", live.generation);
    // DD_REPLY
    return true;
}

// Only an inherited, nonblocking AF_UNIX stream carries control traffic.
// One outstanding HTTP request. EOF means shutdown. Never block the
// listener on a partial control read or a slow reader of acknowledgements.
fn advance_control(live: Deployment&) -> bool {
    if live.outgoing.len > 0 {
        let n = linux::write(0, live.outgoing[live.sent..]);
        if n == linux::AGAIN || n == linux::INTR { return true; }
        if n <= 0 { return false; }
        live.sent += n;
        if live.sent == live.outgoing.len { live.sent = 0; live.outgoing.clear(); }
        return true;
    }
    var buf: u8[16384] = [0; 16384];
    let n = linux::read(0, buf);
    if n == linux::AGAIN || n == linux::INTR { return true; }
    if n <= 0 || live.incoming.len+n > 1572864 { return false; }
    live.incoming.append(buf[..n]);
    var req = HttpRequest {};
    let rc = http_parse_request(live.incoming, 1500000, req);
    if rc == 0 { return true; }
    if rc < 0 || req.consumed != live.incoming.len { return false; }
    var response: u8[>..] = [];
    var err: u8[>..] = [];
    let ok = publish(req, live, response, err);
    if !ok { response.clear(); response.append("{\"ok\":false}"); }
    http_write_response(if ok { 200 } else { 400 }, "application/json", "", response, false, true, live.outgoing);
    live.incoming.clear();
    return true;
}
