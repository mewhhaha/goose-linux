namespace linux;

import linux.fd;
import linux.socket;

extern fn send(fd: i64, data: const u8[:], to: const u8[:]) -> i64 = "wt_send";
extern fn recv(fd: i64, data: u8[:], from: u8[:]) -> i64 = "wt_recv";

const AF_INET: i64 = 2;
const AF_INET6: i64 = 10;
const STREAM: i64 = 1;
const IN_PROGRESS: i64 = -115;
let LOOPBACK: u8[4] = [127, 0, 0, 1];

let LOOPBACK6: u8[16] = [0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,1];

// The runner uses a 28-byte address for both IP families. sin_family is
// little-endian on Linux x64. sin_port and address bytes are network order.
// IPv6 flowinfo and scope stay zero. Only unscoped addresses are supported.
fn open_ip(ip: const u8[:], port: i64, op: i64) -> i64 {
    if (ip.len != 4 && ip.len != 16) || port < 0 || port > 65535 { return INVALID; }
    var addr: u8[28] = [0; 28];
    let family = if ip.len == 4 { AF_INET } else { AF_INET6 };
    let offset = if ip.len == 4 { 4 } else { 8 };
    addr[0] = family as u8;
    addr[2] = (port >> 8) as u8;
    addr[3] = (port & 255) as u8;
    copy_from(addr[offset..offset+ip.len],ip);
    let fd = linuxabi::socket(linuxabi::CREATE, family, STREAM, addr);
    if fd < 0 { return fd; }
    let rc = linuxabi::socket(op, fd, 0, addr);
    if rc < 0 && !(op == linuxabi::CONNECT && rc == IN_PROGRESS) {
        let _ = close(fd);
        return rc;
    }
    return fd;
}

fn listen(ip: const u8[:], port: i64, backlog: i64) -> i64 {
    if backlog < 1 || backlog > 2147483647 { return INVALID; }
    let fd = open_ip(ip, port, linuxabi::BIND);
    if fd < 0 { return fd; }
    var empty: u8[0] = [];
    let rc = linuxabi::socket(linuxabi::LISTEN, fd, backlog, empty);
    if rc < 0 {
        let _ = close(fd);
        return rc;
    }
    return fd;
}

fn local_port(fd: i64) -> i64 {
    if !valid_fd(fd) { return BAD_FD; }
    var addr: u8[28] = [0; 28];
    let rc = linuxabi::socket(linuxabi::LOCAL, fd, 0, addr);
    if rc < 0 { return rc; }
    return (addr[2] as i64) * 256 + (addr[3] as i64);
}

fn accept(fd: i64) -> i64 {
    if !valid_fd(fd) { return BAD_FD; }
    var addr: u8[28] = [0; 28];
    return linuxabi::socket(linuxabi::ACCEPT, fd, 0, addr);
}

// Even an immediate success can be polled. Wait for WRITE or failure,
// then consume SO_ERROR once before using the connection.
fn start_connect(ip: const u8[:], port: i64) -> i64 {
    return open_ip(ip, port, linuxabi::CONNECT);
}

fn socket_error(fd: i64) -> i64 {
    if !valid_fd(fd) { return BAD_FD; }
    var empty: u8[0] = [];
    return linuxabi::socket(linuxabi::ERROR, fd, 0, empty);
}

inline fn read(fd: i64, data: u8[:]) -> i64 {
    if !valid_fd(fd) { return BAD_FD; }
    var empty: u8[0] = [];
    return recv(fd, data, empty);
}

inline fn write(fd: i64, data: const u8[:]) -> i64 {
    if !valid_fd(fd) { return BAD_FD; }
    return send(fd, data, "");
}

// Linux applies its own minimum, maximum and accounting multiplier.
// Always handle short writes even when a buffer size was requested.
extern fn send_buffer(fd: i64, size: i64) -> i64 = "gl_sndbuf";
