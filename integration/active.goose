import linux.file;
import sqlite;

// Produce the nine-column result consumed by rt_restore_from_storage.
// Only immutable Scriptw deployments without modules, assets or capabilities.
fn active_row(res: SqlResult&, row: const sqlite::Row&) -> bool {
    let v = row.values[..];
    for i in 6 { if v[i].kind != sqlite::Kind.Text { return false; } }
    let config = sqlite::bytes(row,v[3]);
    if config != "{\"runtime\":\"scriptw\",\"public\":true,\"bindings\":[]}" &&
       config != "{\"runtime\":\"scriptw\",\"public\":false,\"bindings\":[]}" { return false; }
    if sqlite::bytes(row,v[2]).len > 65536 || sqlite::bytes(row,v[4]) != "[]" ||
       sqlite::bytes(row,v[5]) != "[]" || v[6].kind != sqlite::Kind.Null ||
       v[7].kind != sqlite::Kind.Integer || v[8].kind != sqlite::Kind.Integer ||
       v[8].integer != 0 || v[9].kind != sqlite::Kind.Null { return false; }
    for i in 6 {
        res.raw.push(3);
        put_bytes_u32(res.raw, sqlite::bytes(row,v[if i < 2 { 1-i } else { i }]));
    }
    res.raw.push(0);
    res.raw.push(1);
    put_i64_le(res.raw,0);
    res.raw.push(0);
    return true;
}

fn ctrl_load_active_deployments(res: SqlResult&) -> bool {
    var image: u8[>..] = [];
    if !snapshot(image) { return false; }
    let db, err = sqlite::open(image);
    if err.len != 0 { return false; }
    var active = sqlite::Cursor { db: db, .. };
    if sqlite::table(active,"active_deployments").len != 0 { return false; }
    var key = sqlite::Row {};
    var row = sqlite::Row {};
    put_u32_le(res.raw,0);
    put_u32_le(res.raw,9);
    loop {
        let found, why = sqlite::next(active,key);
        if why.len != 0 { return false; }
        if !found { break; }
        if res.raw[0] >= 4 || key.values.len != 3 || key.values[0].kind != sqlite::Kind.Text ||
            key.values[1].kind != sqlite::Kind.Text || key.values[2].kind != sqlite::Kind.Integer { return false; }
        let worker = sqlite::bytes(key,key.values[0]);
        let id = sqlite::bytes(key,key.values[1]);
        var normalized: u8[>..] = [];
        if !validate_worker_name(worker,normalized) || normalized[..] != worker ||
            id.len == 0 || id.len > 128 { return false; }
        var history = sqlite::Cursor { db: db, .. };
        if sqlite::table(history,"deployments").len != 0 { return false; }
        var matched = false;
        loop {
            let more, issue = sqlite::next(history,row);
            if issue.len != 0 { return false; }
            if !more { break; }
            if row.values.len != 10 || row.values[0].kind != sqlite::Kind.Text { return false; }
            if sqlite::bytes(row,row.values[0]) != id { continue; }
            if matched || row.values[1].kind != sqlite::Kind.Text ||
                sqlite::bytes(row,row.values[1]) != worker || !active_row(res,row) { return false; }
            matched = true;
        }
        if !matched { return false; }
        res.raw[0] += 1;
    }
    return res.raw[0] > 0 && sql_decode(res);
}

fn load_routes() -> bool {
    rt_restore_from_storage();
    return g_rt.restore_failures.len == 0 && g_rt.workers.len > 0;
}
