
// Only a server launched with a private data directory may persist machine
// code. Reject public directories and foreign files without changing modes.
export fn gl_private(fd: i64, directory: i64) -> i64 {
    var st: i64[18] = [0;18];
    if sys_fstat(fd,st) != 0 || ((st[3] >> 32) & 0xffffffff) != sys_geteuid() { return 0; }
    let kind = st[3] & 0xf000;
    if directory == 1 { return if kind == 0x4000 && (st[3] & 63) == 0 { 1 } else { 0 }; }
    return if directory == 0 && kind == 0x8000 && (st[3] & 63) == 0 && st[2] == 1 { 1 } else { 0 };
}
