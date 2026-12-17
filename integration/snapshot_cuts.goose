// Only selected by the disposable launcher's explicit test flags.
var test_async_cuts: bool = false;
var test_snapshot_cuts: bool = false;
var test_list_cancel: bool = false;
var test_cut_next: bool = true;
var test_cut_count: i64 = 0;
var test_retiring_slot: i64 = -1;

fn report_cut(tag: const u8[:], slot: i64, generation: i64, offset: i64) {
    var line: u8[>..] = [];
    line.append(tag);
    format(line," ",slot," ",generation," ",offset,"\n");
    write_stdout(line);
    flush_stdout();
}

fn wait_for_reset(req: const JsPacket&, peer: i64, pos: i64, total: i64) {
    if (!test_snapshot_cuts && !test_async_cuts) || !test_cut_next || pos == 0 { return; }
    if test_async_cuts && js_slots[req.slot].pins < 2 { return; }
    let late = test_cut_count%2 == 1;
    if late && pos+SNAP_CHUNK < total { return; }
    assert(peer >= 0);
    test_cut_next = false;
    test_cut_count++;
    test_retiring_slot = req.slot;
    if test_async_cuts { report_cut("async",req.slot,req.generation,req.origin); }
    else { report_cut("cut",req.slot,req.generation,pos); }
    // No database mark or queue lock may be held at this boundary.
    let flags = linux::wait_one(peer,0,5000);
    assert(flags > 0 && (flags & linux::ERR) != 0);
}

var test_suspended_cuts: bool = false;
var test_parked: i64 = 0;

fn observe_suspension(slot: i64, msg: const JsPacket&) {
    if !test_suspended_cuts { return; }
    let lane = js_slots[slot];
    if msg.kind == JS_FETCH && test_parked < 2 {
        test_parked++;
        report_cut("parked",slot,lane.instance,msg.id);
    }
    if test_parked == 2 && lane.queued == 0 && lane.pins == 0 {
        for stream in js_live { assert(stream.slot != slot); }
        assert(lane.due == -1 && !lane.aborted && !lane.recycle);
        test_parked++;
        report_cut("idle",slot,lane.instance,0);
    }
}
