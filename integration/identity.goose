fn deliver(lane: i64, req: const HttpRequest&, fields: const u8[:], body: const u8[:]) {
    var wire: u8[>..] = [];
    http_write_chunked_head(200,fields,false,wire);
    if !emit(lane,wire,false) { return; }
    var pos: i64 = 0;
    while pos < body.len {
        let n = min(32768,body.len-pos);
        wire.clear();
        http_write_chunk(body[pos..pos+n],wire);
        if !emit(lane,wire,false) { return; }
        pos += n;
    }
    wire.clear();
    http_write_chunk_end(wire);
    let _ = emit(lane,wire,true);
}
