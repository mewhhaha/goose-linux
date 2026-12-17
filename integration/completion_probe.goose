import std;
import os;
import platform.tcp;
import runtime.notify;
import linux.completion;
import linux.file;
import linux.poll;
import linux.worker;
import linux.tcp;
import linux.wakeup;

struct Job { seq: i64 }
struct Result { seq: i64 }
struct Permit { seq: i64 }
struct Barrier { phase: i64 }

thread_fn publisher() {
    for i in 96 {
        assert(qget<Job>().seq == i);
        assert(qput(Result { i }));
        if i%3 == 1 {
            assert(qput(Barrier { 0 }));
            assert(qget<Permit>().seq == i);
        }
        dd_notify();
        assert(qput(Barrier { 1 }));
    }
}

fn expect(fd: i64, ready: bool) {
    var set = tcp::PollSet {};
    tcp::watch(set,fd,false);
    assert(tcp::wait(set,if ready { 1000 } else { 0 }) == (if ready { 1 } else { 0 }));
    assert(tcp::ready(set,0) == (if ready { tcp::READ } else { 0 }));
}

fn take(i: i64) {
    let result, found = qpoll<Result>();
    assert(found && result.seq == i);
    let _, extra = qpoll<Result>();
    assert(!extra);
}

fn cancel_publisher(fd: i64) {
    let pid, peer = linux::fork_worker();
    assert(pid >= 0);
    if pid == 0 {
        assert(linux::write(peer,"x") == 1);
        dd_notify();
        var stop: u8[1] = [0];
        let _ = linux::read(peer,stop);
        return;
    }
    expect(fd,true);
    assert(linux::cancel(pid) == 0);
    // Reaping a sender must not lose its already published record.
    assert(tcp::completion_fd() == fd);
    var buf: u8[1] = [0];
    assert(linux::read(peer,buf) == 1 && buf[0] == 'x');
    assert(linux::close(peer) == 0);
    expect(fd,false);
}

fn main() {
    assert(completion::signal() == linux::BAD_FD);
    let fd = tcp::completion_fd();
    expect(fd,false);
    for _ in 8 { cancel_publisher(fd); }
    qlimit<Job>(1);
    qlimit<Result>(1);
    qlimit<Permit>(1);
    qlimit<Barrier>(1);
    let worker = thread_spawn(publisher);
    let full: u8[8] = [254,255,255,255,255,255,255,255];
    for i in 96 {
        if i%3 == 0 {
            // UINT64_MAX-1. The worker write must return EAGAIN.
            assert(linux::write_at_op(full,fd,0,1) == 8);
            assert(qput(Job { i }));
            assert(qget<Barrier>().phase == 1);
            expect(fd,true);
            assert(tcp::completion_fd() == fd);
            take(i);
        } else if i%3 == 1 {
            // A previous wake lets us consume the new record between
            // publication and notification. Its late wake is harmless.
            assert(qput(Job { i }));
            assert(qget<Barrier>().phase == 0);
            dd_notify();
            assert(tcp::completion_fd() == fd);
            take(i);
            assert(qput(Permit { i }));
            assert(qget<Barrier>().phase == 1);
            expect(fd,true);
            assert(tcp::completion_fd() == fd);
            let _, again = qpoll<Result>();
            assert(!again);
        } else {
            // Producer arrives after the final empty scan before wait.
            assert(tcp::completion_fd() == fd);
            let _, found = qpoll<Result>();
            assert(!found);
            assert(qput(Job { i }));
            expect(fd,true);
            assert(tcp::completion_fd() == fd);
            take(i);
            assert(qget<Barrier>().phase == 1);
        }
        expect(fd,false);
    }
    thread_wait(worker);
    assert(completion::shutdown() == 0);
    let next = linux::wakeup();
    assert(next == fd);
    assert(completion::signal() == linux::BAD_FD && completion::shutdown() == linux::BAD_FD);
    expect(next,false);
    assert(linux::close(next) == 0);
    for _ in 32 {
        assert(tcp::completion_fd() == fd);
        expect(fd,false);
        assert(completion::shutdown() == 0);
    }
    write_stdout("96 results, 8 cancellations, 32 reopens\n");
}
