// Replaces the POSIX extern declarations in DD's platform/tcp.goose.
import linux.fd;
import linux.tcp;
import linux.poll;
import linux.termination;

fn retry(n: i64) -> bool { n == linux::AGAIN || n == linux::INTR }

fn bind_ip(ip: const u8[:], port: i64) -> i64 {
    if ip == "::1" { return linux::listen(linux::LOOPBACK6, port, 64); }
    if ip != "127.0.0.1" { return -1; }
    return linux::listen(linux::LOOPBACK, port, 64);
}
fn socket_port(fd: i64) -> i64 { linux::local_port(fd) }
fn socket_accept(fd: i64) -> i64 {
    let n = linux::accept(fd);
    return if retry(n) { -2 } else if n < 0 { -1 } else { n };
}
fn socket_close(fd: i64) { let _ = linux::close(fd); }
fn socket_read(fd: i64, data: u8[:]) -> i64 {
    let n = linux::read(fd, data);
    return if retry(n) { -1 } else if n < 0 { -2 } else { n };
}
fn socket_write(fd: i64, data: const u8[:]) -> i64 {
    let n = linux::write(fd, data);
    return if retry(n) { 0 } else if n < 0 { -1 } else { n };
}
fn poll_fds(fds: i64[:], timeout_ms: i64) -> i64 {
    var set = linux::PollSet {};
    for item in fds {
        if linux::watch(set, descriptor(item), (item >> 32) & 65535) < 0 { return -1; }
    }
    let stop = termination::event;
    if stop >= 0 && linux::watch(set, stop, linux::READ) < 0 { return -1; }
    let n = linux::wait(set, timeout_ms);
    if n < 0 { return if n == linux::INTR { 0 } else { -1 }; }
    if stop >= 0 {
        let flags = linux::ready(set, fds.len);
        if flags == linux::READ { return 0; }
        if flags != 0 { return -1; }
    }
    for i in fds.len {
        fds[i] = (fds[i] & 0xffffffffffff) | (linux::ready(set, i) << 48);
    }
    return n;
}
