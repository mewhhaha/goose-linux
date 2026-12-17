"""Private DD bridge experiment, selected only by the benchmark builder."""
from pathlib import Path
from event_loop import replace


def install(src):
    # Capture pristine builtins before worker code runs. Inspect own data
    # descriptors without invoking guest accessors or touching a proxy.
    path = src/"dd_web_runtime.js"
    code = replace(path.read_text(),"  const bridge = G.__dd_bridge;", """  const bridge = G.__dd_bridge;
  const snapshotJSON = G.JSON;
  const snapshotParse = snapshotJSON.parse;
  const descriptor = Object.getOwnPropertyDescriptor;
  const owns = Object.hasOwn;
  function canUseRows() {
    const j = descriptor(G, "JSON");
    if (!j || !owns(j,"value") || j.value !== snapshotJSON) return false;
    const p = descriptor(snapshotJSON, "parse");
    return !!p && owns(p,"value") && p.value === snapshotParse;
  }""")
    code = replace(code, 'const raw = bridge(5, worker, binding, entityKey, "");',
                   'const raw = bridge(5, worker, binding, entityKey, canUseRows() ? "rows1" : "");')
    code = replace(code, '      return JSON.parse(raw);\n    }\n\n    function makeStub',
                   '      return typeof raw === "string" ? JSON.parse(raw) : raw;\n    }\n\n    function makeStub')
    path.write_text(code)
    path = src/"dd_common.goose"
    validation = Path(__file__).with_name("row_validation.goose").read_text()
    path.write_text(path.read_text()+"\n"+validation)
    path = src/"dd_storage.goose"
    code = path.read_text()
    a = code.index("fn state_mem_load_snapshot_json(")
    b = code.index("fn state_mem_get_command(",a)
    block = replace(code[a:b],"out: u8[>..]&) -> bool", "out: u8[>..]&, rows: bool) -> bool")
    block = replace(block,"    if version < 0 { return false; }", """    if version < 0 { return false; }
    if rows && snapshot_rows_valid(res.raw[..]) {
        out.push(0);
        out.append(res.raw[..]);
        return true;
    }""")
    path.write_text(code[:a]+block+code[b:])
    path = src/"dd_worker.goose"
    code = replace(path.read_text(),"""        var out: u8[>..] = [];
        if !state_mem_load_snapshot_json(g_storage, w[..], b[..], e[..], out) {
            reply.kind = VK_NULL; return;
        }
        reply.kind = VK_STR; reply.data.append(out[..]); return;""","""        if !state_mem_load_snapshot_json(g_storage, w[..], b[..], e[..], reply.data,field4 == "rows1") {
            reply.kind = VK_NULL; return;
        }
        reply.kind = VK_STR; return;""")
    path.write_text(code)
    path = src/"dd_isolates.goose"
    code = replace(path.read_text(), "    if result.kind == VK_STR {\n        if result.data.len < 256",
                   """    if result.kind == VK_STR {
        if op == 5 && result.data.len > 0 && result.data[0] == 0 {
            return snapshot_rows(es,result.data[1..]);
        }
        if result.data.len < 256""")
    path.write_text(code+"\n"+Path(__file__).with_suffix(".goose").read_text())
