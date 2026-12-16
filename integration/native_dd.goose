// Trusted DD host only. No native handle or pointer enters worker memory.
// A child owns the instance and runs exactly one closed dd_fetch request.
import std;
import guest.driver;
import guest.abi;
import c_api.native;

fn native_fetch(module_bytes: const u8[:], input: const u8[:], out: u8[>..]&) -> bool {
    let handle = wcapi::dd_dispatch(0,guest::OPEN,0,0,wcapi::address(module_bytes),module_bytes.len as u64);
    if handle <= 0 { return false; }
    let h = handle as u64;
    let words = wcapi::alloc(64);
    fn invoke() -> bool {
        let fuel: u64 = 10000000;
        if wcapi::dd_dispatch(h,guest::RESET,fuel,256,0,0) != 0 { return false; }
        wcapi::save(words,fuel);
        let length = input.len as u64;
        if wcapi::dd_dispatch(h,guest::ALLOC,length,0,words,64) != 0 { return false; }
        let ptr = wcapi::load(words+8)&0xffffffff;
        if wcapi::dd_dispatch(h,guest::WRITE,ptr,0,wcapi::address(input),length) != 0 { return false; }
        if wcapi::dd_dispatch(h,guest::FETCH,ptr,length,words,64) != 0 { return false; }
        let packed = wcapi::load(words+8);
        let n = packed>>32;
        if n < 12 || n > 1048576 { return false; }
        out.resize(n as i64,0);
        return wcapi::dd_dispatch(h,guest::READ,packed&0xffffffff,0,wcapi::address(out),n) == 0;
    }
    let success = words != 0 && invoke();
    if words != 0 { wcapi::release(words); }
    let rc = wcapi::dd_dispatch(h,guest::CLOSE,0,0,0,0);
    return success && rc == 0;
}
