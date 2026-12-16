import std;
import os;
import linux.fd;
import linux.file;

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
        else if cmd == "create" { report(0, linux::open_file(dir, "db", file, true)); }
        else if cmd == "close" { report(0, linux::close(file)); }
        else if cmd == "sync" { report(0, linux::sync(file)); }
        else if cmd == "dirsync" { report(0, linux::sync(dir)); }
        else if cmd == "unlink" { report(0, linux::unlink(dir, "db")); }
        else if cmd == "truncate" { report(0, linux::truncate(file, 19)); }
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
