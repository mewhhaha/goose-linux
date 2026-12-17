"""Diagnostic-only timestamps on the staged DD JS read path."""
from event_loop import replace


def install(src):
    storage = src/"dd_storage.goose"
    code = replace(storage.read_text(),"fn sql_query(db:", "var profile_sql_ns: i64 = 0;\nfn sql_query(db:")
    get = "    let rc = dd_db_query(db, sql, sqlp_finish(p), res.raw);"
    code = replace(code,get, "    let profile_start = clock_ns();\n"+get+
                               "\n    profile_sql_ns += clock_ns() - profile_start;")
    start = code.index("fn state_mem_load_snapshot_json(")
    end = code.index("fn state_mem_get_command(",start)
    body = replace(code[start:end], "    let version = sql_cell_i64", "    let encoding_start = clock_ns();\n    let version = sql_cell_i64")
    body = replace(body, "    return true;", "    profile_encode_ns = clock_ns()-encoding_start;\n    return true;")
    storage.write_text(code[:start]+"var profile_encode_ns: i64 = 0;\n"+body+code[end:])
    lib = src/"es_lib2.goose"
    parse = "        let v, ok2 = json_value(es, p, 0);"
    lib.write_text(replace(lib.read_text(),parse,"""        let parse_start = clock_ns();
"""+parse+"""
        if s == profile_text {
            profile_parse += clock_ns()-parse_start;
            profile_text = -1;
        }"""))
    path = src/"dd_isolates.goose"
    code = replace(path.read_text(),"var js_self: i64 = -1;", """var js_self: i64 = -1;
var profile_queue: i64 = 0;
var profile_bridge: i64 = 0;
var profile_sql: i64 = 0;
var profile_ops: i64 = 0;
var profile_text: i64 = -1;
var profile_widen: i64 = 0;
var profile_parse: i64 = 0;
var profile_tail: i64 = 0;
var profile_pieces: i64 = 0;
""")
    code = replace(code,"            var answer = JsPacket {};", """            let profile_start = clock_ns();
            profile_sql_ns = 0;
            var answer = JsPacket {};""")
    code = replace(code,"            if msg.op == 5 { send_snapshot(msg,answer); }", """            if msg.op == 4 || msg.op == 5 {
                answer.third = clock_ns()-profile_start;
                answer.id = profile_sql_ns;
            }
            if msg.op == 5 {
                let send_start = clock_ns();
                send_snapshot(msg,answer);
                let sent = clock_ns()-send_start;
                var timing: u8[>..] = [];
                format(timing,"SEND ",profile_encode_ns," ",sent," ",answer.data.len,"\\n");
                write_stdout(timing);
                flush_stdout();
            }""")
    code = replace(code,"first: pos, second: total, ..", "first: pos, second: total, third: answer.third, id: answer.id, ..")
    code = replace(code,"        let part = js_get_answer(slot);", """        let part = js_get_answer(slot);
        if total < 0 { profile_tail = clock_ns(); }
        profile_pieces++;""")
    code = replace(code,"if whole.data.len == total { return whole; }", "if whole.data.len == total { profile_tail = clock_ns()-profile_tail; return whole; }")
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
    # Measure the actual bridge conversion, including both DD implementations.
    a = code.index("    if result.kind == VK_STR {",code.index("fn js_rpc("))
    b = code.index("    if result.kind == VK_BOOL",a)
    block = code[a:b]
    end = block.rindex("return v_str(")
    expression = block[end+len("return v_str("):block.index(");",end)]
    block = block[:end]+"""let response = """+expression+""";
        if op == 5 {
            profile_widen = clock_ns()-decode_start;
            profile_text = response;
        }
        return v_str(response);
    }
"""
    code = code[:a]+"    let decode_start = clock_ns();\n"+block+code[b:]
    code = replace(code,"        let ok = ready && js_call(vm, dev, msg);","""        profile_queue = 0;
        profile_bridge = 0;
        profile_sql = 0;
        profile_ops = 0;
        profile_text = -1;
        profile_widen = 0;
        profile_parse = 0;
        profile_tail = 0;
        profile_pieces = 0;
        let profile_turn = clock_ns();
        let ok = ready && js_call(vm, dev, msg);
        if msg.kind == JS_FETCH && profile_ops == 1 {
            let duration = clock_ns()-profile_turn;
            var record: u8[>..] = [];
            format(record, "READ ",duration-profile_queue," ",profile_queue-profile_bridge," ",profile_bridge-profile_sql," ",profile_sql," ",profile_widen," ",profile_parse," ",profile_tail," ",profile_pieces,"\\n");
            write_stdout(record);
            flush_stdout();
        }""")
    path.write_text(code)


def key_counts(src):
    """Instrument the JSON.parse of the RPC text only, on a separate build."""
    lib = src/"es_lib2.goose"
    code = replace(lib.read_text(),"struct JsonP {", """var profile_names: i64 = 0;
var profile_hits: i64 = 0;
struct JsonP {""")
    code = replace(code,"            if k < 0 {\n                // A reordered", """            if p.s == profile_text {
                profile_names++;
                if k >= 0 { profile_hits++; }
            }
            if k < 0 {
                // A reordered""")
    code = replace(code, "            profile_text = -1;", r'''            var counts: u8[>..] = [];
            format(counts,"KEYS ",profile_names," ",profile_hits,"\n");
            write_stdout(counts);
            flush_stdout();
            profile_names = 0;
            profile_hits = 0;
            profile_text = -1;''')
    lib.write_text(code)
