import std;
import os;
import linux.file;
import linux.lock;
import linux.shared;

// Commands use byte offsets in the stock SQLite 3.46.1 Unix WAL index.
// Do not change the live index. "publish" is for a separate scratch file.
fn main() {
    var dir = linux::Directory {};
    var file = linux::File {};
    var region = linux::Region {};
    var next = linux::Region {};
    var buf: u8[32768] = [0;32768];
    var stale = linux::Region {};
    fn report(rc: i64) {
        var out: u8[>..] = [];
        format(out,"0 ",rc,"\n");
        write_stdout(out);
    }
    let rc = linux::directory(".",dir);
    report(rc);
    if rc != 0 { return; }
    var line: u8[>..] = [];
    loop {
        line.clear();
        if !read_line(line) { break; }
        let cmd = line[..];
        if cmd == "open" { report(linux::open_file(dir,"db-shm",file)); }
        else if cmd == "readonly" { report(linux::open_readonly(dir,"db-shm",file)); }
        else if cmd == "close" { report(linux::close(file)); }
        else if cmd == "pin" { report(linux::lock_shared(file,128,1)); }
        else if cmd == "unpin" { report(linux::unlock(file,128,1)); }
        else if cmd == "writer" { report(linux::lock_exclusive(file,120,1)); }
        else if cmd == "checkpoint" { report(linux::lock_exclusive(file,121,1)); }
        else if cmd == "unlock" { report(linux::unlock(file,120,2)); }
        else if cmd == "attach" { report(linux::map_shared(file,0,32768,false,region)); }
        else if cmd == "edit" { report(linux::map_shared(file,32768,32768,true,region)); }
        else if cmd == "invalid" { report(linux::map_shared(file,1,4096,false,region)); }
        else if cmd == "mx" { report(linux::load_acquire(region,16)); }
        else if cmd == "mirror" { linux::shared_barrier(); report(linux::load_acquire(region,64)); }
        else if cmd == "last" { report(linux::load_acquire(region,32764)); }
        else if cmd == "publish" { report(linux::store_release(region,32764,0xfedcba98)); }
        else if cmd == "unaligned" { report(linux::load_acquire(region,2)); }
        else if cmd == "past" { report(linux::load_acquire(region,32768)); }
        else if cmd == "header" {
            let status = linux::read_region(region,0,buf[..96]);
            report(status);
            if status == 0 { write_stdout(buf[..96]); }
        }
        else if cmd == "grow" { report(linux::truncate(file,65536)); }
        else if cmd == "second" { report(linux::map_shared(file,32768,32768,true,next)); }
        else if cmd == "dropsecond" { report(linux::unmap(next)); }
        else if cmd == "page" {
            let status = linux::read_region(next,0,buf);
            report(status);
            if status == 0 { write_stdout(buf); }
        }
        else if cmd == "patch" { report(linux::write_region(next,32763,"delta")); }
        else if cmd == "overflow" { report(linux::write_region(next,32764,"delta")); }
        else if cmd == "empty" { report(linux::read_region(region,32768,buf[..0])); }
        else if cmd == "badread" { report(linux::read_region(region,1,buf)); }
        else if cmd == "badwrite" { report(linux::write_region(region,0,"x")); }
        else if cmd == "stale" { report(linux::load_acquire(stale,0)); }
        else if cmd == "detach" {
            stale.token = region.token;
            report(linux::unmap(region));
        } else { exit(2); }
    }
    if next.token != 0 && linux::unmap(next) != 0 { exit(3); }
    if region.token != 0 && linux::unmap(region) != 0 { exit(3); }
    if file.handle != 0 && linux::close(file) != 0 { exit(4); }
    if linux::close(dir) != 0 { exit(5); }
}
