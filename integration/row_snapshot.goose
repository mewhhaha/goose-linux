// One complete reply owned by this isolate. No range survives the RPC.
fn snapshot_text(es: Es&, bytes: const u8[:]) -> Val {
    let start = es.units.len;
    es.units.resize(start+bytes.len,0);
    var i = 0;
    while i+4 <= bytes.len {
        let a = bytes[i];
        let b = bytes[i+1];
        let c = bytes[i+2];
        let d = bytes[i+3];
        if (a | b | c | d) >= 128 { break; }
        es.units[start+i] = a;
        es.units[start+i+1] = b;
        es.units[start+i+2] = c;
        es.units[start+i+3] = d;
        i += 4;
    }
    while i < bytes.len && bytes[i] < 128 {
        es.units[start+i] = bytes[i];
        i++;
    }
    if i < bytes.len {
        es.units.resize(start+i);
        utf8_to_units(es.units,bytes[i..]);
    }
    if es.gc_host || es.gc_floor > 0 { return v_str(js_tail(es,start)); }
    return v_str(str_from_tail(es,start));
}

fn snapshot_rows(es: Es&, data: const u8[:]) -> Val {
    if !snapshot_rows_valid(data) { return v_null(); }
    let count: i64 = get_u32_le(data,0);
    var revision: u8[>..] = [];
    format_int(revision,get_i64_le(data,10));
    let root = plain_obj(es);
    let version = snapshot_text(es,revision[..]);
    add_prop(es,root,atom(es,"version"),version,PF_DEFAULT);
    let items = array_new(es);
    let names = [atom(es,"k"),atom(es,"v"),atom(es,"e")];
    var off = 19;
    for _ in 1..count {
        let row = plain_obj(es);
        for key in names {
            let size: i64 = get_u32_le(data,off+1);
            off += 5;
            let value = snapshot_text(es,data[off..off+size]);
            add_prop(es,row,key,value,PF_DEFAULT);
            off += size;
        }
        el_push(es,items,v_obj(row));
    }
    add_prop(es,root,atom(es,"items"),v_obj(items),PF_DEFAULT);
    return v_obj(root);
}
