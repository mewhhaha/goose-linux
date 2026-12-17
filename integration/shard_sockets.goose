
// The scheduler owns the only socket copies. Start every producer before
// listening, and keep connection handles distinct from local SQL IDs.
struct PointCredit { token: i64 }
var socket_mode = false;

fn socket_request(listener: i64, path: const u8[:], wire: u8[>..]&) -> i64 {
    assert(linux::wait_one(tcp::descriptor(listener),linux::READ,10000) == linux::READ);
    let handle = tcp::accept(listener);
    assert(handle > 0);
    var raw: u8[>..] = [];
    var buf: u8[1024] = [0;1024];
    var req = HttpRequest {};
    loop {
        assert(linux::wait_one(tcp::descriptor(handle),linux::READ,5000) == linux::READ);
        let n = tcp::read(handle,buf);
        assert(n > 0 && raw.len+n <= 4096);
        raw.append(buf[..n]);
        http_req_clear(req);
        let status = http_parse_request(raw[..],0,req);
        if status == 0 { continue; }
        assert(status == 1 && req.consumed == raw.len);
        break;
    }
    assert(req.path[..] == path && req.method[..] == "GET" && encoding_request(req).codec == 3);
    var url: u8[>..] = [];
    url.append("http://fixture.example.com");
    url.append(req.target);
    wire.clear();
    assert(scriptw_request(req,req.method[..],url[..],wire));
    return handle;
}

fn write_socket(handle: i64, data: const u8[:]) {
    var offset: i64 = 0;
    while offset < data.len {
        let n = tcp::write(handle,data[offset..]);
        assert(n >= 0);
        if n == 0 { assert(linux::wait_one(tcp::descriptor(handle),linux::WRITE,2000) == linux::WRITE); }
        offset += n;
    }
}

fn send_guest(fd: i64, lane: i64, handle: i64) {
    let reply = incoming(fd,lane);
    var status: i64 = 0;
    var fields: u8[>..] = [];
    var body: u8[>..] = [];
    assert((reply.op == -2 || reply.op == 5) && scriptw_response(reply.data[..reply.first],status,fields,body,false));
    assert(status == 200 && body.len > 0 && body.len <= 4096);
    var head: u8[>..] = [];
    http_write_chunked_head(status,"Content-Encoding: gzip\nVary: Accept-Encoding\n",false,head);
    write_socket(handle,head);
    var job = EncodeJob { slot: lane,conn: lane,handle: handle,codec: 3, .. };
    job.bytes.append(body);
    for part in 2 {
        assert(submit_encoding(job));
        let result = encoded(fd);
        assert(result.handle == handle && !result.failed && result.conn == lane && result.slot == job.slot);
        assert((result.encoder > 0) == (part == 0));
        write_socket(handle,result.wire[..]);
        job.bytes.clear();
        job.slot = ENCODE_END;
        job.encoder = result.encoder;
    }
    tcp::close(handle);
}

// Only the test controller can release the two SQL barriers. A read
// close is learned exclusively from poll and recv on the actual client.
fn await_decision(fd: i64, sockets: i64[:], stamps: const lanes::Stamp[:],
    writes: lanes::Inbox&, point: lanes::Inbox&, expected: const u8[:]) {
    var poll = tcp::PollSet {};
    var eof = [false;3];
    loop {
        tcp::reset(poll);
        tcp::watch(poll,tcp::handle(fd),false);
        tcp::watch(poll,tcp::handle(0),false);
        for handle,lane in sockets { if handle > 0 && !eof[lane] { tcp::watch(poll,handle,false); } }
        let count = tcp::wait(poll,25);
        assert(count >= 0);
        if count == 0 || clock_ns()-checked_at >= 25000000 {
            checked_at = clock_ns();
            let _,sent = qget<HealthTick>(1);
            assert(!sent);
        }
        if tcp::ready(poll,0) != 0 { assert(tcp::completion_fd() == fd); }
        for i in 2..poll.handles.len {
            if tcp::ready(poll,i) == 0 { continue; }
            let handle = poll.handles[i];
            var buf: u8[1] = [0];
            let n = tcp::read(handle,buf);
            if n == -1 { continue; }
            assert(n == 0 || n == -2);
            for current,lane in sockets {
                if current != handle { continue; }
                let stamp = stamps[lane];
                assert(stamp.lane == lane && g_fetch.jobs[lane].stream_handle == current);
                // FIN ends the request side only. Keep the reply lease.
                if n == 0 {
                    eof[lane] = true;
                    print("half-close");
                    break;
                }
                if lane == 2 {
                    assert(lanes::cancel(point,stamp) == lanes::Cancel.Draining);
                    assert(sql_memory_try_pin(point.db) == 0);
                } else {
                    assert(lanes::cancel(writes,stamp) == lanes::Cancel.Draining);
                    assert(sql_version(writes.db) < 0);
                }
                tcp::close(handle);
                sockets[lane] = -1;
                print(lane);
                break;
            }
        }
        if tcp::ready(poll,1) != 0 {
            var line: u8[>..] = [];
            assert(read_line(line) && line[..] == expected);
            return;
        }
    }
}

fn verified_read(fd: i64, listener: i64, box: lanes::Inbox&, retired: i64, obsolete: lanes::Stamp) {
    let db = box.db;
    let key = sqlite::Key { "fixture","KV","hello" };
    let prior = ddsql::Revision { 100,100,"previous","text" };
    let published = ddsql::Revision { 102,102,"last","text" };
    let observer = sql_observer(db);
    let version = sql_version(observer);
    let evidence = ddsql::reconcile(db,key,prior,published);
    assert(version > 0 && (evidence == ddsql::Evidence.Prior || evidence == ddsql::Evidence.Published));
    let found = if evidence == ddsql::Evidence.Prior { prior } else { published };
    print(found.floor);
    var wire: u8[>..] = [];
    let handle = socket_request(listener,"/read",wire);
    assert(handle != retired);
    let query = parked(fd,1,3,wire[..]);
    assert(query.op == 1 && query.data[..] == "KVhello");
    var p = SqlParams {};
    var data: u8[>..] = [];
    kv_params(p,"fixture",query.data[..query.first],query.data[query.first..]);
    sql_batch_add(data,LOOKUP,p);
    let stamp = lanes::reserve(box,1,false);
    let serial = stamp.serial;
    g_fetch.jobs[1].stream_handle = handle;
    assert(serial > 0 && lanes::claim(box,stamp,false) == db);
    assert(dd_db_submit(1,serial,0,data[..]) == 0);
    if retired > 0 {
        assert(obsolete.lane == 1 && obsolete.serial < serial);
        assert(lanes::cancel(box,obsolete) == lanes::Cancel.Stale);
        // A delayed duplicate can arrive before the new read completes.
        assert(qput(SqlDone { obsolete.serial,MemoryResult {},[65] }));
        assert(qput(SqlDone { -2-obsolete.serial,MemoryResult {},[66] }));
        dd_notify();
    }
    let wrong = lanes::Stamp { stamp.generation+1,serial,1 };
    assert(lanes::finish(box,wrong,true) == lanes::Delivery.Stale);
    let held = qget<Paused>();
    assert(held.token == serial && qput(Proceed { 0 }));
    var rows: u8[>..] = [];
    var m = MemoryResult {};
    var discarded: i64 = 0;
    loop {
        let token = completed(fd,rows,m);
        if token == serial { break; }
        assert(retired > 0 && (token == obsolete.serial || token == -2-obsolete.serial));
        discarded++;
    }
    assert(discarded == (if retired > 0 { 2 } else { 0 }));
    assert(lanes::finish(box,stamp,true) == lanes::Delivery.Reply && g_fetch.jobs[1].stream_handle == handle);
    assert(lanes::finish(box,stamp,true) == lanes::Delivery.Stale);
    var result = SqlResult {};
    var off: i64 = 0;
    assert(sql_batch_next(rows[..],off,result) && result.row_count == 1 && off == rows.len);
    let bytes = sql_cell_bytes(result,0,0);
    assert(bytes == found.value && sql_version(observer) == version);
    assert(dd_scriptw_submit(1,0,bytes,0,executor::deadline(10000),true,StorageToken {}) == 0);
    send_guest(fd,1,handle);
}

fn overlap(fd: i64, listener: i64, writes: lanes::Inbox&, point: lanes::Inbox&, obsolete: lanes::Stamp&) -> i64 {
    var sockets: i64[3] = [-1;3];
    var wire: u8[>..] = [];
    sockets[1] = socket_request(listener,"/first",wire);
    let first = parked(fd,1,4,wire[..]);
    sockets[0] = socket_request(listener,"/last",wire);
    let last = parked(fd,0,5,wire[..]);
    sockets[2] = socket_request(listener,"/point",wire);
    let retired = sockets[1];
    assert(first.op == 2 && last.op == 2);
    assert(dd_scriptw_submit(2,6,wire[..],0,executor::deadline(30000),true,StorageToken {}) == 0);
    let msg = incoming(fd,2);
    assert(msg.op == 4 && msg.data[..] == "M20pitem" && state_shard_index("fixture","M","20") == 1);
    let a = lanes::reserve(writes,1,true);
    let b = lanes::reserve(writes,0,true);
    let m = lanes::reserve(point,2,false,true);
    let group = [a,b];
    let stamps = [b,a,m];
    obsolete = a;
    for h,i in sockets { g_fetch.jobs[i].stream_handle = h; }
    assert(lanes::claim_batch(writes,group[..],true) == writes.db && lanes::claim(point,m,false) == point.db);
    assert(dispatch_writes(0,a.serial,100,false));
    assert(g_fetch.jobs[1].position == 0 && g_fetch.jobs[0].position == 1);
    var request = SqlJob { db: 2, token: m.serial, write: false, memory: true, name_len: 7,
        binding_len: msg.first, key_end: msg.first+msg.second, batch: [], .. };
    request.batch.append("fixture");
    request.batch.append(msg.data[..]);
    assert(qput(request));
    let one = qget<Paused>();
    let two = qget<Paused>();
    assert((one.token == a.serial && two.token == m.serial) || (one.token == m.serial && two.token == a.serial));
    assert(sql_memory_try_pin(point.db) == 0 && sql_version(writes.db) < 0);
    print("parallel");
    await_decision(fd,sockets[..],stamps[..],writes,point,"commit");
    assert(qput(Proceed { a.serial }));
    waiting(fd,-a.serial);
    print("published");
    await_decision(fd,sockets[..],stamps[..],writes,point,"drain");
    assert(qput(Proceed { -a.serial }) && qput(PointCredit { m.serial }));
    var replies = [lanes::Delivery.Stale;2];
    var rows: u8[>..] = [];
    var memory = MemoryResult {};
    var wrote = false;
    var read = false;
    for _ in 2 {
        let token = completed(fd,rows,memory);
        if token == a.serial {
            assert(!wrote && floor_value(rows[..]) == 102);
            wrote = true;
            assert(lanes::finish_batch(writes,group[..],true,replies[..]));
            assert(!lanes::finish_batch(writes,group[..],true,replies[..]));
            for stamp,i in group {
                let lane = stamp.lane;
                if sockets[lane] < 0 {
                    assert(replies[i] == lanes::Delivery.Discard);
                    script_evict(lane);
                } else {
                    assert(replies[i] == lanes::Delivery.Reply && g_fetch.jobs[lane].stream_handle == sockets[lane]);
                    assert(dd_scriptw_submit(lane,0,"",-4,executor::deadline(10000),true,StorageToken {}) == 0);
                    send_guest(fd,lane,sockets[lane]);
                }
            }
        } else {
            assert(!read && token == m.serial && memory.expected == 91 && rows[..] == "\"memory\"");
            read = true;
            assert(sql_memory_try_pin(point.db) == 0);
            if sockets[2] < 0 {
                assert(lanes::finish(point,m,true) == lanes::Delivery.Discard);
                script_evict(2);
            } else {
                assert(dd_scriptw_submit(2,0,rows[..],0,executor::deadline(10000),true,
                       StorageToken { expected: memory.expected, .. }) == 0);
                let release = take_result(fd,2);
                assert(release.op == SCRIPTW_RELEASE_READ);
                assert(lanes::finish(point,m,true) == lanes::Delivery.Reply && g_fetch.jobs[2].stream_handle == sockets[2]);
                send_guest(fd,2,sockets[2]);
            }
            assert(lanes::finish(point,m,true) == lanes::Delivery.Stale);
            assert(sql_memory_try_pin(point.db) == 1 && sql_memory_unpin(point.db) == 0);
        }
    }
    assert(wrote && read && lanes::idle(point) && lanes::idle(writes));
    return retired;
}

fn socket_test(fd: i64, mode: const u8[:]) {
    assert(mode == "overlap" || mode == "recover");
    socket_mode = true;
    var bindings: u8[>..] = [0];
    put_bytes_u32(bindings,"KV");
    prepare(3,"export default {async fetch(req,env) {return new Response(await env.KV.get('hello'));}}",bindings);
    prepare(4,"export default {async fetch(req,env) {await env.KV.put('hello','first');return new Response('success');}}",bindings);
    prepare(5,"export default {async fetch(req,env) {await env.KV.put('hello','last');return new Response('success');}}",bindings);
    var mem: u8[>..] = [1];
    put_bytes_u32(mem,"M");
    prepare(6,"export default {async fetch(req,env) {const v=await env.M.get('20').read(tx=>tx.get('item'));return new Response(v);}}",mem);
    prepare(7,"export default {fetch(){return new Response('warm');}}");
    for _ in SCRIPTW_SLOTS {
        g_fetch.jobs.push(FetchJob {});
        let _slot = pool_alloc_slot(g_pending,256);
    }
    assert(ddsql::pool.len == 0);
    start_local_sql_pool();
    start_pool();
    var warm: u8[>..] = [];
    var req = HttpRequest {};
    assert(scriptw_request(req,"GET","http://fixture.example.com/",warm));
    assert(dd_scriptw_submit(0,7,warm[..],0,executor::deadline(10000),true,StorageToken {}) == 0);
    let ready = incoming(fd,0);
    assert(ready.op == -2 || ready.op == 5);
    let listener = tcp::listen("127.0.0.1:0");
    assert(listener > 0 && db_threads.len == 4 && core_threads[0] >= 0);
    var writes = lanes::Inbox {};
    var point = lanes::Inbox {};
    ddsql::allow_writes = mode == "overlap";
    let db = dd_db_open("shard-00.db");
    ddsql::allow_writes = false;
    let other = dd_db_open("shard-01.db");
    let generation = if mode == "overlap" { 1 } else { 2 };
    assert(lanes::attach(writes,db,generation) && lanes::attach(point,other,generation));
    assert(sql_observer(db) > 0 && sql_observer(other) > 0);
    print(tcp::local_port(listener));
    var retired: i64 = -1;
    var obsolete = lanes::Stamp {};
    if mode == "overlap" { retired = overlap(fd,listener,writes,point,obsolete); }
    verified_read(fd,listener,writes,retired,obsolete);
    tcp::close(listener);
    assert(lanes::detach(writes) && lanes::detach(point));
    dd_db_close(db);
    dd_db_close(other);
    db_drain_workers();
    stop_pool();
    script_shutdown();
    assert(completion::shutdown() == 0);
    print("joined");
}

// The pinned command trace supplies the mutation bytes. These sockets
// are the delivery leases on lanes zero and two, never SQL worker fds.
fn mutation_peers() -> i64[2] {
    let listener = tcp::listen("127.0.0.1:0");
    assert(listener > 0);
    print(tcp::local_port(listener));
    var wire: u8[>..] = [];
    var clients = [-1;2];
    clients[0] = socket_request(listener,"/group/0",wire);
    clients[1] = socket_request(listener,"/group/2",wire);
    tcp::close(listener);
    g_fetch.jobs[0].stream_handle = clients[0];
    g_fetch.jobs[2].stream_handle = clients[1];
    return clients;
}

fn retire_group_peer(handle: i64, box: lanes::Inbox&, stamp: lanes::Stamp) {
    assert(handle > 0 && g_fetch.jobs[stamp.lane].stream_handle == handle);
    assert(linux::wait_one(tcp::descriptor(handle),linux::READ,10000) > 0);
    var byte: u8[1] = [0];
    assert(tcp::read(handle,byte) == -2);
    assert(lanes::cancel(box,stamp) == lanes::Cancel.Draining);
    tcp::close(handle);
    print(stamp.lane);
}
