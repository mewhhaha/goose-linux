"""Select pinned DD native_turn and script_core for an immutable generation."""
from event_loop import block, cut, replace


def install(src, entry):
    original = (src/"scriptw/host.goose").read_text()
    host = entry.read_text()
    core = block(original, "fn retire_native", "thread_fn script_thread")
    # A forked executor receives a key. Resolve its immutable template
    # here, after dequeue, and create the store in the consuming process.
    core = replace(core, "    if task.key == SCRIPTW_EVICT {", """    assert(task.native == 0 && task.code_len == 0);
    if task.key == SCRIPTW_EVICT {
        if task.stamp != core_stamp[task.lane] || io.waiting || io.native == 0 {
            write_stderr("stale-eviction\\n");
            return;
        }
        core_key[task.lane] = 0;
        write_stderr("closed\\n");""")
    core = replace(core, "        if task.native != 0 { io.native = task.native; }", """        if io.native == 0 {
            for entry in inherited {
                if entry.key != task.key { continue; }
                io.native = dd_guest_open(entry.native,entry.tag,"",0);
                break;
            }
            assert(io.native > 0);
            core_key[task.lane] = task.key;
            write_stderr("opened\\n");
        }""")
    core = replace(core, "    executor::acquire();", """    let lane = task.lane;
    let prev = core_stamp[lane];
    if task.stamp%16 != lane { write_stderr("wrong-lane\\n"); return; }
    if task.stamp <= prev { write_stderr("duplicate\\n"); return; }
    if task.key == 0 && (!io.waiting || task.resume_for != prev) {
        write_stderr("stale-resume\\n");
        return;
    }
    assert(io.waiting == (task.key == 0));
    if task.key > 0 && io.native != 0 { assert(core_key[lane] == task.key); }
    assert(task.stamp == (if prev == 0 { 16+lane } else { prev+16 }));
    core_stamp[lane] = task.stamp;
    owned = task.stamp;
    executor::acquire();""")
    core = replace(core, "    if pin != 0", """    probing = fault_mode();
    if pin != 0""")
    core = replace(core, "    let _init = wrt::engine_init(eng,cfg);",
                   "    if probing { cfg.limits.fuel = 100000000000; }\n    let _init = wrt::engine_init(eng,cfg);")
    core = replace(core, "        if task.key == -1 { break; }",
                   "        if task.key == -1 { break; }\n        assert(task.lane >= 0 && task.lane < SCRIPTW_SLOTS);")
    for i in range(8):
        close = f"    dd_guest_close(lane{i}.native);"
        core = replace(core, close, f'    if lane{i}.native > 0 {{ write_stderr("closed\\n"); }}\n'+close)
    host = replace(host, "thread_fn script_thread", "var core_stamp: i64[8] = [0;8];\nvar core_key: i64[8] = [0;8];\n"+core+"thread_fn script_thread")
    # Keep the two original continuation branches. The scoped public
    # selector admits stream and timer replies, never storage borrows.
    suspend = block(original, "            if io.multiplex {", "            if lane != SYNC_LANE { executor::release(); }")
    suspend = cut(suspend, "                if (op == 1 || first)", "                script_publish")
    suspend = replace(suspend, "0,0,transfer,buf", "0,0,StorageToken {},buf")
    release = "            if lane != SYNC_LANE { executor::release(); }"
    host = replace(host, release, suspend+release)
    resume = block(original, "        if resume {", "            let size: wtype")
    resume = cut(resume, "            io.scheduled_read =", "            io.reply.append(task.data);")
    host = replace(host, "        assert(!resume);\n        {\n", resume)
    # One prestarted core for both serving lanes. Keep the sync
    # validator on its private inbox. Never transfer a native handle.
    host = replace(host, "if msg.native != 0 && lane != SYNC_LANE", "if lane != SYNC_LANE")
    host = replace(host, "    assert(core < 0);", "    assert(if lane == SYNC_LANE { core < 0 } else { core == 0 });")
    host = replace(host, "        if script_threads[lane] < 0 { script_threads", "        if core < 0 && script_threads[lane] < 0 { script_threads")
    host = replace(host, "    let evict = ScriptTask { lane: lane, key: SCRIPTW_EVICT, .. };",
                   """    assert(sent[lane] == received[lane]);
    let evict = ScriptTask { stamp: received[lane], lane: lane, key: SCRIPTW_EVICT, .. };""")
    host = replace(host, "        core_send(script_owners[lane],evict);", """        if probing {
            var stale = copy(evict);
            stale.stamp -= 16;
            core_send(script_owners[lane],stale);
        }
        core_send(script_owners[lane],evict);""")
    send = "fn script_send(lane: i64, msg: const ScriptTask&) {"
    host = replace(host, send, send+"\n    if lane != SYNC_LANE { core_send(0,msg); return; }")
    host = replace(host, "    for lane in SCRIPTW_SLOTS { script_threads[lane] = thread_spawn(script_thread,lane); }",
                   "    core_threads[0] = thread_spawn(script_core,0,0);")
    entry.write_text(host)
    return entry
