// A scheduler-owned shard is a routing number on the queue. Only the
// dispatched process can open its local reader or writer and commit.
import sqlite.sql_write;
import sqlite.memory;
import platform.ascii;

root struct ServerGroup {
    job: SqlJob,
    channel: i64,
    result: MemoryResult = MemoryResult {},
    rows: u8[>..] = [],
}

fn stage_group(work: ServerGroup&, tx: sqlite::ChangeSet&, floor: i64) -> bool {
    work.job.floor = floor;
    let staged = apply_staged_group(tx,work.job,work.result,work.rows)
        && work.rows.len <= 49152 && (work.result.committed == 0) == (tx.numbers.len == 0);
    if staged && (work.job.cut == 1 || work.job.cut == 3 || work.job.cut == 4) {
        assert(work.result.committed == work.job.group_count && tx.numbers.len > 0);
        stop_writer(work.channel);
    }
    return staged;
}

fn route_commit(channel: i64, job: const SqlJob&, result: MemoryResult&, rows: u8[>..]&) -> bool {
    var group = ServerGroup { job: copy(job), channel: channel, .. };
    if job.memory {
        // A single callback uses the same transaction and replay checks.
        group.job.batch.clear();
        add_memory_commit(group.job.batch,job.batch[..job.name_len],job.batch[job.name_len..],
            job.binding_len,job.key_end,job.expected);
        group.job.group_count = 1;
    }
    if !valid_group(group.job,job.token,1) { return false; }
    var hook = ddsql::Recovery {};
    if ddsql::memory_group(job.db,group,hook) != 0 { return false; }
    result = group.result;
    if job.memory {
        if group.rows.len < 4 || get_u32_le(group.rows,0) as i64 != group.rows.len-4 { return false; }
        rows.append(group.rows[4..]);
    } else { rows.append(group.rows[..]); }
    return true;
}

fn local_shard(shard: i64, writer: bool) -> i64 {
    var leaf: u8[>..] = [];
    leaf.append("state/shard-");
    if shard < 10 { leaf.push('0'); }
    format_int(leaf,shard);
    leaf.append(".db");
    ddsql::allow_writes = writer;
    ddsql::executor_shard = shard;
    let db = ddsql::open(leaf[..]);
    ddsql::executor_shard = -1;
    ddsql::allow_writes = false;
    return db;
}

// Keep the mutable SQL connection out of the process-wide Goose queues.
// A writer may die while holding SQLite locks or after sending a receipt.
// Its dispatcher owns the immutable request, the channel and the join.
import linux.worker;
import linux.poll;
import linux.tcp;
import linux.fd;

var loss_cut: i64 = 0;

// The test supervisor is the only source of cuts, via a test flag before
// listening. No guest, socket or deployed JS input selects this branch.
fn stop_writer(channel: i64) {
    write_stdout("writer paused\n");
    flush_stdout();
    let _ = linux::wait_one(channel,linux::READ,5000);
    exit(1);
}

fn write_receipt(channel: i64, job: SqlJob&) {
    job.db = local_shard(job.token,true);
    if job.db <= 0 { exit(1); }
    var memory = MemoryResult {};
    var rows: u8[>..] = [];
    let done = route_commit(channel,job,memory,rows);
    if ddsql::owner(job.db) < 0 { exit(1); }
    dd_db_close(job.db);
    var packet: u8[>..] = [];
    put_i64_le(packet,job.token);
    put_i64_le(packet,job.floor);
    put_i64_le(packet,if done { memory.committed } else { -1 });
    put_i64_le(packet,memory.floor);
    put_i64_le(packet,memory.expected);
    if done { packet.append(rows[..]); }
    if linux::write(channel,packet[..]) != packet.len { exit(1); }
    if job.cut == 2 || job.cut == 5 { stop_writer(channel); }
    exit(0);
}

// Store decoded JSON bytes while building all evidence views. JSON escapes
// may live in the parser scratch arena, which is reused for the next item.
struct Claim {
    worker: i64, binding: i64, key: i64, token: i64, end: i64,
}

fn claim(bytes: u8[>..]&, parts: Claim[>..]&, worker: const u8[:], data: const u8[:],
         binding: i64, key_end: i64) -> bool {
    if key_end >= data.len || data[key_end] != 'c' { return false; }
    var doc: json::Node[>..] = [];
    var dec: u8[>..] = [];
    let root, err = json::parse(data[key_end+1..],doc,dec);
    if err.len > 0 || !root { return false; }
    let key = json::member(root,"idem_key");
    guard key else { return false; }
    let result = json::member(root,"idem_result");
    guard result else { return false; }
    let k, valid = json::as_string(key);
    let v, ok = json::as_string(result);
    if !valid || !ok || k.len == 0 { return false; }
    bytes.append(worker);
    let a = bytes.len;
    bytes.append(data[..key_end]);
    bytes.append(k);
    let b = bytes.len;
    bytes.append(v);
    parts.push(Claim { a,a+binding,a+key_end,b,bytes.len });
    return true;
}

fn saved_receipt(job: const SqlJob&) -> ddsql::Evidence {
    var bytes: u8[>..] = [];
    var parts: Claim[>..] = [];
    let b = job.batch[..];
    if job.memory {
        if !claim(bytes,parts,b[..job.name_len],b[job.name_len..],job.binding_len,job.key_end) {
            return ddsql::Evidence.Unavailable;
        }
    } else {
        if !valid_group(job,job.token) { return ddsql::Evidence.Unavailable; }
        var pos = 0;
        for _ in job.group_count {
            let n = get_u32_le(b,pos) as i64;
            let binding = get_u32_le(b,pos+4) as i64;
            let key = get_u32_le(b,pos+8) as i64;
            let len = get_u32_le(b,pos+12) as i64;
            pos += 24;
            if !claim(bytes,parts,b[pos..pos+n],b[pos+n..pos+n+len],binding,key) {
                return ddsql::Evidence.Unavailable;
            }
            pos += n+len;
        }
    }
    var commands: ddsql::SavedCommand[..8] = [];
    var start = 0;
    for p in parts {
        let entity = sqlite::Key { bytes[start..p.worker],bytes[p.worker..p.binding],bytes[p.binding..p.key] };
        commands.push(ddsql::SavedCommand { entity,bytes[p.key..p.token],bytes[p.token..p.end] });
        start = p.end;
    }
    let reader = local_shard(job.token,false);
    if reader <= 0 { return ddsql::Evidence.Unavailable; }
    let evidence = ddsql::reconcile_group(reader,job.floor,commands[..]);
    if ddsql::owner(reader) >= 0 { dd_db_close(reader); }
    return evidence;
}

fn isolated_commit(job: SqlJob&, result: MemoryResult&, rows: u8[>..]&) -> bool {
    let pid, channel = linux::fork_worker();
    if pid < 0 { return false; }
    if pid == 0 { write_receipt(channel,job); exit(1); }
    // POLLHUP survives a queued final record. Data alone cannot release
    // the shard. Reap the exact pid before opening any recovery reader.
    let events = linux::wait_one(channel,0,5000);
    var status = -1;
    if events > 0 && (events & linux::HUP) != 0 {
        status = linux::join(pid);
        assert(status >= 0);
    } else { assert(linux::cancel(pid) == 0); }
    var packet: u8[>..] = [];
    packet.resize(49193,0);
    let n = linux::read(channel,packet[..]);
    assert(linux::close(channel) == 0);
    if status == 0 && n >= 40 && n < packet.len && get_i64_le(packet,0) == job.token
        && get_i64_le(packet,8) == job.floor {
        let committed = get_i64_le(packet,16);
        if committed == -1 { return false; }
        assert(committed >= 0 && committed <= max(1,job.group_count));
        result = MemoryResult { get_i64_le(packet,32),get_i64_le(packet,24),committed };
        rows.append(packet[40..n]);
        return true;
    }
    // Never acknowledge an uncertain write. Publish only a separately
    // proven version floor. Quarantine everything that lacks exact proof.
    let evidence = saved_receipt(job);
    if evidence == ddsql::Evidence.Published {
        result.committed = max(1,job.group_count);
        result.floor = job.floor+result.committed;
    } else if evidence != ddsql::Evidence.Prior { result.floor = -1; }
    if job.cut != 0 {
        assert(status == 9);
        if job.cut == 1 || job.cut == 4 {
            assert(n <= 0 && evidence == ddsql::Evidence.Prior);
            write_stdout("prior\n");
        } else if job.cut == 3 {
            assert(n <= 0 && evidence == ddsql::Evidence.Unavailable);
            write_stdout("quarantined\n");
        } else {
            assert(n >= 40 && get_i64_le(packet,16) == max(1,job.group_count) && evidence == ddsql::Evidence.Published);
            write_stdout("discarded published receipt\n");
        }
        flush_stdout();
    }
    return false;
}
