// VM-local scheduling rights. The socket loop remains authoritative for
// host calls. Keep only live IDs, bounded by DD's 256 pins per isolate.
fn timer_owner_live(es: const Es&) -> bool {
    if es.request_stream == 0 { return true; }
    for sid in es.fetches { if sid == es.request_stream { return true; } }
    return false;
}

// End the lifetime at DD's finalizer, after waitUntil or on cancellation.
// A reaction can outlive its fetch. It cannot install another interval.
fn release_fetch(es: Es&, sid: i64) {
    for owner, i in es.fetches {
        if owner != sid { continue; }
        let last = es.fetches.pop();
        if i < es.fetches.len { es.fetches[i] = last; }
        for timer, t in es.timers {
            if timer.request_stream == sid { es.timers[t].live = false; }
        }
        return;
    }
}
