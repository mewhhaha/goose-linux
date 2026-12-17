// Exercise read-through after the core has forked. Never lend its process a
// statement or let it validate a parent-local observer on its own.
fn next_result(fd: i64) -> ScriptResult {
    loop {
        assert(completion::descriptor() == fd);
        let msg, ok = qpoll<ScriptResult>();
        if ok {
            assert(msg.lane == 0 && msg.local_reads == 0 && msg.local_points == 0);
            return msg;
        }
        assert(linux::wait_one(fd,linux::READ,5000) == linux::READ);
    }
}

fn lookup(fd: i64, request: const u8[:]) {
    qlimit<Dispatch>(8);
    qlimit<Delivery>(8);
    let pid = thread_spawn(shard_owner,0);
    assert(pid >= 0);
    exercise_memory(fd);
    memory_callbacks(fd,request);
    var stale: i64 = 0;
    var version: i64 = -1;
    for i in 3 {
        let deadline = executor::deadline(if i == 1 { 500 } else { 10000 });
        assert(dd_scriptw_submit(0,3,request,0,deadline,true,StorageToken {}) == 0);
        let query = next_result(fd);
        assert(query.op == 1 && query.first == 2 && query.second == 5 && query.data[..] == "KVhello");
        let ticket = Ticket {2,0,i+1,i+2};
        if i == 1 {
            // Cancel after dispatch and reuse the same lane. Leave this
            // completion queued until the independent writer has committed.
            read_pair(ticket,query);
            while !executor::expired(deadline) { sleep_ms(5); }
            assert(dd_scriptw_submit(0,0,"", -3,deadline,true,StorageToken {}) == 0);
            let failed = next_result(fd);
            assert(failed.op == -1 && failed.data[..failed.first] == "ResourceLimit: Scriptw deadline exceeded");
            write_stdout("expired\n");
            continue;
        }
        if i == 2 {
            // Let the independent writer commit after suspension and before lookup.
            write_stdout("suspended\n");
            var line: u8[>..] = [];
            assert(read_line(line) && line[..] == "commit");
        }
        if i == 0 {
            let broken = Ticket {2,0,1,1};
            read_pair(broken,query,true);
            let failed = receive_storage(fd,broken,stale);
            assert(failed.result.token == -2 && failed.result.data.len == 0);
        }
        read_pair(ticket,query);
        let delivery = receive_storage(fd,ticket,stale);
        assert(delivery.result.token == 0 && delivery.version > version);
        version = delivery.version;
        var off: i64 = 0;
        var hit = SqlResult {};
        var miss = SqlResult {};
        assert(sql_batch_next(delivery.result.data,off,hit) && hit.row_count == 1 && hit.col_count == 1);
        assert(sql_batch_next(delivery.result.data,off,miss) && miss.row_count == 0);
        assert(off == delivery.result.data.len);
        let value = sql_cell_bytes(hit,0,0);
        assert(dd_scriptw_submit(0,0,value,0,deadline,true,StorageToken {}) == 0);
        let reply = next_result(fd);
        assert(reply.op == -2 || reply.op == 5);
        var body: u8[>..] = [];
        var headers: u8[>..] = [];
        var status: i64 = 0;
        assert(scriptw_response(reply.data[..reply.first],status,headers,body,false));
        assert(status == 200 && body[..] == value);
        write_stdout(body[..]);
        write_stdout("\n");
    }
    assert(stale == 1);
    let empty = SqlJob { db: 0, token: 0, write: false, batch: [], .. };
    assert(qput(Dispatch { Ticket {0,0,0,0},true,copy(empty) }));
    thread_wait(pid);
}

// Hold the actual atomic mutation at its commit suspension. Its deadline
// must retire the entity before another guest can read the same key.
fn memory_callbacks(fd: i64, request: const u8[:]) {
    var stale: i64 = 0;
    for i in 2 {
        let deadline = executor::deadline(if i == 0 { 1000 } else { 10000 });
        let ticket = Ticket {3,0,i+1,i+1};
        assert(dd_scriptw_submit(0,4+i,request,0,deadline,true,StorageToken {}) == 0);
        let point = next_result(fd);
        assert(point.op == 4 && point.first == 1 && point.second == 7);
        assert(point.data[..8] == "Mentity2");
        let cmd = point.data[8..];
        if i == 0 { assert(cmd == "ucount"); }
        else { assert(cmd == "pcount"); }
        memory_request(ticket,cmd);
        let snapshot = receive_storage(fd,ticket,stale);
        assert(snapshot.result.token == 0 && snapshot.result.memory.expected == 42);
        let token = StorageToken { expected: if i == 0 { -1 } else { snapshot.result.memory.expected }, .. };
        assert(dd_scriptw_submit(0,0,snapshot.result.data,0,deadline,true,token) == 0);
        let follow = next_result(fd);
        if i == 0 {
            assert(follow.op == 4 && follow.first == 1 && follow.second == 7 && follow.data[..9] == "Mentity2c");
            write_stdout(follow.data[9..]);
            write_stdout("\n");
            while !executor::expired(deadline) { sleep_ms(5); }
        } else { assert(follow.op == SCRIPTW_RELEASE_READ); }
        memory_request(ticket,"a");
        let release = receive_storage(fd,ticket,stale,true);
        assert(release.result.token == 0 && release.result.memory.expected == -1 && stale == 0);
        if i == 0 {
            assert(dd_scriptw_submit(0,0,"",-3,deadline,true,StorageToken {}) == 0);
            let expired = next_result(fd);
            assert(expired.op == -1 && expired.data[..expired.first] == "ResourceLimit: Scriptw deadline exceeded");
        } else {
            let reply = next_result(fd);
            assert(reply.op == -2 || reply.op == 5);
            var body: u8[>..] = [];
            var headers: u8[>..] = [];
            var status: i64 = 0;
            assert(scriptw_response(reply.data[..reply.first],status,headers,body,false));
            assert(status == 200 && body[..] == "42");
        }
    }
}
