"""Reuse SQLite's audited four-worker DD selector in the disposable socket probe."""
from event_loop import block, replace, HERE


def select(server, storage, query, request, compiler):
    import dd_registered
    from dd_batch_stage import dispatch
    template = (HERE/"registered_guest.goose").read_text()
    source = template[:template.index("    let source = ")] + """
    let options = args();
    assert(options.len == 3 && options[1] == "sockets");
    socket_test(fd,options[2]);
}
"""
    source += request + compiler + 'const LOOKUP: const u8[:] = '+query+'";\n'
    source += block(storage, "root struct SqlParams", "fn sqlp_blob")
    source += block(storage, "fn kv_params", "fn kv_write_params")
    source = dispatch(dd_registered.lanes(source,storage),server)
    # Keep sibling modes unchanged. A separate mailbox for a concurrent
    # Memory point means it cannot consume the writer's permission.
    start = "fn barrier(token: i64, write: bool = true) {"
    source = replace(source, start, start+"""
    if socket_mode {
        assert(qput(Paused { token }));
        dd_notify();
        if write { let ack = qget<Proceed>(); assert(ack.token == token); }
        else { let ack = qget<PointCredit>(); assert(ack.token == token); }
        return;
    }""")
    return source + (HERE/"registered_encoding.goose").read_text().split("fn registered_encoding(",1)[0] + (HERE/"shard_sockets.goose").read_text()
