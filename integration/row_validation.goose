// DD SqlResult header, NULL/version/NULL, then three length-delimited
// strings per row. Validate the entire packet before creating VM values.
fn snapshot_rows_valid(data: const u8[:]) -> bool {
    if data.len < 19 || data.len >= 6*524288+32768 || get_u32_le(data,4) != 3 { return false; }
    let count: i64 = get_u32_le(data,0);
    if count < 1 || count-1 > (data.len-19)/15 { return false; }
    if data[8] != 0 || data[9] != 1 || data[18] != 0 || get_i64_le(data,10) < 0 { return false; }
    var off = 19;
    for _ in (count-1)*3 {
        if data.len-off < 5 || (data[off] != 3 && data[off] != 4) { return false; }
        let size: i64 = get_u32_le(data,off+1);
        off += 5;
        if size > data.len-off { return false; }
        off += size;
    }
    return off == data.len;
}
