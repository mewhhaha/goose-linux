"""Stage request ownership at the pinned interpreter's scheduling boundaries."""
from pathlib import Path

from event_loop import replace


def install(src):
    core = src/"es_core.goose"
    text = replace(core.read_text(), "root struct Es {", "root struct Es {\n    request_stream: i64 = 0,\n    fetches: i64[>..] = [],")
    for name in ("Job", "Reaction", "HostTimer"):
        marker = "struct "+name+" { "
        text = replace(text, marker, marker+"request_stream: i64 = 0, ")
    core.write_text(text+"\n"+Path(__file__).with_name("js_timer.goose").read_text())

    # A pending promise belongs to each subscriber independently. In particular,
    # the turn which resolves a shared promise need not own any subscriber.
    vm = src/"es_vm.goose"
    text = replace(vm.read_text(), "let reaction = Reaction { kind:",
                   "let reaction = Reaction { request_stream: es.request_stream, kind:")
    start = text.index("fn trigger_reactions(")
    end = text.index("fn promise_settle(",start)
    marker = "enqueue(es, Job { kind:"
    if text.count(marker)!=6 or text[start:end].count(marker)!=2:
        raise ValueError("review promise job scheduling")
    pending = text[start:end].replace(marker,"enqueue(es, Job { request_stream: re.request_stream, kind:")
    text = (text[:start]+pending+text[end:]).replace(marker,"enqueue(es, Job { request_stream: es.request_stream, kind:")
    vm.write_text(replace(text,"        run_job(es, j);","""        let previous_stream = es.request_stream;
        es.request_stream = j.request_stream;
        run_job(es, j);
        es.request_stream = previous_stream;"""))

    lib = src/"es_lib2.goose"
    text = replace(lib.read_text(),marker,"enqueue(es, Job { request_stream: es.request_stream, kind:")
    text = replace(text,"if es.no_timers { return v_int(tid), true; }",
                   "if es.no_timers || !timer_owner_live(es) { return v_int(tid), true; }")
    lib.write_text(replace(text,"es.timers.push(HostTimer { id:",
                           "es.timers.push(HostTimer { request_stream: es.request_stream, id:"))
    run = src/"es_run.goose"
    text = replace(run.read_text(),"        es.realm = tm.realm;","""        let previous_stream = es.request_stream;
        es.request_stream = tm.request_stream;
        es.realm = tm.realm;""")
    run.write_text(replace(text,"        let r, ok = call_at(es, base + 2, n);",
                           "        let r, ok = call_at(es, base + 2, n);\n        es.request_stream = previous_stream;"))

    worker = src/"dd_worker.goose"
    text = replace(worker.read_text(),"js_live.push(JsStream { sid, slot, if",
                   "js_live.push(JsStream { sid, slot, js_slots[slot].instance, conn_handle, false, if")
    worker.write_text(replace(text,'fn rt_stream_cancel(stream_id: i64) { stream_signal(stream_id, "__dd_stream_cancel"); }',
                              '''fn rt_stream_cancel(stream_id: i64) {
    for item, i in js_live {
        if item.id != stream_id { continue; }
        if item.cancelled || js_slots[item.slot].instance != item.generation { return; }
        js_live[i].cancelled = true;
        stream_signal(stream_id, "__dd_stream_cancel");
        return;
    }
}'''))

    isolates = src/"dd_isolates.goose"
    text = replace(isolates.read_text(),"struct JsStream { id: i64, slot: i64, upgrade: i64 }",
                   "struct JsStream { id: i64, slot: i64, generation: i64, peer: i64, cancelled: bool, upgrade: i64 }")
    text = replace(text,"struct JsPacket {","struct JsPacket {\n    generation: i64 = 0,\n    origin: i64 = 0,")
    text = replace(text,"    retiring: bool = false,","    recycle: bool = false,\n    retiring: bool = false,")
    text = replace(text,"(lane.retiring || lane.heap > js_limit)", "(lane.recycle || lane.retiring || lane.heap > js_limit)")
    text = replace(text,"        let ok = ready && js_call(vm, dev, msg);",'''        vm.request_stream = if msg.kind == JS_FETCH || msg.kind == JS_SIGNAL { msg.id } else { 0 };
        if msg.kind == JS_FETCH {
            assert(msg.id > 0 && vm.fetches.len < 256);
            vm.fetches.push(msg.id);
        }
        let ok = ready && js_call(vm, dev, msg);
        vm.request_stream = 0;
        if msg.kind == JS_FETCH && (!ok || vm.fuel == 0 || vm.heap_exceeded) { release_fetch(vm,msg.id); }
        if msg.kind == JS_SIGNAL && msg.data[..msg.first] == "__dd_stream_cancel" {
            release_fetch(vm,msg.id);
        }''')
    isolates.write_text(text)
