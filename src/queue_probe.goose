import std;
import os;

struct Message {
    id: i64,
    payload: u8[>..] = [],
}
struct Reply { id: i64 }
var tag: i64 = 0;

thread_fn receive(seq: i64) {
    assert(tag == seq+1); tag = -9;
    assert(qput(Reply { seq }));
    let item = qget<Message>();
    assert(item.id == seq && item.payload.len == 60000 && item.payload[59999] == 65);
    assert(qput(Reply { item.id+1 }));
}

thread_fn failed() { sleep_ms(15); assert(false); }
thread_fn parked() { let _ = qget<Message>(); }

thread_fn drain() {
    loop {
        let m = qget<Message>();
        if m.id < 0 { return; }
        assert(m.payload.len == 60000 && m.payload[30000] == (m.id as! u8));
        assert(qput(Reply { m.id }));
    }
}

fn pressure() {
    qlimit<Message>(1);
    let worker = thread_spawn(drain);
    var msg = Message { id: 0, .. };
    msg.payload.resize(60000,0);
    for i in 2112 {
        msg.id = i;
        msg.payload[30000] = i as! u8;
        assert(qput(msg));
        let r = qget<Reply>();
        assert(r.id == i);
        if i == 63 || i == 2111 {
            write_stdout("parked\n");
            var line: u8[>..] = [];
            assert(read_line(line));
            if line[..] == "lost" { let _ = qget<Reply>(); exit(9); }
        }
    }
    assert(qput(Message { id: -1, .. }));
    thread_wait(worker);
    write_stdout("joined\n");
    var done: u8[>..] = [];
    assert(read_line(done));
}

fn main() {
    if arg_count() == 4 { pressure(); return; }
    if arg_count() > 1 {
        let id = thread_spawn(parked);
        let _broken = thread_spawn(failed);
        if arg_count() == 2 { thread_wait(id); }
        else { let _ = qget<Message>(); }
        exit(9);
    }
    qlimit<Message>(2);
    let _, missing = qpoll<Message>();
    assert(!missing);
    let start = clock_ns();
    let _, ready = qget<Message>(15);
    assert(!ready && clock_ns()-start >= 14000000);
    assert(qput(Message { id: 1, .. }));
    assert(qput(Message { id: 2, .. }));
    assert(!qput(Message { id: 3, .. }));
    let one, ok = qpoll<Message>();
    assert(ok && one.id == 1);
    let two = qget<Message>();
    assert(two.id == 2);
    // More rounds than worker slots. Every join must free its slot.
    for i in 40 {
        tag = i+1;
        let id = thread_spawn(receive,i);
        tag = -7;
        let first, got = qget<Reply>(2000);
        assert(got && first.id == i);
        if i == 0 { sleep_ms(25); }
        var item = Message { id: i, .. };
        item.payload.resize(60000,65);
        assert(qput(item));
        item.payload[59999] = 0;
        let result = qget<Reply>();
        assert(result.id == i+1);
        thread_wait(id);
        assert(tag == -7);
    }
    write_stdout("received\n");
}
