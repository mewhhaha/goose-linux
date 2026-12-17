// Only selected by the disposable launcher's explicit test flags.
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
    if !test_snapshot_cuts || !test_cut_next || pos == 0 { return; }
    let late = test_cut_count%2 == 1;
    if late && pos+SNAP_CHUNK < total { return; }
    assert(peer >= 0);
    test_cut_next = false;
    test_cut_count++;
    test_retiring_slot = req.slot;
    report_cut("cut",req.slot,req.kind,pos);
    // No database mark or queue lock may be held at this boundary.
    let flags = linux::wait_one(peer,0,5000);
    assert(flags > 0 && (flags & linux::ERR) != 0);
}
