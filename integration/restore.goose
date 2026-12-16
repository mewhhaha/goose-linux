import std;
import linux.file;
import sqlite;
import json;
import dd_common;
import dd_http;
import deploy;

// The caller supplies a private, immutable Online Backup in DELETE mode.
// A journal requires recovery. Never interpret a live database as a snapshot.
fn absent(dir: const linux::Directory&, name: const u8[:]) -> bool {
    var probe = linux::File {};
    let rc = linux::open_readonly(dir, name, probe);
    if rc == 0 { let _ = linux::close(probe); }
    return rc == -2; // ENOENT
}

fn snapshot(image: u8[>..]&) -> bool {
    var dir = linux::Directory {};
    var file = linux::File {};
    if linux::directory(".", dir) != 0 { return false; }
    let opened = absent(dir, "control.db-journal") && absent(dir, "control.db-wal")
        && absent(dir, "control.db-shm") && linux::open_readonly(dir, "control.db", file) == 0;
    let closed = linux::close(dir);
    if !opened { return false; }
    var info = linux::FileStat {};
    if closed != 0 || linux::stat(file, info) != 0 || info.size < 100 || info.size > 16777216 {
        let _ = linux::close(file);
        return false;
    }
    image.resize(info.size, 0);
    let n, err = linux::read_at(file, 0, image[..]);
    return linux::close(file) == 0 && err == 0 && n == info.size;
}

// Parse each JSON column separately before composing a DD request. A malformed
// stored field must never introduce a sibling field or change another column.
fn append_column(body: u8[>..]&, value: const u8[:]) -> bool {
    var doc: json::Node[>..] = [];
    var dec: u8[>..] = [];
    let root, err = json::parse(value, doc, dec);
    if err.len != 0 || !root { return false; }
    json_serialize_node(root, body);
    return true;
}

fn build_request(row: const sqlite::Row&, req: HttpRequest&) -> bool {
    let v = row.values[..];
    for i in 6 { if v[i].kind != sqlite::Kind.Text { return false; } }
    if v[6].kind != sqlite::Kind.Null || v[7].kind != sqlite::Kind.Integer ||
        v[8].kind != sqlite::Kind.Integer || v[8].integer != 0 || v[9].kind != sqlite::Kind.Null { return false; }
    req.method.append("POST");
    req.path.append("/v1/deploy");
    req.body.append("{\"name\":");
    json::format_string(req.body, sqlite::bytes(row,v[1]));
    req.body.append(",\"source\":");
    json::format_string(req.body, sqlite::bytes(row,v[2]));
    req.body.append(",\"config\":");
    if !append_column(req.body, sqlite::bytes(row,v[3])) { return false; }
    req.body.append(",\"assets\":");
    if !append_column(req.body, sqlite::bytes(row,v[4])) { return false; }
    req.body.append(",\"server_modules\":");
    if !append_column(req.body, sqlite::bytes(row,v[5])) { return false; }
    req.body.append("}");
    return req.body.len <= 1500000;
}

fn restore(live: Deployment&) -> bool {
    var image: u8[>..] = [];
    if !snapshot(image) { return false; }
    let db, err = sqlite::open(image);
    if err.len != 0 { return false; }
    var active = sqlite::Cursor { db: db, .. };
    if sqlite::table(active, "active_deployments").len != 0 { return false; }
    var key = sqlite::Row {};
    let found, why = sqlite::next(active, key);
    if !found || why.len != 0 || key.values.len != 3 || key.values[0].kind != sqlite::Kind.Text ||
        key.values[1].kind != sqlite::Kind.Text || key.values[2].kind != sqlite::Kind.Integer { return false; }
    let worker = sqlite::bytes(key,key.values[0]);
    let id = sqlite::bytes(key,key.values[1]);
    if worker.len == 0 || id.len == 0 { return false; }
    var row = sqlite::Row {};
    let extra, problem = sqlite::next(active, row);
    if extra || problem.len != 0 { return false; }

    // DD's composite join. Never fall back to the most recent row.
    var history = sqlite::Cursor { db: db, .. };
    if sqlite::table(history, "deployments").len != 0 { return false; }
    var req = HttpRequest {};
    loop {
        let more, issue = sqlite::next(history, row);
        if issue.len != 0 { return false; }
        if !more { break; }
        if row.values.len != 10 { return false; }
        if sqlite::bytes(row,row.values[0]) != id { continue; }
        if req.body.len != 0 || sqlite::bytes(row,row.values[1]) != worker ||
            row.payload.len > 1500000 || !build_request(row, req) { return false; }
    }
    var response: u8[>..] = [];
    var msg: u8[>..] = [];
    return req.body.len != 0 && publish(req, live, response, msg, true) && live.name[..] == worker;
}
