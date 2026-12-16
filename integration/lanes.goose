// Opt-in entry for the pinned DD Scriptw queue contract. The harness
// injects DD's records, routing, publication and lane shutdown verbatim.
import std;
import os;
import linux.fd;
import linux.poll;
import linux.wakeup;
import runtime.executor;

// DD_TYPES

var wake: i64 = -1;
fn dd_notify() { assert(linux::notify(wake) == 0); }

thread_fn echo_lane(lane: i64) {
    loop {
        var task = script_receive(lane);
        if task.key == SCRIPTW_EVICT { task = script_receive(lane); }
        if task.key <= 0 { return; }
        assert(task.lane == lane);
        if lane != SYNC_LANE { executor::acquire(); }
        // Expired before dispatch. Return a cancellation result without
        // publishing the body. Never interrupt a storage operation here.
        if executor::expired(task.deadline) {
            script_publish(lane,-1,0,0,task.token,"","","");
        } else {
            script_publish(lane,task.key,1,0,task.token,"msg",task.data,"end");
        }
        if lane != SYNC_LANE { executor::release(); }
    }
}

fn shutdown() {
    // DD_JOIN
}

fn main() {
    wake = linux::wakeup();
    assert(wake >= 0);
    executor::init(1);
    qlimit<ScriptResult>(2);
    qlimit<SyncResult>(1);
    for lane in [0,1,8] {
        script_threads[lane] = thread_spawn(echo_lane,lane);
    }
    for i in 96 {
        let key = i+1;
        executor::acquire();
        for lane in [0,1,8] {
            if i%4 == 0 {
                let evict = ScriptTask { lane: lane, key: SCRIPTW_EVICT, .. };
                script_send(lane,evict);
            }
            var msg = ScriptTask { lane: lane, key: key, .. };
            msg.token.version = i;
            if lane == 1 && i%3 == 0 { msg.deadline = executor::deadline(1); }
            msg.data.resize(4096,(lane+65) as u8);
            script_send(lane,msg);
            msg.data[0] = 0;
        }
        let reply, got = qget<SyncResult>(2000);
        assert(got && reply.message.lane == 8 && reply.message.op == key);
        assert(reply.message.data.len == 4102 && reply.message.data[3] == 73);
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
                assert((seen&bit) == 0 && item.transfer.version == i);
                seen |= bit;
                if item.lane == 1 && i%3 == 0 {
                    assert(item.op == -1 && item.data.len == 0);
                } else {
                    assert(item.op == key && item.first == 3 && item.second == 4096);
                    assert(item.data.len == 4102 && item.data[..3] == "msg" && item.data[4099..] == "end");
                    for byte in item.data[3..4099] { assert(byte == 65+item.lane); }
                }
            }
        }
    }
    shutdown();
    assert(linux::close(wake) == 0);
    write_stdout("288 replies, 32 expired, 3 joins\n");
}
