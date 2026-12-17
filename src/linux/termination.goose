// Standalone command only. Install on the event-loop task before forking.
// Keep the mask for the entire remaining process lifetime. Never consume
// the signal record. Readability is the sticky stop flag, including when
// a signal arrives between checking it and entering poll.
namespace termination;

import os;
import linux.fd;
import linux.poll;
import linux.worker;

extern fn ignore_pipe() -> i64 = "gl_ignore_pipe";

var event: i64 = -1;

fn install() {
    if event >= 0 { return; }
    if ignore_pipe() < 0 { exit(1); }
    event = linux::shutdown_fd();
    if event < 0 { exit(1); }
}

fn requested() -> bool {
    if event < 0 { return false; }
    let flags = linux::wait_one(event, linux::READ, 0);
    if flags != 0 && flags != linux::READ && flags != linux::INTR { exit(1); }
    return flags == linux::READ;
}

fn terminate(code: i64) { exit(code); }
