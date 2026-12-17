// Exercise read-through after the core has forked. Never lend its process a
// statement or let it validate a parent-local observer on its own.
fn next_result(fd: i64) -> ScriptResult {
    assert(linux::wait_one(fd,linux::READ,5000) == linux::READ);
    assert(tcp::completion_fd() == fd);
    let msg, ok = qpoll<ScriptResult>();
    assert(ok && msg.lane == 0 && msg.local_reads == 0 && msg.local_points == 0);
    return msg;
}

fn lookup(fd: i64, request: const u8[:]) {
    let db = dd_db_open("shard.db");
    assert(db > 0);
    let observer = sql_observer(db);
    assert(observer > 0);
    var version: i64 = -1;
    for i in 3 {
        let deadline = executor::deadline(if i == 1 { 500 } else { 10000 });
        assert(dd_scriptw_submit(0,3,request,0,deadline,true,StorageToken {}) == 0);
        let query = next_result(fd);
        assert(query.op == 1 && query.first == 2 && query.second == 5 && query.data[..] == "KVhello");
        if i == 1 {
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
        let current = sql_version(observer);
        assert(current >= 0 && (i == 0 || current > version));
        version = current;
        var p = SqlParams {};
        kv_params(p,"fixture",query.data[..query.first],query.data[query.first..]);
        var result: u8[>..] = [];
        assert(dd_db_query(db,LOOKUP,sqlp_finish(p),result) == 1);
        assert(result.len >= 13 && get_u32_le(result,0) == 1 && get_u32_le(result,4) == 1);
        assert(result[8] == 4 && get_u32_le(result,9) == result.len-13);
        let token = StorageToken { observer: observer, version: current, .. };
        assert(dd_scriptw_submit(0,0,result[13..],0,deadline,true,token) == 0);
        let reply = next_result(fd);
        assert(reply.op == -2 || reply.op == 5);
        var body: u8[>..] = [];
        var headers: u8[>..] = [];
        var status: i64 = 0;
        assert(scriptw_response(reply.data[..reply.first],status,headers,body,false));
        assert(status == 200 && body[..] == result[13..]);
        write_stdout(body[..]);
        write_stdout("\n");
    }
    dd_db_close(db);
    assert(sql_version(observer) < 0);
}
