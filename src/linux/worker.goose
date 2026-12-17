namespace linux;

import binary;
import linux.fd;

// wtime's Linux x64 runner creates a private-memory child and a blocking
// SOCK_SEQPACKET pair. Only use this in a single-threaded host. Descriptors
// are inherited. Close unneeded copies in the child before invoking a guest.
extern fn request_worker(pid: i64, data: u8[:]) -> i64 = "wt_request_worker";
extern fn cancel_worker(pid: i64) -> i64 = "wt_cancel_worker";

// pid > 0 in parent, 0 in child. Each owns one channel endpoint. On
// failure pid is negative and neither endpoint needs to be closed.
fn fork_worker() -> i64, i64 {
    var pair: u8[4] = [0; 4];
    let pid = request_worker(0, pair);
    if pid < 0 { return pid, -1; }
    let fd, _ = binary::read_u32le(pair, 0);
    return pid, fd as i64;
}

// Only the process that created the child can reap it. Consume its PID
// exactly once with join (raw wait status) or cancel (zero on success).
fn join(pid: i64) -> i64 {
    if pid <= 0 || !valid_fd(pid) { return INVALID; }
    var empty: u8[0] = [];
    return request_worker(pid, empty);
}

fn cancel(pid: i64) -> i64 {
    if pid <= 0 || !valid_fd(pid) { return INVALID; }
    let rc = cancel_worker(pid);
    if rc == pid { return 0; }
    return rc;
}

// Use only in a standalone command that exits after shutdown. The runner
// blocks SIGINT/SIGTERM for this thread. Closing the fd does not undo that.
extern fn shutdown_fd() -> i64 = "wt_shutdown_fd";

// Only for a dedicated single-threaded process which owns its complete
// child tree, has no SIGCHLD children of its own and does not exec.
// Install before spawning. After joining a dead supervisor, wait for
// its adopted descendants to exit via PR_SET_PDEATHSIG. A live adopted
// child yields zero. -ECHILD proves the adopted set is empty.
extern fn adopt_descendants() -> i64 = "gl_adopt";
extern fn reap_adopted() -> i64 = "gl_reap_adopted";

// Call adopt_descendants before creating any launcher. Only one
// unreceived supply may exist in the whole family at a time.
// Private SOCK_SEQPACKET from fork_worker only. The clean launcher
// supplies a sibling to its parent. It returns -1 in the launcher and
// the new endpoint in the sibling. Only the parent may receive and join.
// One request and one receive per supply. Never share the control fd.
// Only after joining a lost launcher and closing its control socket.
// Join the returned PID once if positive. Zero means no transfer.
extern fn abandoned_worker() -> i64 = "gl_abandoned";
extern fn supply_worker(fd: i64) -> i64 = "gl_supply";
extern fn receive_channel(fd: i64) -> i64 = "gl_receive";

fn receive_worker(fd: i64) -> i64, i64 {
    let result = receive_channel(fd);
    if result < 0 { return result,-1; }
    return result >> 32, result & 0xffffffff;
}
