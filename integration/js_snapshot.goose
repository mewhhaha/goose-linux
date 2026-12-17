// One blocking RPC per isolate. Only js_pump writes each private inbox.
// At most 52 chunks per synchronous burst, below GL_DEPTH. A terminal
// cancellation replaces a chunk, so no additional queue credit is needed.
import linux.poll;
const SNAP_CHUNK: i64 = 61440;
const SNAP_MAX: i64 = 6*524288+32768;
var snapshot_serial: i64 = 0;
var snapshot_instance: i64 = 0;
var snapshot_origin: i64 = 0;

// Only a single live direct fetch can own a reset unambiguously. Never
// cancel an entire isolate on behalf of one of several multiplexed calls.
fn snapshot_peer(req: const JsPacket&) -> i64 {
    if req.id <= 0 || js_slots[req.slot].pins != 1 { return -1; }
    for stream in js_live {
        if stream.slot != req.slot || stream.id != req.id { continue; }
        for c in g_pool.conns {
            if c.active && c.stream_id == req.id { return tcp::descriptor(c.handle); }
        }
    }
    return -1;
}

fn reject_snapshot(req: const JsPacket&, pos: i64) {
    let failed = JsPacket { slot: req.slot, op: 5, num: req.num, id: req.kind,
                            first: pos, kind: VK_NULL, .. };
    js_send_answer(req.slot,failed);
}

fn send_snapshot(req: const JsPacket&, answer: const JsPacket&) {
    assert(req.op == 5 && req.num > 0 && req.kind > 0);
    if answer.kind != VK_STR || answer.data.len > SNAP_MAX {
        reject_snapshot(req,0);
        return;
    }
    let total = answer.data.len;
    let peer = snapshot_peer(req);
    var pos = 0;
    loop {
        let lane = js_slots[req.slot];
        if lane.instance != req.kind || lane.aborted || lane.retiring {
            reject_snapshot(req,pos);
            return;
        }
        if peer >= 0 {
            let flags = linux::wait_one(peer,0,0);
            if flags != linux::INTR && flags != 0 {
                // A reset or full close invalidates this private turn.
                // A write-side half-close is still allowed to read.
                js_abort(req.slot,"snapshot peer disconnected");
                reject_snapshot(req,pos);
                return;
            }
        }
        let end = min(pos+SNAP_CHUNK,total);
        var part = JsPacket { slot: req.slot, op: 5, num: req.num, id: req.kind, kind: VK_STR,
                              first: pos, second: total, .. };
        part.data.append(answer.data[pos..end]);
        js_send_answer(req.slot,part);
        if end == total { return; }
        pos = end;
    }
}

fn receive_snapshot(slot: i64, serial: i64) -> JsPacket {
    var whole = JsPacket { kind: VK_STR, .. };
    var total: i64 = -1;
    loop {
        let part = js_get_answer(slot);
        assert(part.slot == slot && part.op == 5 && part.num == serial && part.id == snapshot_instance);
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
