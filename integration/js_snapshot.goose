// One blocking RPC per isolate. Only js_pump writes each private inbox.
// At most 52 chunks per synchronous burst, below GL_DEPTH. A terminal
// cancellation replaces a chunk, so no additional queue credit is needed.
import linux.poll;
const SNAP_CHUNK: i64 = 61440;
const SNAP_MAX: i64 = 6*524288+32768;
var snapshot_serial: i64 = 0;
var snapshot_instance: i64 = 0;

// Zero origin is reserved for non-fetch turns (module load, wakes and
// services). Only a matching finalizer can drop a cancelled stream's pin.
fn js_owner_live(req: const JsPacket&) -> bool {
    let lane = js_slots[req.slot];
    // The provider's internal authorization query is separate from
    // js_rpc. Its id/num are the instance/realm checked in js_bridge.
    if req.op == JS_CRYPTO_OWNER { return !lane.aborted && req.id > 0 && req.id == lane.instance; }
    if req.generation <= 0 || lane.instance != req.generation || lane.aborted { return false; }
    // Transfer cleanup can follow the stream finalizer. Its own ticket
    // is still checked against this worker instance by cancel_transfer.
    if req.op == 29 { return true; }
    let finish = req.op == 23;
    let output = req.op >= 20 && req.op <= 24;
    if output && req.origin != 0 && req.origin != req.id { return false; }
    if req.origin == 0 && !output { return true; }
    let sid = if output { req.id } else { req.origin };
    for item in js_live {
        if item.id == sid && item.slot == req.slot && item.generation == req.generation {
            return finish || !item.cancelled;
        }
    }
    return false;
}

fn snapshot_connection(req: const JsPacket&) -> i64 {
    if req.origin <= 0 { return -1; }
    for stream in js_live {
        if stream.slot != req.slot || stream.generation != req.generation || stream.id != req.origin { continue; }
        for c, i in g_pool.conns {
            if c.active && c.stream_id == stream.id && c.handle == stream.peer { return i; }
        }
    }
    return -1;
}

fn reject_snapshot(req: const JsPacket&, pos: i64) {
    let failed = JsPacket { slot: req.slot, op: 5, num: req.num, generation: req.generation, origin: req.origin,
                            first: pos, kind: VK_NULL, .. };
    js_send_answer(req.slot,failed);
}

fn send_snapshot(req: const JsPacket&, answer: const JsPacket&) {
    assert(req.op == 5 && req.num > 0 && req.generation > 0);
    if answer.kind != VK_STR || answer.data.len > SNAP_MAX {
        reject_snapshot(req,0);
        return;
    }
    let total = answer.data.len;
    let conn = snapshot_connection(req);
    let peer = if conn >= 0 { tcp::descriptor(g_pool.conns[conn].handle) } else { -1 };
    var pos = 0;
    loop {
        let lane = js_slots[req.slot];
        if !js_owner_live(req) || lane.retiring {
            reject_snapshot(req,pos);
            return;
        }
        if peer >= 0 {
            let flags = linux::wait_one(peer,0,0);
            if flags != linux::INTR && flags != 0 {
                // A reset or full close invalidates this private turn.
                // A write-side half-close is still allowed to read.
                js_slots[req.slot].recycle = true;
                pool_close_conn(g_pool,conn);
                rt_stream_cancel(req.origin);
                reject_snapshot(req,pos);
                return;
            }
        }
        let end = min(pos+SNAP_CHUNK,total);
        var part = JsPacket { slot: req.slot, op: 5, num: req.num, generation: req.generation, origin: req.origin, kind: VK_STR,
                              first: pos, second: total, .. };
        part.data.append(answer.data[pos..end]);
        js_send_answer(req.slot,part);
        if end == total { return; }
        pos = end;
    }
}

fn receive_snapshot(slot: i64, serial: i64, origin: i64) -> JsPacket {
    var whole = JsPacket { kind: VK_STR, .. };
    var total: i64 = -1;
    loop {
        let part = js_get_answer(slot);
        assert(part.slot == slot && part.op == 5 && part.num == serial && part.generation == snapshot_instance && part.origin == origin);
        assert(part.first == whole.data.len);
        if part.kind == VK_NULL {
            assert(part.data.len == 0 && part.second == 0);
            // The prefix is provisional. Never expose it as a JS value.
            return part;
        }
        if total < 0 {
            total = part.second;
            assert(total >= 0 && total <= SNAP_MAX);
        }
        assert(part.kind == VK_STR && part.second == total);
        assert(part.data.len == min(SNAP_CHUNK,total-part.first));
        whole.data.append(part.data[..]);
        if whole.data.len == total { return whole; }
    }
}
