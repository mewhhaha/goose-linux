// One committed, permanent public Scriptw worker. Only a private controller
// can send this startup packet. It contains no handles or guest addresses.
var committed: u8[>..] = [];

fn ctrl_load_active_deployments(res: SqlResult&) -> bool {
    let data = committed[..];
    if data.len < 12 { return false; }
    let n: i64 = get_u32_le(data,0);
    if n < 1 || n > 128 || 12+n > data.len { return false; }
    let id = data[4..4+n];
    let rows = data[4+n..];
    if get_u32_le(rows,0) != 1 || get_u32_le(rows,4) != 9 { return false; }
    // DD's decoder assumes a trusted in-memory SQL provider. Validate
    // lengths and tags again before handing it a message from another process.
    var pos: i64 = 8;
    for col in 6 {
        if pos+5 > rows.len || rows[pos] != 3 { return false; }
        let len: i64 = get_u32_le(rows,pos+1);
        pos += 5;
        if pos+len > rows.len { return false; }
        let value = rows[pos..pos+len];
        if col == 0 {
            var normalized: u8[>..] = [];
            if !validate_worker_name(value,normalized) || value != normalized[..] { return false; }
        }
        if col == 1 && value != id { return false; }
        if col == 2 && len == 0 { return false; }
        if col == 3 && value != "{\"runtime\":\"scriptw\",\"public\":true,\"bindings\":[]}" { return false; }
        if col >= 4 && value != "[]" { return false; }
        pos += len;
    }
    // NULL headers, permanent deployment, NULL expiration.
    if pos+11 != rows.len || rows[pos] != 0 || rows[pos+1] != 1 ||
       get_i64_le(rows,pos+2) != 0 || rows[pos+10] != 0 { return false; }
    res.raw.append(rows);
    return sql_decode(res);
}

fn load_routes() -> bool {
    rt_restore_from_storage();
    return g_rt.restore_failures.len == 0 && g_rt.workers.len == 1;
}
