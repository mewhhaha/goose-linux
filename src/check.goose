import std;
import os;
import linux.fd;
import linux.tcp;
import linux.poll;
import linux.wakeup;

fn check(ok: bool, label: const u8[:]) {
    if !ok { write_stderr(label); write_stderr("\n"); exit(1); }
}

fn main() {
    check(linux::listen(linux::LOOPBACK, 65536, 1) == linux::INVALID, "overflowing port");
    check(linux::start_connect("bad", 1) == linux::INVALID, "short address");
    check(linux::close(4294967296) == linux::BAD_FD, "truncated descriptor");

    let listener = linux::listen(linux::LOOPBACK, 0, 4);
    check(listener >= 0, "listen");
    let port = linux::local_port(listener);
    check(port > 0 && port <= 65535, "ephemeral port");
    check(linux::listen(linux::LOOPBACK, port, 1) == -98, "address in use");
    check(linux::accept(listener) == linux::AGAIN, "accept would block");

    var set = linux::PollSet {};
    let wake = linux::wakeup();
    check(wake >= 0, "wakeup");
    check(linux::watch(set, listener, linux::READ) == 0, "first slot");
    check(linux::watch(set, wake, linux::READ) == 1, "second slot");
    check(linux::wait(set, 0) == 0, "timeout");
    check(linux::wait(set, 2147483648) == linux::INVALID, "timeout overflow");
    check(linux::notify(wake) == 0 && linux::notify(wake) == 0, "notify twice");
    check(linux::wait(set, 1000) == 1, "poll many");
    check(linux::ready(set, 0) == 0 && linux::ready(set, 1) == linux::READ, "second only");
    check(linux::drain(wake) == 0 && linux::wait(set, 0) == 0, "coalesced drain");
    check(linux::ready(set, 1) == 0, "cleared revents");
    check(linux::close(wake) == 0, "close event");
    check(linux::wait(set, 0) == 1 && linux::ready(set, 1) == linux::NVAL, "closed slot");
    linux::reset(set);
    check(linux::ready(set, 0) == linux::INVALID, "reset");

    let client = linux::start_connect(linux::LOOPBACK, port);
    check(client >= 0, "start connect");
    check(linux::wait_one(client, linux::WRITE, 1000) == linux::WRITE, "connect readiness");
    check(linux::socket_error(client) == 0, "connect result");
    check(linux::wait_one(listener, linux::READ, 1000) == linux::READ, "accept readiness");
    let peer = linux::accept(listener);
    check(peer >= 0, "accept");
    var buf: u8[1] = [0];
    check(linux::read(peer, buf) == linux::AGAIN, "read would block");
    check(linux::write(client, "x") == 1, "send");
    check(linux::wait_one(peer, linux::READ, 1000) == linux::READ, "read readiness");
    check(linux::read(peer, buf) == 1 && buf[0] == 'x', "payload");
    check(linux::close(client) == 0, "close client");
    check(linux::wait_one(peer, linux::READ, 1000) > 0 && linux::read(peer, buf) == 0, "EOF");
    check(linux::close(peer) == 0 && linux::close(listener) == 0, "close server");
    write_stdout("Linux host checks passed\n");
}
