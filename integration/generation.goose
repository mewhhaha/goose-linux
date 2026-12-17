// The supervisor never creates a queue or maps native code. Each fork
// owns one DD loop, one set of immutable templates and a private pool.
import binary;
import linux.worker;
import linux.poll;

struct Generation {
    pid: i64 = -1,
    fd: i64 = -1,
    ready: bool = false,
}

var inherited_listener: i64 = -1;
var inherited_control: i64 = -1;
fn close_management() {
    assert(linux::close(inherited_listener) == 0);
    assert(linux::close(inherited_control) == 0);
}

fn command(fd: i64, timeout: i64) -> i64 {
    let until = executor::deadline(timeout);
    var msg: u8[2] = [0;2];
    loop {
        let flags = linux::wait_one(fd,linux::READ,executor::wait_ms(until,timeout));
        if flags == linux::INTR { continue; }
        if flags <= 0 { return -1; }
        let n = linux::read(fd,msg);
        if n == linux::INTR || n == linux::AGAIN { continue; }
        return if n == 1 { msg[0] as i64 } else { -1 };
    }
}

fn signal_generation(fd: i64, op: const u8[:]) -> bool {
    assert(op.len == 1);
    loop {
        let n = linux::write(fd,op);
        if n != linux::INTR { return n == 1; }
    }
}

fn reply(text: const u8[:], value: i64) {
    var line: u8[>..] = [];
    format(line,text," ",value,"\n");
    write_stdout(line);
}

// Read the completion before waiting. A wedged or crashed generation
// cannot consume a later one's status, nor can it block the listener.
fn reap(g: Generation&, timeout: i64) -> bool {
    if g.pid <= 0 { return true; }
    let deadline = executor::deadline(timeout);
    var done = false;
    loop {
        let ack = command(g.fd,executor::wait_ms(deadline,timeout));
        if ack == 'Z' { done = true; break; }
        if ack < 0 || executor::expired(deadline) { break; }
    }
    var clean = false;
    if done { clean = linux::join(g.pid) == 0; }
    else { assert(linux::cancel(g.pid) == 0); }
    assert(linux::close(g.fd) == 0);
    g = Generation {};
    return clean;
}

fn discard(g: Generation&) {
    if g.pid <= 0 { return; }
    let _ = signal_generation(g.fd,"X");
    let _clean = reap(g,20000);
}

fn release_generation(fd: i64) {
    tcp::close(g_srv.public_listener);
    let _ = signal_generation(fd,"Z");
    assert(linux::close(fd) == 0);
}

fn main() {
    let limit = setting(1);
    assert(limit <= 30000);
    g_srv.public_listener = tcp::listen("127.0.0.1:0");
    assert(g_srv.public_listener > 0);
    inherited_listener = tcp::descriptor(g_srv.public_listener);
    var active = Generation {};
    var prior = Generation {};
    var staged = Generation {};
    var serial: u64 = 0;
    var request: u8[10] = [0;10];
    reply("listen",tcp::local_port(g_srv.public_listener));
    loop {
        // At most one candidate or draining predecessor alongside active.
        // Reap a predecessor even when the controller has gone idle.
        if prior.pid > 0 {
            var poll = linux::PollSet {};
            assert(linux::watch(poll,0,linux::READ) == 0);
            assert(linux::watch(poll,prior.fd,linux::READ) == 1);
            let n = linux::wait(poll,limit+3000);
            if n == linux::INTR { continue; }
            assert(n >= 0);
            if n == 0 || linux::ready(poll,1) != 0 { assert(reap(prior,1)); }
            if linux::ready(poll,0) == 0 { continue; }
        }
        if staged.pid > 0 && linux::wait_one(0,linux::READ,30000) == 0 {
            discard(staged);
            continue;
        }
        let size = linux::read(0,request);
        if size == linux::INTR { continue; }
        if size <= 0 { break; }
        let op = request[0];
        let id, _ok = binary::read_u64le(request,1);
        if size != 9 || id != serial {
            reply("invalid",active.pid);
            continue;
        }
        if op == 'Q' { break; }
        if op == 'S' && staged.pid < 0 {
            assert(serial < 9223372036854775807);
            serial += 1;
            assert(reap(prior,limit+3000));
            let pid, fd = linux::fork_worker();
            if pid < 0 { reply("failed",pid); continue; }
            if pid == 0 {
                if active.fd >= 0 { assert(linux::close(active.fd) == 0); }
                assert(linux::close(0) == 0);
                inherited_control = fd;
                serve_generation(fd);
                release_generation(fd);
                return;
            }
            staged = Generation { pid,fd,false };
            reply("stage",pid);
        } else if op == 'R' && staged.pid > 0 && !staged.ready {
            if command(staged.fd,20000) != 'R' {
                discard(staged);
                reply("failed",active.pid);
            } else {
                staged.ready = true;
                reply("ready",staged.pid);
            }
        } else if op == 'X' && staged.pid > 0 {
            discard(staged);
            reply("aborted",active.pid);
        } else if op == 'A' && staged.ready {
            // Wait for the new pool before quiescing accept in the old loop.
            if !signal_generation(staged.fd,"B") || command(staged.fd,5000) != 'B' {
                discard(staged);
                reply("failed",active.pid);
                continue;
            }
            if active.pid > 0 {
                assert(signal_generation(active.fd,"P") && command(active.fd,5000) == 'P');
            }
            if !signal_generation(staged.fd,"G") || command(staged.fd,5000) != 'G' {
                discard(staged);
                if active.pid > 0 { assert(signal_generation(active.fd,"G") && command(active.fd,5000) == 'G'); }
                reply("failed",active.pid);
                continue;
            }
            prior = active;
            active = staged;
            staged = Generation {};
            if prior.pid > 0 { assert(signal_generation(prior.fd,"D")); }
            reply("active",active.pid);
        } else if op == 'J' {
            assert(reap(prior,limit+3000));
            reply("joined",active.pid);
        } else { reply("invalid",active.pid); }
    }
    discard(staged);
    if active.pid > 0 { assert(signal_generation(active.fd,"D")); }
    assert(reap(prior,limit+3000));
    assert(reap(active,limit+3000));
    tcp::close(g_srv.public_listener);
    reply("stopped",0);
}
