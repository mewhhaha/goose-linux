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
        else if cmd == "stale" { report(linux::load_acquire(stale,0)); }
        else if cmd == "detach" {
            stale.token = region.token;
            report(linux::unmap(region));
        } else { exit(2); }
    }
    if region.token != 0 && linux::unmap(region) != 0 { exit(3); }
    if file.handle != 0 && linux::close(file) != 0 { exit(4); }
    if linux::close(dir) != 0 { exit(5); }
}
