// One last acknowledged text put per shard. Failure to retain exact
// identity and bytes is a reason to quarantine, never to guess or replay.
struct KvReceipt {
    version: i64 = -1, worker: i64 = 0, binding: i64 = 0, key: i64 = 0,
    bytes: u8[..8192] = [],
}
var kv_saved: KvReceipt[STATE_SHARDS] = [KvReceipt {};STATE_SHARDS];
var kv_pending: KvReceipt[STATE_SHARDS] = [KvReceipt {};STATE_SHARDS];

fn remember_put(shard: i64, slot: i64, count: i64) {
    kv_pending[shard] = KvReceipt {};
    let job = g_fetch.jobs[slot];
    if count != 1 || job.op != 2 { return; }
    let w = g_rt.workers[job.worker];
    let data = pool_slot_slice(g_pending,slot);
    let floor = g_storage.shard_versions[shard];
    if floor < 0 || floor == 9223372036854775807 || data.len+w.name_len > 8192 { return; }
    kv_pending[shard].worker = w.name_len;
    kv_pending[shard].binding = w.name_len+job.binding_len;
    kv_pending[shard].key = w.name_len+job.key_end;
    kv_pending[shard].version = floor+1;
    kv_pending[shard].bytes.append(g_rt.str_buf[w.name_off..w.name_off+w.name_len]);
    kv_pending[shard].bytes.append(data);
}

fn confirm_put(shard: i64) {
    if kv_pending[shard].version == g_storage.shard_versions[shard] {
        kv_saved[shard] = kv_pending[shard];
    } else { kv_saved[shard] = KvReceipt {}; }
}

// Only on the exceptional path, after reaping. Compare the physical WAL
// extent, shard floor and entire row through the pinned owner's reader.
fn resolve_put(shard: i64) -> bool {
    let old = kv_saved[shard];
    let proposed = kv_pending[shard];
    if old.version < 0 || old.version != g_storage.shard_versions[shard] ||
       proposed.version <= 0 || proposed.version-1 != old.version ||
       old.worker != proposed.worker || old.binding != proposed.binding ||
       old.key != proposed.key || old.bytes[..old.key] != proposed.bytes[..proposed.key] {
        return false;
    }
    let id = local_shard(shard,false);
    if id <= 0 { return false; }
    // Pin and release the owner before constructing receipt views. Closing
    // the reader can resize shared SQL result storage on this toolchain.
    var image: u8[>..] = [];
    let exact = ddsql::evidence_image(id,image);
    if ddsql::owner(id) >= 0 { dd_db_close(id); }
    if !exact { return false; }
    let db,err = sqlite::parse_header(image[..],true);
    if err.len != 0 || !sqlite::shard_layout(db) { return false; }
    let floor = sqlite::persisted_floor(db);
    var version = 0;
    var value: u8[>..] = [];
    var encoding: u8[>..] = [];
    let key = sqlite::Key { old.bytes[..old.worker],old.bytes[old.worker..old.binding],
                            old.bytes[old.binding..old.key] };
    let prior = ddsql::Revision { old.version,old.version,old.bytes[old.key..],"text" };
    let published = ddsql::Revision { proposed.version,proposed.version,proposed.bytes[proposed.key..],"text" };
    if sqlite::read_kv(db,key,value,encoding,version) != 1 { return false; }
    if ddsql::matches(prior,floor,version,value[..],encoding[..]) { return true; }
    if !ddsql::matches(published,floor,version,value[..],encoding[..]) { return false; }
    g_storage.shard_versions[shard] = proposed.version;
    g_storage.committed_commands++;
    confirm_put(shard);
    return true;
}
