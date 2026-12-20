import std;
import math;
import os;
import binary;
import linux.fd;
import linux.file;
import linux.lock;
import linux.shared;
import linux.tcp;
import linux.poll;

struct PingMsg {
    seq: i64,
    payload: u8[56] = [0; 56],
}
struct PongMsg {
    seq: i64,
    payload: u8[56] = [0; 56],
}

thread_fn echo_worker() {
    loop {
        let m = qget<PingMsg>();
        if m.seq < 0 { return; }
        assert(qput(PongMsg { seq: m.seq, payload: m.payload }));
    }
}

thread_fn quick_worker(seq: i64) {
    assert(qput(PongMsg { seq: seq, .. }));
}

thread_fn parked_sibling() {
    let _ = qget<PingMsg>();
}

fn emit_result(name: const u8[:], ns: i64, check: u64) {
    var line: u8[>..] = [];
    line.append(name);
    line.push('\t');
    format_int(line, ns);
    line.push('\t');
    format_uint(line, check);
    line.push('\n');
    write_stdout(line);
}

fn bench_fma64() {
    var a: f64 = 1.0000001;
    var b: f64 = 0.9999999;
    var c: f64 = 0.123456789;
    let t0 = clock_ns();
    for i in 2000000 {
        c = mul_add(a, b, c);
        if c > 1000.0 { c -= 1000.0; }
    }
    let dt = clock_ns() - t0;
    emit_result("fma64_2m", dt, binary::bits_of_f64(c));
}

fn bench_fma32() {
    var a: f32 = 1.0001;
    var b: f32 = 0.9999;
    var c: f32 = 0.12345;
    let t0 = clock_ns();
    for i in 2000000 {
        c = mul_add(a, b, c);
        if c > 1000.0 { c -= 1000.0; }
    }
    let dt = clock_ns() - t0;
    emit_result("fma32_2m", dt, binary::bits_of_f32(c) as u64);
}

fn bench_files() {
    var dir = linux::Directory {};
    assert(linux::directory(".", dir) == 0);
    var f = linux::File {};
    assert(linux::open_file(dir, "bench.dat", f) == 0);

    var page: u8[4096] = [0; 4096];
    var sum: u64 = 0;
    let t0 = clock_ns();
    for i in 20000 {
        let off = ((i * 131) & 1023) * 4096;
        let n, rc = linux::read_at(f, off, page);
        assert(rc == 0 && n == 4096);
        sum += page[0] as u64 + page[4095] as u64;
    }
    emit_result("pread4k_20k", clock_ns() - t0, sum);

    var big: u8[>..] = [];
    big.resize(8388608, 0);
    var bsum: u64 = 0;
    let t1 = clock_ns();
    for i in 20 {
        let n, rc = linux::read_at(f, 0, big);
        assert(rc == 0 && n == 8388608);
        bsum += big[0] as u64 + big[8388607] as u64;
    }
    emit_result("pread8m_20", clock_ns() - t1, bsum);

    let t2 = clock_ns();
    for i in 20000 {
        let off = ((i * 131) & 1023) * 4096;
        page[0] = (i & 255) as! u8;
        let n, rc = linux::write_at(f, off, page);
        assert(rc == 0 && n == 4096);
    }
    emit_result("pwrite4k_20k", clock_ns() - t2, 20000);

    let t3 = clock_ns();
    for i in 50000 {
        assert(linux::lock_shared(f, 123, 1) == 0);
        assert(linux::unlock(f, 123, 1) == 0);
    }
    emit_result("ofd_lock_50k", clock_ns() - t3, 50000);

    assert(linux::close(f) == 0);

    var shm = linux::File {};
    assert(linux::open_file(dir, "bench.shm", shm) == 0);
    var reg = linux::Region {};
    assert(linux::map_shared(shm, 0, 32768, true, reg) == 0);

    var lsum: u64 = 0;
    let t4 = clock_ns();
    for i in 500000 {
        let v = linux::load_acquire(reg, (i & 15) * 4);
        assert(v >= 0);
        lsum += v as u64;
    }
    emit_result("shm_load_500k", clock_ns() - t4, lsum);

    let t5 = clock_ns();
    for i in 500000 {
        assert(linux::store_release(reg, (i & 15) * 4, i as! u32) == 0);
    }
    emit_result("shm_store_500k", clock_ns() - t5, 500000);

    var hdr: u8[96] = [0; 96];
    var hsum: u64 = 0;
    let t6 = clock_ns();
    for i in 200000 {
        assert(linux::read_region(reg, 0, hdr) == 0);
        hsum += hdr[0] as u64 + hdr[95] as u64;
    }
    emit_result("shm_copy96_200k", clock_ns() - t6, hsum);

    var chunk: u8[4096] = [0; 4096];
    var csum: u64 = 0;
    let t7 = clock_ns();
    for i in 100000 {
        assert(linux::read_region(reg, (i & 7) * 4096, chunk) == 0);
        csum += chunk[0] as u64 + chunk[4095] as u64;
    }
    emit_result("shm_copy4k_100k", clock_ns() - t7, csum);

    assert(linux::unmap(reg) == 0);
    assert(linux::close(shm) == 0);
    assert(linux::close(dir) == 0);
}

fn bench_tcp_poll() {
    let loopback: u8[4] = [127, 0, 0, 1];
    let srv = linux::listen(loopback, 0, 16);
    assert(srv >= 0);
    let port = linux::local_port(srv);
    assert(port > 0);
    let cli = linux::start_connect(loopback, port);
    assert(cli >= 0);
    let _ = linux::wait_one(srv, linux::READ, 1000);
    let peer = linux::accept(srv);
    assert(peer >= 0);
    let _ = linux::wait_one(cli, linux::WRITE, 1000);
    assert(linux::socket_error(cli) == 0);

    var psum: u64 = 0;
    let t0 = clock_ns();
    for i in 100000 {
        let r = linux::wait_one(cli, linux::READ, 0);
        assert(r >= 0);
        psum += r as u64;
    }
    emit_result("poll_one_100k", clock_ns() - t0, psum);

    var msg: u8[64] = [42; 64];
    var rbuf: u8[64] = [0; 64];
    var tsum: u64 = 0;
    let t1 = clock_ns();
    for i in 5000 {
        msg[0] = (i & 255) as! u8;
        assert(linux::write(cli, msg) == 64);
        var got: i64 = 0;
        while got < 64 {
            let n = linux::read(peer, rbuf[got..]);
            if n == linux::AGAIN { let _ = linux::wait_one(peer, linux::READ, 1000); continue; }
            assert(n > 0);
            got += n;
        }
        assert(linux::write(peer, rbuf) == 64);
        got = 0;
        while got < 64 {
            let n = linux::read(cli, rbuf[got..]);
            if n == linux::AGAIN { let _ = linux::wait_one(cli, linux::READ, 1000); continue; }
            assert(n > 0);
            got += n;
        }
        tsum += rbuf[0] as u64;
    }
    emit_result("tcp_ping64_5k", clock_ns() - t1, tsum);

    var big_tx: u8[>..] = [];
    big_tx.resize(65536, 7);
    var big_rx: u8[>..] = [];
    big_rx.resize(65536, 0);
    var bsum: u64 = 0;
    let t2 = clock_ns();
    for i in 1000 {
        big_tx[0] = (i & 255) as! u8;
        var sent: i64 = 0;
        var got: i64 = 0;
        while got < 65536 {
            if sent < 65536 {
                let n = linux::write(cli, big_tx[sent..]);
                if n > 0 { sent += n; }
            }
            let r = linux::read(peer, big_rx[got..]);
            if r > 0 { got += r; }
            else if r == linux::AGAIN && sent == 65536 { let _ = linux::wait_one(peer, linux::READ, 1000); }
        }
        bsum += big_rx[0] as u64 + big_rx[65535] as u64;
    }
    emit_result("tcp_64k_1k", clock_ns() - t2, bsum);

    let _ = linux::close(cli);
    let _ = linux::close(peer);
    let _ = linux::close(srv);
}

fn bench_queue() {
    let w = thread_spawn(echo_worker);
    var m = PingMsg { seq: 0, .. };
    var sum: u64 = 0;
    let t0 = clock_ns();
    for i in 20000 {
        m.seq = i;
        assert(qput(m));
        let r = qget<PongMsg>();
        assert(r.seq == i);
        sum += r.seq as u64;
    }
    emit_result("queue_ipc_20k", clock_ns() - t0, sum);
    assert(qput(PingMsg { seq: -1, .. }));
    thread_wait(w);

    let sibling = thread_spawn(parked_sibling);
    var jsum: u64 = 0;
    let t1 = clock_ns();
    for i in 20 {
        let id = thread_spawn(quick_worker, i);
        let r = qget<PongMsg>();
        assert(r.seq == i);
        thread_wait(id);
        jsum += r.seq as u64;
    }
    emit_result("worker_join_20", clock_ns() - t1, jsum);
    assert(qput(PingMsg { seq: -1, .. }));
    thread_wait(sibling);
}

fn main() {
    bench_fma64();
    bench_fma32();
    bench_files();
    bench_tcp_poll();
    bench_queue();
}
