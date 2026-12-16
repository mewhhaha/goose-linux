
// One sparse, inherited, anonymous mapping. Only the spawning process can
// join. Each worker has a private dequeue staging area in the mapping, so
// no queue lock is held across allocation or another guest call.
extern fn gl_runtime() -> i64;
extern fn gl_packet(size: i64) -> i64;
const GL_WORKERS: i64 = 32;
const GL_QUEUES: i64 = 32;
const GL_DEPTH: i64 = 64;
const GL_PACKET: i64 = 65536;
// The spawn copy is consumed once from the fork snapshot. No space in
// the per-queue ring or per-worker dequeue buffer is used for startup.
const GL_STARTUP: i64 = 262144;
const GL_RING: i64 = 64+GL_DEPTH*(GL_PACKET+8);
const GL_BASE: i64 = 4096+(GL_WORKERS+1)*GL_PACKET;

fn gl_state() -> i64 {
    let slot = gl_runtime();
    let state = buffer_get(slot);
    if state != 0 { return state; }
    let page = alloc_shared_buffer(GL_BASE+GL_QUEUES*GL_RING);
    if page <= 0 { host_fail(); }
    buffer_set(slot,page);
    return page;
}

// Each handle includes a generation. Reaping on a timed queue wait leaves
// the completed slot occupied until the owner explicitly joins it.
fn gl_failed() {
    let base = gl_state();
    for i in GL_WORKERS {
        let pid = buffer_get(base+i*32+8);
        if pid == 0 { continue; }
        let _ = sys_kill(pid,9);
        var status: i32[1] = [0];
        while sys_wait4(pid,status,WAIT_CLONE,0) == -4 {}
    }
    host_fail();
}

fn gl_reap(slot: i64, blocking: bool) {
    let pid = buffer_get(slot+8);
    if pid == 0 { return; }
    var status: i32[1] = [0];
    let flags = if blocking { WAIT_CLONE } else { WAIT_CLONE|1 };
    loop {
        let rc = sys_wait4(pid,status,flags,0);
        if rc == -4 { continue; }
        if rc == 0 && !blocking { return; }
        buffer_set(slot+8,0);
        if rc != pid || status[0] != 0 { gl_failed(); }
        return;
    }
}

fn gl_check_workers(base: i64) {
    if buffer_get(gl_runtime()+8) != 0 { return; }
    for i in GL_WORKERS { gl_reap(base+i*32,false); }
}

export fn gl_spawn(worker: i64, ptr: i64, len: i64, contained: i64) -> i64 {
    let ctx = gl_runtime();
    if contained != 0 || buffer_get(ctx+8) != 0 || len > GL_STARTUP { host_fail(); }
    guest_check(ptr,len);
    let base = gl_state();
    for i in GL_WORKERS {
        let slot = base+i*32;
        if buffer_get(slot+16) != 0 { continue; }
        let old = buffer_get(slot);
        if old > 9223372036854775775 { continue; }
        let id = if old == 0 { i+1 } else { old+GL_WORKERS };
        let parent = sys_getpid();
        let pid = sys_clone(0,0,0,0,0);
        if pid < 0 { host_fail(); }
        if pid == 0 {
            if sys_prctl(1,9,0,0,0) < 0 || sys_getppid() != parent { host_fail(); }
            buffer_set(ctx+8,store_address(ptr));
            buffer_set(ctx+16,worker);
            buffer_set(ctx+24,len);
            buffer_set(ctx+32,i+1);
            return 0;
        }
        buffer_set(slot,id);
        buffer_set(slot+8,pid);
        buffer_set(slot+16,1);
        return id;
    }
    host_fail();
    return -1;
}

export fn gl_wait(id: i64, want_error: i64, meta: i64) -> i64 {
    if id < 1 || buffer_get(gl_runtime()+8) != 0 { return -1; }
    let slot = gl_state()+((id-1)%GL_WORKERS)*32;
    if buffer_get(slot) != id || buffer_get(slot+16) == 0 { return -1; }
    // Joining one worker cannot hide a fatal exit in another. Only use a
    // blocking wait when no sibling can fail while this worker is parked.
    let base = gl_state();
    while buffer_get(slot+8) != 0 {
        var other = false;
        for i in GL_WORKERS {
            let peer = base+i*32;
            if peer != slot && buffer_get(peer+8) != 0 {
                gl_reap(peer,false);
                if buffer_get(peer+8) != 0 { other = true; }
            }
        }
        gl_reap(slot,!other);
        if buffer_get(slot+8) != 0 { gs_os_sleep_ms(1); }
    }
    buffer_set(slot+16,0);
    return 1;
}

// Queue header words: type plus one, lock, depth limit (zero means default),
// first slot, count, wake sequence. Type keys are zero-extended Wasm i32s.
fn gl_lock(base: i64, key: i64) -> i64 {
    for i in GL_QUEUES {
        let q = base+GL_BASE+i*GL_RING;
        let seen = buffer_cas(q,0,(key+1) as u64) as i64;
        if seen != 0 && seen != key+1 { continue; }
        if buffer_cas(q+8,0,1) != 0 {
            let start = view_now();
            var wait: i64[2] = [0,1000000];
            loop {
                let _ = view_futex(q+8,0,1,wait);
                if buffer_cas(q+8,0,1) == 0 { break; }
                if view_now()-start > 5000000000 { host_fail(); }
            }
        }
        return q;
    }
    host_fail();
    return 0;
}

fn gl_unlock(q: i64) {
    let _ = buffer_cas(q+8,1,0);
    var zero: i64[2] = [0;2];
    let _ = view_futex(q+8,1,1,zero);
}

export fn gl_qlimit(key: i64, limit: i64) -> i64 {
    if limit < 1 || limit > GL_DEPTH { return 0; }
    let q = gl_lock(gl_state(),key);
    buffer_set(q+16,limit);
    gl_unlock(q);
    return 1;
}

export fn gl_qput(key: i64, ptr: i64, len: i64) -> i64 {
    if len > GL_PACKET { return 0; }
    guest_check(ptr,len);
    let q = gl_lock(gl_state(),key);
    let count = buffer_get(q+32);
    let limit = buffer_get(q+16);
    if count == GL_DEPTH || (limit > 0 && count >= limit) { gl_unlock(q); return 0; }
    let p = q+64+((buffer_get(q+24)+count)%GL_DEPTH)*(GL_PACKET+8);
    buffer_set(p,len);
    store_copy(p+8,store_address(ptr),len);
    buffer_set(q+32,count+1);
    buffer_set(q+40,(buffer_get(q+40)+1)&0xffffffff);
    gl_unlock(q);
    var zero: i64[2] = [0;2];
    let _ = view_futex(q+40,1,1,zero);
    return 1;
}

export fn gl_qget(key: i64, timed: i64, ms: i64, meta: i64) -> i64 {
    guest_check(meta,12);
    let base = gl_state();
    let ctx = gl_runtime();
    let index = if buffer_get(ctx+8) == 0 { 0 } else { buffer_get(ctx+32) };
    let staging = base+4096+index*GL_PACKET;
    let start = view_now();
    let bound = if ms <= 0 { 0 } else if ms > 9223372036854 { 9223372036854775807 } else { ms*1000000 };
    loop {
        let q = gl_lock(base,key);
        let count = buffer_get(q+32);
        if count > 0 {
            let first = buffer_get(q+24);
            let slot = q+64+first*(GL_PACKET+8);
            let len = buffer_get(slot);
            store_copy(staging,slot+8,len);
            buffer_set(q+24,(first+1)%GL_DEPTH);
            buffer_set(q+32,count-1);
            gl_unlock(q);
            let ptr = if len > 0 { gl_packet(len) } else { 0 };
            guest_check(ptr,len);
            store_copy(store_address(ptr),staging,len);
            var header: u8[12] = [0;12];
            for i in 8 { header[i] = (ptr>>(8*i)) as! u8; }
            for i in 4 { header[8+i] = (len>>(8*i)) as! u8; }
            guest_store(meta,header);
            return 1;
        }
        let seen = buffer_get(q+40);
        gl_unlock(q);
        var ns: i64 = 50000000;
        if timed != 0 {
            let left = bound-(view_now()-start);
            if left <= 0 { return 0; }
            if left < ns { ns = left; }
        }
        var delay: i64[2] = [0,ns];
        let rc = view_futex(q+40,0,seen,delay);
        if rc == -110 { gl_check_workers(base); }
        else if rc != 0 && rc != -4 && rc != -11 { host_fail(); }
    }
}

export fn gl_qpoll(key: i64, meta: i64) -> i64 {
    return gl_qget(key,1,0,meta);
}
