// Trusted standalone wtime driver only. One executor owns its registry.
// The supervisor compiles immutable templates before fork. Children
// resolve those inherited templates locally and never receive pointers.
import guest.driver;
import guest.abi;
import c_api.native;
extern fn dd_guest_interrupt(lane: i64, expired: i64) = "dd_guest_interrupt";
extern fn gl_interrupt(lane: i64) -> u64;

struct GuestSlot {
    id: i64 = 0, ptr: u64 = 0, tag: u64 = 0, template: bool = false,
    lane: i64 = -1, live: bool = false, pending: bool = false,
}

// Eight cached modules, eight lanes and one validation lane. The serial
// is never reused even when the same native address is allocated again.
var guests: GuestSlot[17] = [GuestSlot {};17];
var serial_guest: i64 = 0;

fn guest_index(id: i64) -> i64 {
    if id > 0 {
        for slot,i in guests { if slot.id == id { return i; } }
    }
    return -1;
}

fn dd_guest_open(peer: i64, tag: u64, wasm: const u8[:], core: i64) -> i64 {
    return open_guest(peer,tag,wasm,core,guest::OPEN);
}

fn open_guest(peer: i64, tag: u64, wasm: const u8[:], core: i64, op: i64) -> i64 {
    if core < 0 || core >= 8 || serial_guest == 9223372036854775807 { return 0; }
    var parent: u64 = 0;
    var src: u64 = 0;
    if peer == 0 {
        if wasm.len == 0 { return 0; }
        src = wcapi::address(wasm);
    } else {
        let i = guest_index(peer);
        if i < 0 || !guests[i].template || guests[i].tag != tag || wasm.len != 0 { return 0; }
        parent = guests[i].ptr;
    }
    for i in guests.len {
        if guests[i].id != 0 { continue; }
        let h = wcapi::dd_dispatch(parent,op,tag,0,src,wasm.len as u64);
        if h <= 0 { return 0; }
        serial_guest++;
        guests[i] = GuestSlot { id: serial_guest, ptr: h as u64, tag: tag, template: peer == 0, .. };
        return serial_guest;
    }
    return 0;
}

fn dd_guest_close(handle: i64) {
    if handle == 0 { return; }
    let i = guest_index(handle);
    assert(i >= 0);
    let ptr = guests[i].ptr;
    guests[i] = GuestSlot {};
    assert(wcapi::dd_dispatch(ptr,guest::CLOSE,0,0,0,0) == 0);
}

fn dd_guest_reset(h: i64, lane: i64, fuel: u64, pages: u64) -> i64 {
    let i = guest_index(h);
    if i < 0 || guests[i].template || lane < 0 || lane > SYNC_LANE ||
       (guests[i].lane != -1 && guests[i].lane != lane) { return -1; }
    let word: u64 = if lane == SYNC_LANE { 0 } else { gl_interrupt(lane) };
    assert(lane == SYNC_LANE || word != 0);
    guests[i].live = false;
    guests[i].pending = false;
    guests[i].lane = lane;
    let rc = wcapi::dd_dispatch(guests[i].ptr,guest::RESET,fuel,pages,word,0);
    guests[i].live = rc == 0;
    return rc;
}

fn dd_guest_read(h: i64, op: i64, pos: u64, dst: u8[:]) -> i64 {
    let i = guest_index(h);
    if i < 0 || !guests[i].live || op != guest::READ { return -1; }
    return wcapi::dd_dispatch(guests[i].ptr,op,pos,0,wcapi::address(dst),dst.len as u64);
}

fn dd_guest_write(h: i64, op: i64, pos: u64, src: const u8[:]) -> i64 {
    let i = guest_index(h);
    if i < 0 || !guests[i].live || op != guest::WRITE { return -1; }
    return wcapi::dd_dispatch(guests[i].ptr,op,pos,0,wcapi::address(src),src.len as u64);
}

fn dd_guest_step(h: i64, op: i64, a: u64, b: u64, words: u64[:]) -> i64 {
    let i = guest_index(h);
    if i < 0 || !guests[i].live || guests[i].pending != (op == guest::RESUME) { return -1; }
    if words.len == 0 {
        if op != guest::SNAPSHOT && op != guest::RESTORE && op != guest::CAN_REUSE { return -1; }
        return wcapi::dd_dispatch(guests[i].ptr,op,a,b,0,0);
    }
    if words.len != 8 || op < guest::RESUME || op > guest::STATE { return -1; }
    var buf: u8[64] = [0;64];
    let ptr = wcapi::address(buf);
    wcapi::save(ptr,words[0]);
    let rc = wcapi::dd_dispatch(guests[i].ptr,op,a,b,ptr,64);
    guests[i].pending = rc > 0;
    for j in 8 { words[j] = wcapi::load(ptr+(j*8) as u64); }
    return rc;
}
