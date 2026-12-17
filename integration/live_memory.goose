// A scheduler-owned shard is a routing number on the queue. Only the
// dispatched process can open its local reader or writer and commit.
import sqlite.sql_write;
import sqlite.memory;
import platform.ascii;

root struct ServerGroup {
    job: SqlJob,
    result: MemoryResult = MemoryResult {},
    rows: u8[>..] = [],
}

fn stage_group(work: ServerGroup&, tx: sqlite::ChangeSet&, floor: i64) -> bool {
    work.job.floor = floor;
    return apply_staged_group(tx,work.job,work.result,work.rows)
        && work.rows.len <= 49152 && (work.result.committed == 0) == (tx.numbers.len == 0);
}

fn route_commit(job: const SqlJob&, result: MemoryResult&, rows: u8[>..]&) -> bool {
    var group = ServerGroup { job: copy(job), .. };
    if job.memory {
        // A single callback uses the same transaction and replay checks.
        group.job.batch.clear();
        add_memory_commit(group.job.batch,job.batch[..job.name_len],job.batch[job.name_len..],
            job.binding_len,job.key_end,job.expected);
        group.job.group_count = 1;
    }
    if !valid_group(group.job,job.token) { return false; }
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
    leaf.append("shard-");
    if shard < 10 { leaf.push('0'); }
    format_int(leaf,shard);
    leaf.append(".db");
    ddsql::allow_writes = writer;
    let db = ddsql::open(leaf[..],true);
    ddsql::allow_writes = false;
    return db;
}
