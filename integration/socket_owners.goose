// Only the parent owns DD listener and accepted socket references. A
// worker can inherit both, including the request that triggered its fork.
// Keep a dense set proportional to the simultaneous open count. Do not
// close notification descriptors or the supervisor's other capabilities.
var server_fds: i64[>..] = [];

fn remember_socket(fd: i64) -> i64 {
    if fd >= 0 { server_fds.push(fd); }
    return fd;
}

fn forget_socket(fd: i64) {
    for saved,i in server_fds {
        if saved == fd {
            let last = server_fds.pop();
            if i < server_fds.len { server_fds[i] = last; }
            return;
        }
    }
}

fn detach_server_sockets() {
    for fd in server_fds { assert(linux::close(fd) == 0); }
    server_fds.clear();
}
