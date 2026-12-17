"""Diagnostic builds only. Count storage and VM spans around one snapshot."""
from event_loop import replace


def install(src, rows):
    storage = src/"dd_storage.goose"
    code = storage.read_text()
    a = code.index("fn state_mem_load_snapshot_json(")
    b = code.index("fn state_mem_get_command(",a)
    block = replace(code[a:b],"    if version < 0 { return false; }","""    if version < 0 { return false; }
    snapshot_bytes = res.raw.len;
    snapshot_cells = res.cells.len;""")
    storage.write_text(code[:a]+"""var snapshot_bytes: i64 = 0;
var snapshot_cells: i64 = 0;
"""+block+code[b:])
    path = src/"dd_isolates.goose"
    code = replace(path.read_text(),"            if msg.op == 5 { send_snapshot(msg,answer); }",r"""            if msg.op == 5 {
                var record: u8[>..] = [];
                format(record,"SEND ",snapshot_bytes," ",snapshot_cells," ",answer.data.len,"\n");
                write_stdout(record);
                flush_stdout();
                send_snapshot(msg,answer);
            }""")
    code += r"""
var measured_text: i64 = -1;
var base_units: i64 = 0;
var base_strings: i64 = 0;
var base_objects: i64 = 0;
var base_props: i64 = 0;
fn begin_count(es: Es&) {
    base_units = es.units.len;
    base_strings = es.strs.len;
    base_objects = es.objs.len;
    base_props = es.props.len;
}
fn end_count(es: Es&) {
    var record: u8[>..] = [];
    format(record,"VM ",es.units.len-base_units," ",es.strs.len-base_strings," ",es.objs.len-base_objects," ",es.props.len-base_props,"\n");
    write_stdout(record);
    flush_stdout();
}
"""
    if rows:
        code = replace(code,"            return snapshot_rows(es,result.data[1..]);","""            begin_count(es);
            let result_object = snapshot_rows(es,result.data[1..]);
            end_count(es);
            return result_object;""")
    else:
        a = code.index("    if result.kind == VK_STR {",code.index("fn js_rpc("))
        b = code.index("    if result.kind == VK_BOOL",a)
        block = code[a:b]
        end = block.rindex("return v_str(")
        expression = block[end+len("return v_str("):block.index(");",end)]
        block = block[:end]+"""let response = """+expression+""";
        if op == 5 { measured_text = response; }
        return v_str(response);
    }
"""
        code = code[:a]+"    if op == 5 { begin_count(es); }\n"+block+code[b:]
        lib = src/"es_lib2.goose"
        parse = "        let v, ok2 = json_value(es, p, 0);"
        lib.write_text(replace(lib.read_text(),parse,parse+"""
        if s == measured_text {
            end_count(es);
            measured_text = -1;
        }"""))
    path.write_text(code)
