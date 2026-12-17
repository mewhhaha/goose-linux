// A single outstanding record per kernel queue. The DD loop retains the
// route, a clean supervisor retains evidence, and only the dispatcher
// touches a mutable connection. No Goose queue lock crosses these roles.
import platform.tcp;
const SQL_LIMIT: i64 = 65536;
struct SqlChannel {
    pid: i64 = 0, fd: i64 = -1, shard: i64 = -1, serial: i64 = 0,
}
var sql_channels: SqlChannel[4] = [SqlChannel {};4];

// The loop keeps the exact intent until accepting a fenced reply.
// Standbys fork before any database or listener. Never fork an executor
// from the running event loop with borrowed locks or guest state.
struct Intent { bytes: u8[..65536] = [] }
var sql_intents: Intent[4] = [Intent {};4];
var reserves: SqlChannel[2] = [SqlChannel {};2];
var remaining_reserves: i64 = 0;

fn promote(i: i64) {
    let dead = sql_channels[i];
    assert(linux::join(dead.pid) >= 0);
    tcp::forget_socket(dead.fd);
    assert(linux::close(dead.fd) == 0);
    // Normal (non-clone) children here are exclusively adopted orphans.
    // Do not reopen a shard until no adopted writer can still publish.
    var tries = 0;
    loop {
        let pid = linux::reap_adopted();
        if pid == -10 { break; }
        if pid > 0 || pid == linux::INTR { continue; }
        assert(pid == 0 && tries < 1000);
        tries++;
        var pause = linux::PollSet {};
        let _ = linux::wait(pause,1);
    }
    sql_channels[i].pid = 0;
    sql_channels[i].fd = -1;
    while remaining_reserves > 0 {
        remaining_reserves--;
        let next = reserves[remaining_reserves];
        reserves[remaining_reserves] = SqlChannel {};
        if activate(i,next) { break; }
    }
}

// Never forward an uncertain write. Only a standby's first record
// carries recovery evidence. It is consumed before any dispatcher starts.
fn activate(i: i64, next: SqlChannel) -> bool {
    if sql_channels[i].shard < 0 {
        if linux::write(next.fd,"a") != 1 { discard_cold(next); return false; }
    } else {
        assert(sql_intents[i].bytes.len >= 88);
        if linux::write(next.fd,sql_intents[i].bytes[..]) != sql_intents[i].bytes.len {
            discard_cold(next);
            return false;
        }
    }
    sql_channels[i].pid = next.pid;
    sql_channels[i].fd = next.fd;
    return true;
}

fn any_sql() -> bool {
    for lane in sql_channels { if lane.pid > 0 { return true; } }
    return false;
}

fn get_packet(fd: i64, buf: u8[>..]&, timeout: i64) -> bool {
    let ready = linux::wait_one(fd,linux::READ,timeout);
    if ready <= 0 || (ready & linux::READ) == 0 { return false; }
    buf.resize(SQL_LIMIT+1,0);
    let n = linux::read(fd,buf[..]);
    if n < 1 || n > SQL_LIMIT { buf.clear(); return false; }
    buf.resize(n,0);
    return true;
}

fn decode_record(buf: const u8[:]) -> SqlJob {
    assert(buf.len >= 88);
    let shard = get_i64_le(buf,8);
    assert(shard >= 0 && shard < STATE_SHARDS);
    var job = SqlJob { cut: get_i64_le(buf,80), db: shard+1, token: shard, write: get_i64_le(buf,16) == 1,
        group_count: get_i64_le(buf,24), memory: get_i64_le(buf,32) == 1,
        floor: get_i64_le(buf,40), expected: get_i64_le(buf,48), name_len: get_i64_le(buf,56),
        binding_len: get_i64_le(buf,64), key_end: get_i64_le(buf,72), batch: [] };
    job.batch.append(buf[88..]);
    return job;
}

fn available_sql() -> i64 {
    for lane,i in sql_channels { if lane.pid > 0 && lane.shard < 0 { return i; } }
    return -1;
}

fn submit_sql(job: const SqlJob&) -> bool {
    let i = available_sql();
    if i < 0 || job.batch.len > SQL_LIMIT-88 { return false; }
    assert(job.db == job.token+1 && job.token >= 0 && job.token < STATE_SHARDS);
    assert(sql_channels[i].serial < 9223372036854775807);
    sql_channels[i].serial++;
    var buf: u8[>..] = [];
    put_i64_le(buf,sql_channels[i].serial);
    put_i64_le(buf,job.token);
    put_i64_le(buf,if job.write { 1 } else { 0 });
    put_i64_le(buf,job.group_count);
    put_i64_le(buf,if job.memory { 1 } else { 0 });
    put_i64_le(buf,job.floor);
    put_i64_le(buf,job.expected);
    put_i64_le(buf,job.name_len);
    put_i64_le(buf,job.binding_len);
    put_i64_le(buf,job.key_end);
    put_i64_le(buf,job.cut);
    buf.append(job.batch);
    sql_intents[i].bytes.clear();
    sql_intents[i].bytes.append(buf);
    sql_channels[i].shard = job.token;
    if linux::write(sql_channels[i].fd,buf[..]) != buf.len { promote(i); }
    return true;
}

fn sql_result(buf: u8[>..]&, serial: i64, shard: i64, ok: bool,
              result: MemoryResult, data: const u8[:]) {
    buf.clear();
    put_i64_le(buf,serial);
    put_i64_le(buf,if ok { shard } else { -2-shard });
    put_i64_le(buf,result.expected);
    put_i64_le(buf,result.floor);
    put_i64_le(buf,result.committed);
    if ok { buf.append(data); }
    assert(buf.len <= SQL_LIMIT);
}

fn dd_db_poll(out: u8[>..]&, memory: MemoryResult&) -> i64 {
    for lane,i in sql_channels {
        if lane.shard < 0 { continue; }
        if lane.pid == 0 {
            // No reserve available. Fail the request once and let the
            // scheduler verify KV evidence or quarantine the shard. A
            // later replenishment must start with an empty inbox.
            let lost = decode_record(sql_intents[i].bytes[..]);
            memory = MemoryResult {};
            if lost.write || lost.group_count != 0 || lost.memory { memory.floor = -1; }
            sql_channels[i].shard = -1;
            sql_intents[i].bytes.clear();
            return -2-lost.token;
        }
        let flags = linux::wait_one(lane.fd,linux::READ,0);
        if flags == 0 || flags == linux::INTR { continue; }
        var buf: u8[>..] = [];
        if (flags & linux::HUP) != 0 || !get_packet(lane.fd,buf,0) {
            promote(i);
            continue;
        }
        assert(buf.len >= 40 && get_i64_le(buf,0) == lane.serial);
        let token = get_i64_le(buf,8);
        assert(token == lane.shard || token == -2-lane.shard);
        memory = MemoryResult { get_i64_le(buf,16),get_i64_le(buf,24),get_i64_le(buf,32) };
        out.append(buf[40..]);
        sql_channels[i].shard = -1;
        sql_intents[i].bytes.clear();
        return token;
    }
    return -1;
}

fn spawn_dispatcher(parent: i64) -> SqlChannel {
    let pid,fd = linux::fork_worker();
    assert(pid >= 0);
    if pid == 0 {
        assert(linux::close(parent) == 0);
        for c in ddsql::pool { assert(c.db == 0); }
        assert(linux::write(fd,"r") == 1);
        sql_worker(fd);
        exit(0);
    }
    var ack: u8[>..] = [];
    assert(get_packet(fd,ack,5000) && ack[..] == "r");
    return SqlChannel { pid: pid, fd: fd, .. };
}

// Receipt and release are separate messages. An interrupted operation
// that queued provisional bytes cannot release a lane for the next job.
fn released(fd: i64, serial: i64, job: const SqlJob&, record: const u8[:], reply: u8[>..]&) -> bool {
    if linux::write(fd,record) != record.len || !get_packet(fd,reply,5000) || reply.len < 40 { return false; }
    let token = get_i64_le(reply,8);
    if get_i64_le(reply,0) != serial || (token != job.token && token != -2-job.token) { return false; }
    var seal: u8[9] = [0;9];
    return linux::wait_one(fd,linux::READ,5000) == linux::READ &&
        linux::read(fd,seal[..]) == 8 && get_i64_le(seal,0) == serial;
}

fn standby_sql(parent: i64, record: const u8[:]) {
    if record[..] != "a" {
        var job = decode_record(record[..]);
        job.cut = 0;
        var result = MemoryResult {};
        recover_sql(job,-1,"",result);
        var reply: u8[>..] = [];
        sql_result(reply,get_i64_le(record,0),job.token,false,result,"");
        assert(linux::write(parent,reply[..]) == reply.len);
    }
}

fn supervise_sql(parent: i64) {
    var child = spawn_dispatcher(parent);
    var record: u8[>..] = [];
    var reply: u8[>..] = [];
    var last = 0;
    loop {
        var poll = linux::PollSet {};
        let up = linux::watch(poll,parent,linux::READ);
        let down = linux::watch(poll,child.fd,linux::READ);
        let n = linux::wait(poll,-1);
        if n == linux::INTR { continue; }
        assert(n > 0);
        if linux::ready(poll,down) != 0 {
            assert((linux::ready(poll,down) & linux::HUP) != 0);
            assert(linux::join(child.pid) >= 0 && linux::close(child.fd) == 0);
            child = spawn_dispatcher(parent);
        }
        if linux::ready(poll,up) == 0 { continue; }
        if !get_packet(parent,record,0) || record[..] == "x" { break; }
        let job = decode_record(record[..]);
        let serial = get_i64_le(record,0);
        assert(serial > last);
        last = serial;
        if job.cut != 0 {
            var pid_line: u8[>..] = [];
            format_int(pid_line,child.pid);
            pid_line.push(10);
            write_stdout(pid_line);
            flush_stdout();
        }
        // Startup-only cut before forwarding a queued KV mutation.
        if job.cut == 9 { stop_writer(parent); }
        reply.clear();
        if !released(child.fd,serial,job,record[..],reply) {
            var status = -1;
            let flags = linux::wait_one(child.fd,0,0);
            if flags > 0 && (flags & linux::HUP) != 0 {
                status = linux::join(child.pid);
                assert(status >= 0);
            } else { assert(linux::cancel(child.pid) == 0); }
            assert(linux::close(child.fd) == 0);
            var result = MemoryResult {};
            recover_sql(job,status,reply[..],result);
            sql_result(reply,serial,job.token,false,result,"");
            child = spawn_dispatcher(parent);
        }
        assert(linux::write(parent,reply[..]) == reply.len);
    }
    assert(linux::write(child.fd,"x") == 1);
    assert(linux::join(child.pid) == 0 && linux::close(child.fd) == 0);
    exit(0);
}

// Two clean templates, one in-flight supply, two reserves and four
// active lanes. Only the loop owns the supervisor endpoints and joins.
var launcher: SqlChannel = SqlChannel {};
var backup: SqlChannel = SqlChannel {};
var supplying: bool = false;
var retry_supply: i64 = 0;
var show_launcher: bool = false;

fn discard_cold(lane: SqlChannel) {
    tcp::forget_socket(lane.fd);
    assert(linux::close(lane.fd) == 0);
    assert(linux::join(lane.pid) >= 0);
}

fn report_templates() {
    if !show_launcher { return; }
    var line: u8[>..] = [];
    format_int(line,launcher.pid);
    line.push(32);
    format_int(line,backup.pid);
    line.push(10);
    write_stdout(line);
    flush_stdout();
}

fn lost_launcher() {
    // The peer is gone. Discard any unread rights before joining their
    // owner. No assigned supervisor or client socket changes hands.
    assert(linux::join(launcher.pid) >= 0);
    tcp::forget_socket(launcher.fd);
    assert(linux::close(launcher.fd) == 0);
    if supplying {
        let pid = linux::abandoned_worker();
        if pid > 0 { assert(linux::join(pid) >= 0); }
        supplying = false;
    }
    assert(backup.pid > 0);
    launcher = backup;
    backup = SqlChannel {};
}

fn replenish() {
    if supplying || (backup.pid != 0 && remaining_reserves == reserves.len) || clock_ns() < retry_supply { return; }
    if linux::write(launcher.fd,"r") != 1 { lost_launcher(); return; }
    supplying = true;
}

fn accept_supply(draining: bool) {
    assert(supplying);
    let pid,fd = linux::receive_worker(launcher.fd);
    if pid == -32 { lost_launcher(); return; }
    supplying = false;
    if pid < 0 {
        retry_supply = clock_ns()+250000000;
        return;
    }
    let lane = SqlChannel { pid: pid, fd: tcp::remember_socket(fd), .. };
    if draining { discard_cold(lane); return; }
    if backup.pid == 0 {
        backup = lane;
        report_templates();
        return;
    }
    for i in sql_channels.len {
        if sql_channels[i].pid == 0 {
            let _ok = activate(i,lane);
            return;
        }
    }
    assert(remaining_reserves < reserves.len);
    reserves[remaining_reserves] = lane;
    remaining_reserves++;
}

fn start_sql_workers() {
    if launcher.pid != 0 { return; }
    assert(ddsql::pool.len == 0 && linux::adopt_descendants() == 0);
    let pid,fd = linux::fork_worker();
    assert(pid >= 0);
    if pid == 0 {
        tcp::detach_server_sockets();
        // Only the first packet assigns a role. Promoted launchers
        // stay in this frame, even after repeated generations.
        var control = fd;
        var cmd: u8[>..] = [];
        while get_packet(control,cmd,-1) {
            if cmd[..] == "x" { break; }
            if cmd[..] == "r" {
                assert(ddsql::pool.len == 0);
                let channel = linux::supply_worker(control);
                if channel >= 0 { control = channel; }
                continue;
            }
            standby_sql(control,cmd[..]);
            supervise_sql(control);
            exit(1);
        }
        exit(0);
    }
    launcher = SqlChannel { pid: pid, fd: tcp::remember_socket(fd), .. };
    for _ in sql_channels.len+reserves.len+1 {
        replenish();
        assert(supplying && linux::wait_one(fd,linux::READ,5000) == linux::READ);
        accept_supply(false);
    }
    assert(remaining_reserves == reserves.len);
}

fn db_drain_workers() {
    if launcher.pid == 0 { return; }
    if supplying {
        let ready = linux::wait_one(launcher.fd,linux::READ,5000);
        assert(ready > 0);
        accept_supply(true);
    }
    if backup.pid > 0 { discard_cold(backup); backup = SqlChannel {}; }
    discard_cold(launcher);
    launcher = SqlChannel {};
    for i in remaining_reserves {
        discard_cold(reserves[i]);
        reserves[i] = SqlChannel {};
    }
    remaining_reserves = 0;
    for lane,i in sql_channels {
        assert(lane.shard == -1);
        if lane.pid == 0 { continue; }
        assert(linux::write(lane.fd,"x") == 1);
        assert(linux::join(lane.pid) == 0);
        tcp::forget_socket(lane.fd);
        assert(linux::close(lane.fd) == 0);
        sql_channels[i] = SqlChannel {};
    }
}

fn wait_sql(poll: tcp::PollSet&, timeout: i64) -> i64 {
    replenish();
    let first = poll.handles.len;
    tcp::watch(poll,launcher.fd,false);
    if backup.pid != 0 { tcp::watch(poll,backup.fd,false); }
    var slots: i64[4] = [-1;4];
    for lane,i in sql_channels {
        if lane.pid == 0 { continue; }
        slots[i] = poll.handles.len;
        tcp::watch(poll,lane.fd,false);
    }
    let cold = poll.handles.len;
    for i in remaining_reserves { tcp::watch(poll,reserves[i].fd,false); }
    var delay = timeout;
    if !supplying && (backup.pid == 0 || remaining_reserves < reserves.len) && (delay < 0 || delay > 250) { delay = 250; }
    let n = tcp::wait(poll,delay);
    if n > 0 {
        var i = remaining_reserves;
        while i > 0 {
            i--;
            if (tcp::ready(poll,cold+i) & tcp::CLOSED) == 0 { continue; }
            discard_cold(reserves[i]);
            remaining_reserves--;
            reserves[i] = reserves[remaining_reserves];
            reserves[remaining_reserves] = SqlChannel {};
        }
        for slot,j in slots {
            if slot >= 0 && (tcp::ready(poll,slot) & tcp::CLOSED) != 0 { promote(j); }
        }
        let ready = tcp::ready(poll,first);
        if backup.pid != 0 && (tcp::ready(poll,first+1) & tcp::CLOSED) != 0 {
            discard_cold(backup);
            backup = SqlChannel {};
        }
        if (ready & tcp::CLOSED) != 0 { lost_launcher(); }
        else if (ready & tcp::READ) != 0 { accept_supply(false); }
    }
    while poll.handles.len > first {
        let _id = poll.handles.pop();
        let _fd = poll.fds.pop();
    }
    return n;
}
