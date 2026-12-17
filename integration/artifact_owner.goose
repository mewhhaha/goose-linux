// Only the trusted compiler issues OPEN_IMAGE. Clones resolve a checked,
// executor-local template and cannot select a second serialized image.
fn dd_guest_enabled() -> bool { return true; }

fn dd_guest_open(peer: i64, tag: u64, wasm: const u8[:], core: i64, image: i64 = 0) -> i64 {
    if image == 0 { return open_guest(peer,tag,wasm,core,guest::OPEN); }
    if image != 1 || peer != 0 { return 0; }
    return open_guest(0,tag,wasm,core,guest::OPEN_IMAGE);
}

fn dd_guest_read(h: i64, op: i64, pos: u64, dst: u8[:]) -> i64 {
    if op != guest::COPY_IMAGE { return read_guest(h,op,pos,dst); }
    let i = guest_index(h);
    if i < 0 || !guests[i].template || pos != 0 || dst.len == 0 { return -1; }
    return wcapi::dd_dispatch(guests[i].ptr,op,0,0,wcapi::address(dst),dst.len as u64);
}

fn dd_guest_step(h: i64, op: i64, a: u64, b: u64, words: u64[:]) -> i64 {
    if op != guest::COPY_IMAGE { return step_guest(h,op,a,b,words); }
    let i = guest_index(h);
    if i < 0 || !guests[i].template || words.len != 0 || a != 0 || b != 0 { return -1; }
    return wcapi::dd_dispatch(guests[i].ptr,op,0,0,0,0);
}
