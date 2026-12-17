// Single-shard read service for the registered DD selector. The scheduler
// copies a bounded SqlJob with no DB ID. Only this process owns the registry.
import guest.dd_storage;
import guest.dd_crypto;
import guest.notify;

struct Ticket { generation: i64, lane: i64, stream: i64, sequence: i64 }
struct Dispatch { ticket: Ticket, stop: bool = false, job: SqlJob }
struct Delivery { ticket: Ticket, version: i64, abort: bool, result: SqlDone }

fn same_ticket(a: Ticket, b: Ticket) -> bool {
    a.generation == b.generation && a.lane == b.lane && a.stream == b.stream && a.sequence == b.sequence
}

fn admissible_point(job: const SqlJob&) -> bool {
    let data = job.batch[..];
    if job.expected != -1 || job.name_len < 1 || job.name_len >= data.len ||
        job.binding_len < 1 || job.key_end <= job.binding_len || job.key_end >= data.len-job.name_len { return false; }
    let args = data[job.name_len..];
    if state_shard_index(data[..job.name_len],args[..job.binding_len],args[job.binding_len..job.key_end]) != job.token { return false; }
    let op = args[job.key_end..];
    return op == "a" || op[0] == 'u' || op[0] == 'p';
}

fn shard_send(ticket: Ticket, job: const SqlJob&) -> bool {
    if job.db != 0 || job.token != 0 || job.write || job.group_count != 0 ||
        job.batch.len > 49152 || ticket.sequence <= 0 { return false; }
    if job.memory && !admissible_point(job) { return false; }
    return qput(Dispatch { ticket: ticket, job: copy(job), .. });
}

thread_fn shard_owner(shard: i64) {
    assert(shard == 0);
    let db = dd_db_open("shard.db");
    assert(db > 0);
    let observer = sql_observer(db);
    assert(observer > 0);
    var active = false;
    var pinned = false;
    var lease = Ticket {0,0,0,0};
    var expected: i64 = -1;
    var entity: u8[>..] = [];
    var name_len: i64 = 0;
    var binding_len: i64 = 0;
    loop {
        let packet = qget<Dispatch>();
        if packet.stop { break; }
        var job = copy(packet.job);
        assert(job.db == 0 && job.token == shard && !job.write && job.group_count == 0);
        job.db = db;
        let ticket = packet.ticket;
        var abort = false;
        var admit = !active;
        if job.memory {
            // Admit only the point-read/update and abort subset. The
            // expected revision is retained locally until lease release.
            let offset = job.name_len+job.key_end;
            assert(admissible_point(job));
            let op = job.batch[offset..];
            abort = op == "a";
            if abort {
                admit = active && same_ticket(lease,ticket) && name_len == job.name_len &&
                    binding_len == job.binding_len && entity[..] == job.batch[..offset];
                job.expected = expected;
            } else {
                if admit {
                    name_len = job.name_len;
                    binding_len = job.binding_len;
                    entity.clear();
                    entity.append(job.batch[..offset]);
                    pinned = op[0] == 'p';
                    if pinned {
                        assert(sql_memory_try_pin(db) == 1 && sql_memory_pinned(db) == 1);
                    } else { sql_memory_pending(db,1); }
                    assert(sql_memory_try_pin(db) == 0);
                }
            }
        }
        if !admit {
            assert(qput(Delivery { ticket, -1, abort, SqlDone { -2-job.token,MemoryResult {},[] } }));
            dd_notify();
            continue;
        }
        let version = sql_version(observer);
        assert(version >= 0);
        // Insert the pinned DD sql_worker execution block here.
        if rows.len > 49152 { rows.clear(); ok = false; memory = MemoryResult {}; }
        if job.memory {
            if ok && !abort {
                lease = ticket;
                active = true;
                expected = memory.expected;
                assert(expected >= 0);
            } else {
                // Transfer the pin to the scheduler before returning it.
                // A new reader must be excluded until cancellation retires.
                if pinned {
                    sql_memory_pending(db,1);
                    assert(sql_memory_unpin(db) == 1);
                    pinned = false;
                }
                assert(sql_memory_pinned(db) == 0 && sql_memory_try_pin(db) == 0);
                sql_memory_pending(db,-1);
                assert(sql_memory_try_pin(db) == 1 && sql_memory_unpin(db) == 0);
                active = false;
                expected = -1;
            }
        }
        let code = if ok { job.token } else { -2-job.token };
        assert(qput(Delivery { ticket, version, abort, SqlDone { code,memory,copy(rows) } }));
        dd_notify();
    }
    assert(!active && !pinned && sql_memory_try_pin(db) == 1);
    assert(sql_memory_unpin(db) == 0);
    dd_db_close(db);
    assert(sql_version(observer) < 0);
}

fn receive_storage(fd: i64, current: Ticket, stale: i64&, abort: bool = false) -> Delivery {
    loop {
        assert(completion::descriptor() == fd);
        let done, ok = qpoll<Delivery>();
        if ok {
            if same_ticket(done.ticket,current) && done.abort == abort { return done; }
            stale += 1;
        } else { assert(linux::wait_one(fd,linux::READ,5000) == linux::READ); }
    }
}

fn memory_request(ticket: Ticket, command: const u8[:]) {
    var job = SqlJob { db: 0, token: 0, write: false, memory: true,
        name_len: 7, binding_len: 1, key_end: 8, batch: [], .. };
    job.batch.append("fixtureMentity2");
    job.batch.append(command);
    assert(shard_send(ticket,job));
}

fn exercise_memory(fd: i64) {
    assert(state_shard_index("fixture","M","entity2") == 0);
    var stale: i64 = 0;
    for i in 16 {
        let ticket = Ticket {1,0,i+1,i+1};
        if i%2 == 0 { memory_request(ticket,"uitem"); }
        else { memory_request(ticket,"pitem"); }
        let snapshot = receive_storage(fd,ticket,stale);
        assert(snapshot.result.token == 0 && snapshot.result.memory.expected == 42);
        if i%2 == 0 {
            assert(snapshot.result.data[..] == "{\"partial\":true,\"items\":[{\"k\":\"item\",\"v\":\"record\"}]}");
        } else { assert(snapshot.result.data[..] == "record"); }
        // Neither a different generation, lane, stream nor sequence
        // can abort a live lease or acquire the blocked slot.
        for k in 4 {
            var other = ticket;
            if k == 0 { other.generation += 1; }
            if k == 1 { other.lane += 1; }
            if k == 2 { other.stream += 1; }
            if k == 3 { other.sequence += 1; }
            memory_request(other,"a");
            let denied = receive_storage(fd,other,stale,true);
            assert(denied.result.token == -2 && denied.result.data.len == 0);
        }
        let blocked = Ticket {1,1,i+1,i+1};
        memory_request(blocked,"pitem");
        let busy = receive_storage(fd,blocked,stale);
        assert(busy.result.token == -2 && busy.result.data.len == 0);
        memory_request(ticket,"a");
        let release = receive_storage(fd,ticket,stale,true);
        assert(release.result.token == 0 && release.result.memory.expected == -1 && release.result.data.len == 0);
        memory_request(ticket,"a");
        let duplicate = receive_storage(fd,ticket,stale,true);
        assert(duplicate.result.token == -2);
    }
    assert(stale == 0);
    // A disconnect can enqueue abort before the scheduler consumes the
    // point reply. Only the terminal acknowledgement may retire the ticket.
    for i in 2 {
        let ticket = Ticket {1,0,17+i,17+i};
        if i == 0 { memory_request(ticket,"pitem"); }
        else { memory_request(ticket,"uitem"); }
        memory_request(ticket,"a");
        let done = receive_storage(fd,ticket,stale,true);
        assert(done.result.token == 0 && done.result.memory.expected == -1 && stale == i+1);
    }
    let invalid = Ticket {1,0,19,19};
    var rejected = SqlJob { db: 0, token: 0, write: false, memory: true,
        name_len: 7, binding_len: 1, key_end: 8, batch: [], .. };
    rejected.batch.append("fixtureMentity2c");
    assert(!shard_send(invalid,rejected));
    rejected.memory = false;
    rejected.db = 1;
    assert(!shard_send(invalid,rejected));
    rejected.db = 0;
    rejected.write = true;
    assert(!shard_send(invalid,rejected));
    rejected.write = false;
    rejected.batch.resize(49153,0);
    assert(!shard_send(invalid,rejected));
}

fn read_pair(ticket: Ticket, query: const ScriptResult&, malformed: bool = false) {
    var job = SqlJob { db: 0, token: 0, write: false, batch: [], .. };
    var params = SqlParams {};
    let binding = query.data[..query.first];
    let key = query.data[query.first..];
    assert(state_shard_index("fixture",binding,key) == 0 && state_shard_index("fixture",binding,"miss52") == 0);
    kv_params(params,"fixture",binding,key);
    sql_batch_add(job.batch,LOOKUP,params);
    if malformed { job.batch.push(1); }
    else {
        kv_params(params,"fixture",binding,"miss52");
        sql_batch_add(job.batch,LOOKUP,params);
    }
    assert(shard_send(ticket,job));
}
