import linux.fd;
import linux.poll;
import linux.wakeup;
// DD_SCRIPTW

var wake: i64 = -1;
fn dd_notify() { assert(linux::notify(wake) == 0); }

fn post(lane: i64, key: i64, seq: i64, deadline: i64) {
    var data: u8[>..] = [];
    data.resize(4096,(lane+65) as u8);
    data[0] = seq as u8;
    assert(dd_scriptw_submit(lane,key,data,0,deadline,false,StorageToken {}) == 0);
    data[0] = 255;
}

fn check_sum(item: const ScriptResult&, seq: i64) {
    assert(item.op == (if item.lane == SYNC_LANE { -2 } else { 5 }));
    assert(item.first == 4 && item.data.len == 4);
    assert(binary::u32le(item.data,0) == 4095*(item.lane+65)+seq);
}

fn main() {
    wake = linux::wakeup();
    assert(wake >= 0);
    executor::init(1);
    qlimit<ScriptResult>(2);
    qlimit<SyncResult>(1);
    var err: u8[>..] = [];
    // DD_GUESTS
    let supervised = arg_count() > 1;
    for i in 96 {
        executor::acquire();
        for lane in [0,1,8] {
            if i%4 == 0 { script_evict(lane); }
            let deadline = if lane == 1 && i%3 == 0 { executor::deadline(1) } else { 0 };
            post(lane,1,i,deadline);
        }
        let reply, got = qget<SyncResult>(2000);
        assert(got && reply.message.lane == 8);
        check_sum(reply.message,i);
        if i%3 == 0 { sleep_ms(4); }
        let _, early = qpoll<ScriptResult>();
        assert(!early);
        executor::release();
        var seen: i64 = 0;
        while seen != 3 {
            assert(linux::wait_one(wake,linux::READ,2000) == linux::READ);
            assert(linux::drain(wake) == 0);
            loop {
                let item, ok = qpoll<ScriptResult>();
                if !ok { break; }
                assert(item.lane == 0 || item.lane == 1);
                let bit = 1<<item.lane;
                assert((seen&bit) == 0);
                seen |= bit;
                if item.lane == 1 && i%3 == 0 {
                    assert(item.op == -1 && find(item.data[..],"deadline exceeded") >= 0);
                } else { check_sum(item,i); }
            }
        }
        if supervised && (i == 31 || i == 95) {
            write_stdout("settled\n");
            var cmd: u8[>..] = [];
            assert(read_line(cmd));
            if cmd[..] == "lost" {
                let _ = qget<ScriptResult>();
                exit(9);
            }
        }
    }
    for key in [2,3] {
        post(0,key,1,executor::deadline(25));
        let fail, ok = qget<ScriptResult>(2000);
        assert(ok && fail.lane == 0 && fail.op == -1);
        assert(fail.first == fail.data.len);
        write_stdout(fail.data);
        write_stdout("\n");
        post(0,1,99,0);
        let next = qget<ScriptResult>();
        check_sum(next,99);
    }
    script_shutdown();
    assert(linux::close(wake) == 0);
    write_stdout("288 replies, 32 expired, 2 recoveries, 3 joins\n");
}
