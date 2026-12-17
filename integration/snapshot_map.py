"""Stage a private read-only snapshot representation. Mutations still use rows."""
from event_loop import replace


def install(src):
    web = src/"dd_web_runtime.js"
    code = replace(web.read_text(), "  function canUseRows() {", """  const snapshotMap = Map;
  const snapshotSet = Map.prototype.set;
  const arrayProto = Array.prototype;
  const iteratorKey = Symbol.iterator;
  const iteratorMethod = arrayProto[iteratorKey];
  const iteratorProto = Object.getPrototypeOf([][iteratorKey]());
  const iteratorNext = iteratorProto.next;
  function unchanged(object,key,original) {
    const d = descriptor(object,key);
    return !!d && owns(d,"value") && d.value === original;
  }
  function canUseMap() {
    return canUseRows() && unchanged(G,"Map",snapshotMap) &&
      unchanged(snapshotMap.prototype,"set",snapshotSet) &&
      unchanged(arrayProto,iteratorKey,iteratorMethod) &&
      unchanged(iteratorProto,"next",iteratorNext);
  }
  function canUseRows() {""")
    web.write_text(replace(code, """          const items = loadSnapshot(entityKey).items;
          const map = new Map();
          for (const it of items) map.set(it.k, it.v);""", """          const raw = bridge(5, worker, binding, entityKey, canUseMap() ? "map1" : "");
          if (!raw) throw new Error("memory snapshot load failed");
          let map;
          if (typeof raw === "string") {
            const items = JSON.parse(raw).items;
            map = new Map();
            for (const it of items) map.set(it.k, it.v);
          } else {
            map = raw;
          }"""))
    worker = src/"dd_worker.goose"
    code = replace(worker.read_text(), 'reply.data,field4 == "rows1"', 'reply.data,field4 == "rows1" || field4 == "map1"')
    worker.write_text(replace(code, """        reply.kind = VK_STR; return;""", """        if field4 == "map1" && reply.data.len > 0 && reply.data[0] == 0 { reply.data[0] = 1; }
        reply.kind = VK_STR; return;"""))
    worker = src/"dd_isolates.goose"
    code = replace(worker.read_text(),"import es_vm;","import es_vm;\nimport es_lib3;")
    marker = "        if op == 5 && result.data.len > 0 && result.data[0] == 0 {"
    worker.write_text(replace(code,marker,"""        if op == 5 && result.data.len > 0 && result.data[0] == 1 {
            return snapshot_map(es,result.data[1..]);
        }
"""+marker)+"""
// The synchronous read view consumes only k and v. Validate all three
// fields and the revision before constructing any VM value.
fn snapshot_map(es: Es&, data: const u8[:]) -> Val {
    if !snapshot_rows_valid(data) { return v_null(); }
    let count: i64 = get_u32_le(data,0);
    let result = obj_new(es,P_MAP,OC_MAP);
    let tab = map_new_tab(es);
    es.objs[result].a = tab;
    var off = 19;
    for _ in 1..count {
        let k: i64 = get_u32_le(data,off+1);
        off += 5;
        let key = snapshot_text(es,data[off..off+k]);
        off += k;
        let n: i64 = get_u32_le(data,off+1);
        off += 5;
        let value = snapshot_text(es,data[off..off+n]);
        off += n;
        let tag: i64 = get_u32_le(data,off+1);
        off += 5+tag;
        map_put(es,tab,key,value);
    }
    return v_obj(result);
}
""")
