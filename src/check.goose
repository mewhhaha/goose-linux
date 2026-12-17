import std;
import os;
import linux.fd;
import linux.tcp;
import linux.poll;
import linux.wakeup;
import linux.worker;

fn check(ok: bool, label: const u8[:]) {
    if !ok { write_stderr(label); write_stderr("\n"); exit(1); }
}

// Do not consume any input until the kernel's send buffer fills. Use
// changing byte patterns to catch skipped or duplicated short-write tails.
fn pressure(sender: i64, receiver: i64) {
    var block_data: u8[65536] = [0; 65536];
    for i in block_data.len { block_data[i] = i as! u8; }
    var sent: i64 = 0;
    loop {
        let n = linux::write(sender, block_data[sent%block_data.len..]);
        if n == linux::INTR { continue; }
        if n == linux::AGAIN { break; }
        check(n > 0 && sent < 64*1024*1024, "bounded send pressure");
        sent += n;
    }
    check(sent > 0, "queued bytes");
    var received: i64 = 0;
    while received < sent {
        check(linux::wait_one(receiver, linux::READ, 2000) > 0, "pressure data available");
        let n = linux::read(receiver, block_data);
        if n == linux::INTR || n == linux::AGAIN { continue; }
        check(n > 0, "pressure read");
        for i in n { check(block_data[i] == ((received+i) as! u8), "partial send offset"); }
        received += n;
    }
    check(received == sent, "pressure byte count");
    check(linux::wait_one(sender, linux::WRITE, 2000) == linux::WRITE, "pressure relieved");
}

fn main() {
    check_tcp(linux::LOOPBACK);
    check_tcp(linux::LOOPBACK6);
    check_workers();
}

fn check_tcp(address: const u8[:]) {
    check(linux::listen(address, 65536, 1) == linux::INVALID, "overflowing port");
    check(linux::start_connect("bad", 1) == linux::INVALID, "short address");
    check(linux::close(4294967296) == linux::BAD_FD, "truncated descriptor");

    let listener = linux::listen(address, 0, 4);
    check(listener >= 0, "listen");
    let port = linux::local_port(listener);
    check(port > 0 && port <= 65535, "ephemeral port");
    check(linux::listen(address, port, 1) == -98, "address in use");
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

    let client = linux::start_connect(address, port);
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
    pressure(client, peer);
    check(linux::close(client) == 0, "close client");
    check(linux::wait_one(peer, linux::READ, 1000) > 0 && linux::read(peer, buf) == 0, "EOF");
    check(linux::close(peer) == 0 && linux::close(listener) == 0, "close server");
    check(linux::remaining_ms(1, 2) == 0 && linux::remaining_ms(1, 0) == 1, "deadline");
    check(linux::remaining_ms(9223372036854775807, 0) == 2147483647, "deadline cap");
}

fn check_workers() {
    let event = linux::wakeup();
    check(event >= 0, "worker event");
    let pid, channel = linux::fork_worker();
    check(pid >= 0, "fork");
    if pid == 0 {
        check(linux::notify(event) == 0, "child notify");
        check(linux::close(event) == 0, "child close");
        let _ = linux::wait_one(channel, linux::READ, -1);
        exit(3);
    }
    check(linux::wait_one(event, linux::READ, 1000) == linux::READ, "worker wakeup");
    check(linux::drain(event) == 0, "worker drain");
    check(linux::cancel(pid) == 0, "cancel");
    check(linux::join(pid) == -10, "cancel already reaped child");
    check(linux::close(channel) == 0 && linux::close(event) == 0, "channel cleanup");
    let done, completion = linux::fork_worker();
    check(done >= 0, "second fork");
    if done == 0 { exit(7); }
    check(linux::wait_one(completion, linux::READ, 1000) > 0, "exit readiness");
    check(linux::join(done) == 7 << 8, "wait status");
    check(linux::close(completion) == 0, "completion cleanup");
    check(linux::cancel(0) == linux::INVALID && linux::join(-1) == linux::INVALID, "invalid pid");
    check_supply();
    write_stdout("Linux host checks passed\n");
}

// The parent reaps the supplied sibling even after the template exits.
// Leave an unread packet on each previous channel and force fd reuse.
fn check_supply() {
    check(linux::adopt_descendants() == 0,"initialize transfer");
    check_unreceived();
    let template,control = linux::fork_worker();
    check(template >= 0,"template");
    var buf: u8[2] = [0;2];
    if template == 0 {
        for i in 24 {
            check(linux::read(control,buf) == 1 && buf[0] == 'r',"supply request");
            let endpoint = linux::supply_worker(control);
            if endpoint >= 0 {
                check(linux::read(endpoint,buf) == 1 && buf[0] == i as u8,"fresh channel");
                check(linux::write(endpoint,buf[..1]) == 1,"echo");
                check(linux::write(endpoint,"x") == 1,"unread");
                exit(7);
            }
        }
        exit(0);
    }
    var reused = -1;
    for i in 24 {
        check(linux::write(control,"r") == 1,"command");
        let pid,fd = linux::receive_worker(control);
        check(pid > 0 && pid != template && fd >= 0 && fd != control,"sibling transfer");
        if i == 0 { reused = fd; }
        check(fd == reused && linux::wait_one(fd,linux::READ,0) == 0,"isolated fd reuse");
        if i == 23 { check(linux::join(template) == 0,"launcher exit"); }
        buf[0] = i as u8;
        check(linux::write(fd,buf[..1]) == 1,"send");
        check(linux::join(pid) == 7 << 8 && linux::join(pid) == -10,"one owner");
        check(linux::read(fd,buf) == 1 && buf[0] == i as u8,"fresh reply");
        check(linux::close(fd) == 0,"release channel");
    }
    check(linux::close(control) == 0,"release control");
}

// Lose the launcher after clone and leave the transferred right queued.
// Closing control must release the peer and permit an exact sibling join.
fn check_unreceived() {
    let launcher,fd = linux::fork_worker();
    check(launcher >= 0,"fork spare");
    if launcher == 0 {
        let channel = linux::supply_worker(fd);
        if channel >= 0 {
            var byte: u8[1] = [0];
            check(linux::read(channel,byte) == 0,"release queued endpoint");
            exit(4);
        }
        exit(0);
    }
    check(linux::join(launcher)==0 && linux::close(fd)==0,"drop transfer");
    let orphan = linux::abandoned_worker();
    check(orphan > 0 && linux::join(orphan) == 4<<8,"join undelivered sibling");
    check(linux::abandoned_worker() == 0,"one loss receipt");
}
