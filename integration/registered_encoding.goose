import guest.dd_encoder_service;

// Keep the registered Scriptw executor alive while both encoding
// workers use the same completion descriptor.
fn encoded(fd: i64) -> Encoded {
    loop {
        assert(completion::descriptor() == fd);
        let result, ok = poll_encoding();
        if ok { return result; }
        assert(linux::wait_one(fd,linux::READ,5000) == linux::READ);
    }
}

fn registered_encoding(fd: i64) {
    start_pool();
    var job = EncodeJob { slot: 0, conn: 3, handle: 81, codec: 3, .. };
    for _ in 8192 { job.bytes.append("registered"); }
    assert(submit_encoding(job));
    let result = encoded(fd);
    assert(result.encoder > 0 && result.handle == 81 && !result.failed);
    write_stdout(result.wire);
    job.encoder = result.encoder;
    job.slot = ENCODE_END;
    job.bytes.clear();
    assert(submit_encoding(job) && !submit_encoding(job));
    let last = encoded(fd);
    assert(last.encoder == 0 && !last.failed);
    write_stdout(last.wire);
    stop_pool();
}
