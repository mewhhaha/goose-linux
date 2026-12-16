import std;
import os;
import linux.fd;
import linux.tcp;
import linux.poll;

// One connection, one five-byte request. Handle a split frame, short sends,
// and a readiness notification that races with the next syscall.
fn exchange(fd: i64) -> bool {
    var request: u8[5] = [0; 5];
    var received: i64 = 0;
    while received < request.len {
        let mask = linux::wait_one(fd, linux::READ, 5000);
        if mask == linux::INTR { continue; }
        if mask <= 0 { return false; }
        let n = linux::read(fd, request[received..]);
        if n == linux::AGAIN || n == linux::INTR { continue; }
        if n <= 0 { return false; }
        received += n;
    }
    if request[..] != "ping\n" { return false; }

    let reply = "pong\n";
    var sent: i64 = 0;
    while sent < reply.len {
        let mask = linux::wait_one(fd, linux::WRITE, 5000);
        if mask == linux::INTR { continue; }
        if mask <= 0 { return false; }
        let n = linux::write(fd, reply[sent..]);
        if n == linux::AGAIN || n == linux::INTR { continue; }
        if n <= 0 { return false; }
        sent += n;
    }
    return true;
}

fn serve(listener: i64) -> bool {
    let port = linux::local_port(listener);
    if port <= 0 { return false; }
    var line: u8[>..] = [];
    format(line, "127.0.0.1:", port, "\n");
    write_stdout(line);
    loop {
        let mask = linux::wait_one(listener, linux::READ, 30000);
        if mask == linux::INTR { continue; }
        if mask <= 0 || (mask & linux::READ) == 0 { return false; }
        let peer = linux::accept(listener);
        if peer == linux::AGAIN || peer == linux::INTR { continue; }
        if peer < 0 { return false; }
        let ok = exchange(peer);
        return linux::close(peer) == 0 && ok;
    }
}

fn main() {
    let listener = linux::listen(linux::LOOPBACK, 0, 8);
    if listener < 0 { write_stderr("listen failed\n"); exit(1); }
    let ok = serve(listener);
    if linux::close(listener) != 0 || !ok {
        write_stderr("loopback exchange failed\n");
        exit(1);
    }
}
