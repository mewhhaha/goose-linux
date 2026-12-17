"""Diagnostic-only timestamps on the staged DD JS read path."""
from event_loop import replace


def install(src):
    storage = src/"dd_storage.goose"
    code = replace(storage.read_text(),"fn sql_query(db:", "var profile_sql_ns: i64 = 0;\nfn sql_query(db:")
    get = "    let rc = dd_db_query(db, sql, sqlp_finish(p), res.raw);"
    storage.write_text(replace(code,get, "    let profile_start = clock_ns();\n"+get+
                               "\n    profile_sql_ns += clock_ns() - profile_start;"))
    path = src/"dd_isolates.goose"
    code = replace(path.read_text(),"var js_self: i64 = -1;", """var js_self: i64 = -1;
var profile_queue: i64 = 0;
var profile_bridge: i64 = 0;
var profile_sql: i64 = 0;
var profile_ops: i64 = 0;
""")
    code = replace(code,"            var answer = JsPacket {};", """            let profile_start = clock_ns();
            profile_sql_ns = 0;
            var answer = JsPacket {};""")
    code = replace(code,"            if msg.op == 5 { send_snapshot(msg,answer); }", """            if msg.op == 4 || msg.op == 5 {
                answer.third = clock_ns()-profile_start;
                answer.id = profile_sql_ns;
            }
            if msg.op == 5 { send_snapshot(msg,answer); }""")
    code = replace(code,"first: pos, second: total, ..", "first: pos, second: total, third: answer.third, id: answer.id, ..")
    code = replace(code,"            total = part.second;","""            total = part.second;
            whole.third = part.third;
            whole.id = part.id;""")
    code = replace(code,"    assert(qput(msg));", "    let profile_call = clock_ns();\n    assert(qput(msg));")
    code = replace(code,"    if op == 23 { release_fetch(es,msg.id); }","""    profile_queue += clock_ns()-profile_call;
    if op == 4 || op == 5 {
        profile_bridge += result.third;
        profile_sql += result.id;
        profile_ops++;
    }
    if op == 23 { release_fetch(es,msg.id); }""")
    code = replace(code,"        let ok = ready && js_call(vm, dev, msg);","""        profile_queue = 0;
        profile_bridge = 0;
        profile_sql = 0;
        profile_ops = 0;
        let profile_turn = clock_ns();
        let ok = ready && js_call(vm, dev, msg);
        if msg.kind == JS_FETCH && profile_ops == 1 {
            let duration = clock_ns()-profile_turn;
            var record: u8[>..] = [];
            format(record, "READ ",duration-profile_queue," ",profile_queue-profile_bridge," ",profile_bridge-profile_sql," ",profile_sql,"\\n");
            write_stdout(record);
            flush_stdout();
        }""")
    path.write_text(code)
