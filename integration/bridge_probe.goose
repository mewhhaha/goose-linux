// Embedded import-free fixture only. The application never supplies bytes,
// machine pointers, or an unchecked event selector.
import std;
import os;
import guest.driver;
import guest.abi;
import c_api.native;

fn open_guest(wasm: const u8[:]) -> u64 {
    let id = wcapi::dd_dispatch(0,guest::OPEN,0,0,wcapi::address(wasm),wasm.len as u64);
    assert(id > 0);
    return id as u64;
}
fn reset(h: u64, p: u64) {
    assert(wcapi::dd_dispatch(h,guest::RESET,10000,16,0,0) == 0);
    wcapi::save(p,10000);
    assert(wcapi::dd_dispatch(h,guest::RESUME,0,0,p,64) == -1);
}

fn begin(h: u64, p: u64, ptr: u64) {
    reset(h,p);
    assert(wcapi::dd_dispatch(h,guest::FETCH,ptr,4,p,64) == guest::BRIDGE);
    let expected: u64[7] = [7,ptr,4,3,4,5,6];
    for i in 7 { assert(wcapi::load(p+8+(i*8) as u64) == expected[i]); }
    assert(wcapi::load(p) > 0 && wcapi::load(p) < 10000);
    // No second entry while the previous export is suspended.
    assert(wcapi::dd_dispatch(h,guest::FETCH,ptr,4,p,64) == -1);
}

fn ack(h: u64, p: u64, value: u64) {
    let fuel = wcapi::load(p);
    assert(wcapi::dd_dispatch(h,guest::RESUME,value,0,p,64) == guest::BRIDGE);
    assert(wcapi::load(p) <= fuel && wcapi::load(p+8) == 0 && wcapi::load(p+16) == 17);
    for i in 5 { assert(wcapi::load(p+24+(i*8) as u64) == 0); }
}

fn finish(h: u64, p: u64, value: u64, expected: u64) {
    let fuel = wcapi::load(p);
    assert(wcapi::dd_dispatch(h,guest::RESUME,value,0,p,64) == 0);
    assert(wcapi::load(p) <= fuel && wcapi::load(p+8) == expected);
    assert(wcapi::dd_dispatch(h,guest::RESUME,1,0,p,64) == -1);
}

fn main() {
    // MODULE
    let a = open_guest(wasm[..]);
    let b = open_guest(wasm[..]);
    let p = wcapi::alloc(64);
    let q = wcapi::alloc(64);
    assert(p != 0 && q != 0);
    for i in 8 {
        begin(a,p,24);
        begin(b,q,32);
        ack(b,q,7);
        ack(a,p,23);
        finish(a,p,19,42);
        finish(b,q,1,8);
        begin(a,p,40);
        if i%2 == 0 { ack(a,p,33); }
        // Drop the old continuation from either suspension point.
        reset(a,p);
    }
    begin(a,p,48);
    ack(a,p,0xfffffffd);
    finish(a,p,0,0xfffffffd);
    begin(b,q,56);
    // One completed instance and one interrupted instance.
    assert(wcapi::dd_dispatch(a,guest::CLOSE,0,0,0,0) == 0);
    assert(wcapi::dd_dispatch(b,guest::CLOSE,0,0,0,0) == 0);
    wcapi::release(q);
    wcapi::release(p);
    write_stdout("native bridge ok\n");
}
