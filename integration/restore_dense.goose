// Only for a completed, compiler-owned Scriptw invocation whose dd_state(0)
// successfully restored mutable globals. No Wasm-visible shrink operation.
// Preserve wtime's resize(...,0) rule for any growth on the next turn.
fn restore_private_image(s: wrt::Store&, image: const u32[:]) -> bool {
    if s.mems.len != 1 || image.len <= 0 { return false; }
    let mem = s.mems[0];
    let bytes = (image.len as u64)*4;
    if !mem.is_flat0 || mem.concurrent || mem.atomic_private || mem.ty.shared ||
        mem.view_base != 0 || mem.ty.index_type != wtype::IndexType.I32 ||
        mem.ty.page_size_log2 != 16 || bytes > guest::SNAPSHOT_LIMIT ||
        bytes % 65536 != 0 || bytes > mem.byte_len || (bytes >> 16) < mem.ty.limits.min ||
        mem.cur_pages*65536 != mem.byte_len || mem.byte_len != s.total_mem_bytes ||
        mem.byte_len != (s.fast_mem0.len as u64)*4 || mem.byte_len > s.dense_limit { return false; }
    s.fast_mem0.clear();
    s.fast_mem0.append(image);
    s.mems[0].cur_pages = bytes >> 16;
    s.mems[0].byte_len = bytes;
    s.total_mem_bytes = bytes;
    return true;
}
