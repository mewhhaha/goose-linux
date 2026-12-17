// A JS worker waits for its answer before sending another RPC. Only
// js_pump writes the per-slot answer queue. Bound the complete burst
// below GL_DEPTH and leave the 64 KiB record limit unchanged.
const SNAP_CHUNK: i64 = 61440;
// Up to six ASCII bytes per escaped projected byte and 32 KiB for
// the revision and punctuation around at most 1024 item triples.
const SNAP_MAX: i64 = 6*524288+32768;
var snapshot_serial: i64 = 0;

fn send_snapshot(req: const JsPacket&, answer: const JsPacket&) {
    assert(req.op == 5 && req.num > 0);
    if answer.kind != VK_STR || answer.data.len > SNAP_MAX {
        let failed = JsPacket { slot: req.slot, op: 5, num: req.num, kind: VK_NULL, .. };
        js_send_answer(req.slot,failed);
        return;
    }
    let total = answer.data.len;
    var pos = 0;
    loop {
        let end = min(pos+SNAP_CHUNK,total);
        var part = JsPacket { slot: req.slot, op: 5, num: req.num, kind: VK_STR,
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
        assert(part.slot == slot && part.op == 5 && part.num == serial);
        if part.kind == VK_NULL {
            assert(total == -1 && part.data.len == 0);
            return part;
        }
        if total < 0 {
            total = part.second;
            assert(total >= 0 && total <= SNAP_MAX);
        }
        assert(part.kind == VK_STR && part.second == total && part.first == whole.data.len);
        assert(part.data.len == min(SNAP_CHUNK,total-part.first));
        whole.data.append(part.data[..]);
        if whole.data.len == total { return whole; }
    }
}
