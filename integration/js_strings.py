"""Bulk-copy ordinary text in the disposable DD VM. Keep DD's decoders."""
from event_loop import replace


def install(src):
    # The message belongs to the worker. Growing the VM cannot invalidate it.
    lane = src/"dd_isolates.goose"
    code = replace(lane.read_text(),
                   "    if result.kind == VK_STR { return v_str(str_new(es, result.data[..])); }",
                   """    if result.kind == VK_STR {
        if result.data.len < 256 { return v_str(str_new(es, result.data[..])); }
        let start = es.units.len;
        es.units.resize(start + result.data.len,0);
        var i = 0;
        while i < result.data.len {
            let b = result.data[i];
            if b >= 128 { break; }
            es.units[start + i] = b;
            i++;
        }
        if i < result.data.len {
            es.units.resize(start + i);
            utf8_to_units(es.units, result.data[i..]);
        }
        return v_str(str_from_tail(es, start));
    }""")
    lane.write_text(code)
    lib = src/"es_lib2.goose"
    code = lib.read_text()
    start = code.index("fn json_string(")
    end = code.index("recursive fn json_revive(",start)
    body = replace(code[start:end],"""        out.push(c as! u16);
        p.pos += 1;""","""        // Consume a whole unescaped span. Leave quotes, escapes,
        // controls and the wire-text representation to the original paths.
        if p.s < 0 {
            out.push(c as! u16);
            p.pos += 1;
            continue;
        }
        let units = str_units(es,p.s);
        let begin = p.pos;
        p.pos++;
        while p.pos < p.len {
            let next = units[p.pos];
            if next < 32 || next == 34 || next == 92 { break; }
            p.pos++;
        }
        out.append(units[begin..p.pos]);""")
    lib.write_text(code[:start]+body+code[end:])


def direct(src):
    """Emit the same JSON grammar with a VM-owned output on positive inputs."""
    lane = src/"dd_isolates.goose"
    code = replace(lane.read_text(),"""        while i < result.data.len {""","""        while i+4 <= result.data.len {
            let a = result.data[i];
            let b = result.data[i+1];
            let c = result.data[i+2];
            let d = result.data[i+3];
            if (a | b | c | d) >= 128 { break; }
            es.units[start+i] = a;
            es.units[start+i+1] = b;
            es.units[start+i+2] = c;
            es.units[start+i+3] = d;
            i += 4;
        }
        while i < result.data.len {""")
    lane.write_text(code)

    lib = src/"es_lib2.goose"
    code = lib.read_text()
    a = code.index("fn json_string(")
    b = code.index("recursive fn json_revive(",a)
    original = code[a:b]
    body = replace(original,"    var out: u16[>..] = [];", """    let origin = es.units.len;
    let input = es.strs[p.s].start;""")
    body = replace(body, "    p.pos += 1;\n    let origin", """    if p.s < 0 { return json_wire_string(es,p); }
    p.pos += 1;
    let origin""")
    start = body.index("            if p.s < 0 && out.len")
    stop = body.index("        }\n        if c < 32",start)
    body = body[:start]+"""            if es.gc_host || es.gc_floor > 0 { return js_tail(es,origin),true; }
            return str_from_tail(es,origin),true;
"""+body[stop:]
    start = body.index("        // Consume a whole")
    stop = body.index("        let begin = p.pos;",start)
    body = body[:start]+body[stop:]
    body = replace(body, """        p.pos++;
        while p.pos < p.len {
            let next = units[p.pos];
            if next < 32 || next == 34 || next == 92 { break; }
            p.pos++;
        }""", """        var end = begin + 1;
        let len = p.len;
        while end < len {
            let next = es.units[input+end];
            if next < 32 || next == 34 || next == 92 { break; }
            end++;
        }
        p.pos = end;""")
    body = replace(body,"        out.append(units[begin..p.pos]);", """        // Use offsets across arena growth. The source ends before origin.
        let dest = es.units.len;
        let n = end-begin;
        es.units.resize(dest+n,0);
        es.units[dest..].move_from(es.units[input+begin..input+end]);""")
    assert body.count("json_err(es, p);")==5 and body.count("out.push(")==9
    body = body.replace("json_unit(es, p.s, p.pos)", "es.units[input+p.pos]")
    body = body.replace("out.push(","es.units.push(")
    body = body.replace("json_err(es, p);","es.units.resize(origin); json_err(es, p);")
    wire = replace(original,"fn json_string(","fn json_wire_string(")
    code = code[:a]+wire+body+code[b:]
    code = replace(code, "            let k, ok = json_string(es, p);", """            let k, ok = json_member_name(es,p);""")
    # JSON object members often repeat names. Reuse an existing atom
    # only after validating every input unit. DD retains its own interning
    # point after the value and handles all misses and escape sequences.
    code += """
fn json_member_name(es: Es&, p: JsonP&) -> i64, bool {
    if p.s >= 0 {
        let start = p.pos+1;
        var end = start;
        let s = str_units(es,p.s);
        while end < p.len && end-start <= 128 {
            let c = s[end];
            if c == 34 {
                let key = s[start..end];
                let known = existing_atom(es,key,str_hash_units(key));
                if known >= 0 { p.pos = end+1; return known,true; }
                break;
            }
            if c < 32 || c == 92 { break; }
            end++;
        }
    }
    return json_string(es,p);
}
"""
    a = code.index("recursive fn json_value(")
    b = code.index("        return v_obj(o), true;",a)
    obj = code[a:b]
    obj = replace(obj, """            let v, ok2 = json_value(es, p, depth + 1);
            if !ok2 { return v_undef(), false; }""", """            var v = v_undef();
            // The same depth guard applies to string leaves.
            if depth < 5000 && p.pos < p.len && json_unit(es,p.s,p.pos) == 34 {
                let value, valid = json_string(es,p);
                if !valid { return v_undef(),false; }
                v = v_str(value);
            } else {
                let item, valid = json_value(es,p,depth+1);
                if !valid { return v_undef(),false; }
                v = item;
            }""")
    obj = replace(obj,'if (key == atom(es, "__proto__"))','if es.strs[key].len == 9 && key == atom(es, "__proto__")')
    # A fresh plain object cannot be a callable or an indexed container.
    obj = replace(obj,'else { define_own(es, o, key, v, PF_DEFAULT); }',
                  'else { put_prop(es, o, key, v, PF_DEFAULT); }')
    lib.write_text(code[:a]+obj+code[b:])


def repeated(src):
    """Reuse a completed object's key order for one parse only."""
    lib = src/"es_lib2.goose"
    code = replace(lib.read_text(),
                   "struct JsonP { s: i64, pos: i64, len: i64 }",
                   "struct JsonP { s: i64, pos: i64, len: i64, previous: i64 = -1 }")
    a = code.index("recursive fn json_value(")
    b = code.index("        return v_obj(o), true;",a)
    obj = code[a:b]
    obj = replace(obj, "        let o = plain_obj(es);", """        let o = plain_obj(es);
        // Keep only indices across recursive values and growing arenas.
        var expected = p.previous;""")
    obj = replace(obj, """            let k, ok = json_member_name(es,p);
            if !ok { return v_undef(), false; }""", """            var k: i64 = -1;
            if expected >= 0 {
                let key = es.props[expected].key;
                let start = p.pos+1;
                let name = es.strs[key];
                let end = start+name.len;
                let base = es.strs[p.s].start;
                if name.len <= 128 && end < p.len && es.units[base+end] == 34 {
                    var i: i64 = 0;
                    while i < name.len {
                        let c = es.units[base+start+i];
                        if c < 32 || c == 34 || c == 92 || c != es.units[name.start+i] { break; }
                        i++;
                    }
                    if i == name.len { k = key; p.pos = end+1; }
                }
            }
            if k < 0 {
                // A reordered, escaped, duplicate or extra name must
                // use the ordinary lookup from here to the object end.
                expected = -1;
                let parsed, ok = json_member_name(es,p);
                if !ok { return v_undef(), false; }
                k = parsed;
            }""")
    obj = replace(obj, """            let key = intern(es, k);
            if es.strs[key].len == 9 && key == atom(es, "__proto__") { add_prop(es, o, key, v, PF_DEFAULT); }
            else { put_prop(es, o, key, v, PF_DEFAULT); }""", """            if expected >= 0 {
                // A matched prefix of a prior property list contains
                // only distinct atoms, except __proto__ which DD always
                // appends. A new object still needs its own property.
                expected = es.props[expected].next;
                add_prop(es,o,k,v,PF_DEFAULT);
            } else {
                let key = intern(es, k);
                if es.strs[key].len == 9 && key == atom(es, "__proto__") { add_prop(es, o, key, v, PF_DEFAULT); }
                else { put_prop(es, o, key, v, PF_DEFAULT); }
            }""")
    obj += "        if p.s >= 0 { p.previous = es.objs[o].first; }\n"
    lib.write_text(code[:a]+obj+code[b:])
