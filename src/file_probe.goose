import std;
import os;
import linux.fd;
import linux.file;
import linux.lock;

// SQLite unix VFS byte ranges. Lock policy belongs to the pager.
const PENDING: i64 = 1073741824;
const RESERVED: i64 = PENDING + 1;
const SHARED: i64 = PENDING + 2;

fn report(n: i64, rc: i64) {
    var line: u8[>..] = [];
    format(line, n, " ", rc, "\n");
    write_stdout(line);
}

fn main() {
    var dir = linux::Directory {};
    var file = linux::File {};
    let opened = linux::directory(".", dir);
    report(0, opened);
    if opened < 0 { return; }
    var line: u8[>..] = [];
    var buf: u8[8203] = [0; 8203];
    loop {
        line.clear();
        if !read_line(line) { break; }
        let cmd = line[..];
        if cmd == "open" { report(0, linux::open_file(dir, "db", file)); }
        else if cmd == "readonly" { report(0, linux::open_readonly(dir, "db", file)); }
        else if cmd == "create" { report(0, linux::open_file(dir, "db", file, true)); }
        else if cmd == "close" { report(0, linux::close(file)); }
        else if cmd == "sync" { report(0, linux::sync(file)); }
        else if cmd == "dirsync" { report(0, linux::sync(dir)); }
        else if cmd == "unlink" { report(0, linux::unlink(dir, "db")); }
        else if cmd == "truncate" { report(0, linux::truncate(file, 19)); }
        else if cmd == "shared" { report(0, linux::lock_shared(file, SHARED, 510)); }
        else if cmd == "exclusive" { report(0, linux::lock_exclusive(file, SHARED, 510)); }
        else if cmd == "reserve" { report(0, linux::lock_exclusive(file, RESERVED, 1)); }
        else if cmd == "reserved" { report(0, linux::lock_conflict(file, RESERVED, 1)); }
        else if cmd == "pending" { report(0, linux::lock_exclusive(file, PENDING, 1)); }
        else if cmd == "unlock" { report(0, linux::unlock(file, PENDING, 512)); }
        else if cmd == "badlock" { report(0, linux::lock_shared(file, PENDING, 0)); }
        else if cmd == "sibling" {
            var other = linux::File {};
            if linux::open_file(dir, "db", other) != 0 { exit(4); }
            let rc = linux::lock_exclusive(other, RESERVED, 1);
            if linux::close(other) != 0 { exit(5); }
            report(0, rc);
        }
        else if cmd == "stat" {
            var info = linux::FileStat {};
            let rc = linux::stat(file, info);
            var result: u8[>..] = [];
            format(result, info.device, " ", info.inode, " ", info.size, " ", info.io_block, " ", rc, "\n");
            write_stdout(result);
        } else if cmd == "write" {
            for i in buf.len { buf[i] = (i*17+1) as! u8; }
            let n, rc = linux::write_at(file, 4294967301, buf);
            report(n, rc);
        } else if cmd == "read" {
            let n, rc = linux::read_at(file, 4294967301, buf);
            report(n, rc);
            write_stdout(buf[..n]);
        } else if cmd == "bounds" {
            let n, rc = linux::write_at(file, 9223372036854775807, "x");
            report(n, rc);
        } else if cmd == "escape" { report(0, linux::open_file(dir, "../db", file)); }
        else { exit(2); }
    }
    if file.handle != 0 { let _ = linux::close(file); }
    if linux::close(dir) != 0 { exit(3); }
}
