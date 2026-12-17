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
