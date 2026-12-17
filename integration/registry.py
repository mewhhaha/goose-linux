"""Allocate the pinned SQLite registry in its owning process after spawn."""
from event_loop import replace


def install(root):
    for file, name, kind, space in (("sql_owner","pool","Connection"," "),
                                    ("sql_control","results","Projection",""),
                                    ("sql_write","writes","Pending","")):
        path = root/(file+".goose")
        source = replace(path.read_text(), f"var {name}: {kind}[34] = [{kind} {{}};{space}34];",
                         f"var {name}: {kind}[>..] = [];")
        if name == "pool":
            for field in ("db", "stmt"):
                suffix = " { if pool[i]."+field+" == id"
                source = replace(source, "for i in LIMIT"+suffix, "for i in pool.len"+suffix)
            source = replace(source, "        if pool[i].db != 0 { continue; }", """        if i == pool.len {
            pool.push(Connection {});
            results.push(Projection {});
            writes.push(Pending {});
        }
        if pool[i].db != 0 { continue; }""")
        path.write_text(source)
