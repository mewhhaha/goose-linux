// Exercise the full source registration through the real DD compiler,
// sync validator, submitter, core worker, response parser and queue.
import std;
import os;
import scriptw.compiler;
import scriptw.model;
import guest.dd_common;
import json;
import platform.http;
import guest.dd_http;
import guest.executor;
import scriptw.host;
import scriptw.storage;
import sqlite.host;
import platform.tcp;
import linux.completion;
import linux.poll;

fn prepare(key: i64, source: const u8[:], bindings: const u8[:] = "") {
    var out: u8[>..] = [];
    var logs: u8[>..] = [];
    var err: u8[>..] = [];
    assert(scriptw_compile(key,source,bindings,err));
    assert(dd_scriptw_step(key,"",0,out,logs,err) == -2);
    assert(script_keys[SYNC_LANE] == 0 && script_threads[SYNC_LANE] < 0);
}

fn main() {
    // Exercise the registered SQL address helper on a denied empty path.
    assert(sql_open("") == -1);
    executor::init(1);
    let fd = tcp::completion_fd();
    let source = "const state={n:0}; export default {fetch(req) { const a=new Uint8Array(2097152); if(state.n!==0 || a[2097151]!==0) return new Response('leak'); state.n=1; a[2097151]=1; return new Response('first'); }}";
    prepare(1,source);
    prepare(2,"export default {fetch(req) {return new Response('second');}}");
    var bindings: u8[>..] = [0];
    put_bytes_u32(bindings,"KV");
    prepare(3,"export default {async fetch(req,env) {return new Response(await env.KV.get('hello'));}}",bindings);
    var memory: u8[>..] = [1];
    put_bytes_u32(memory,"M");
    prepare(4,"export default {async fetch(req,env){const n=await env.M.get('entity2').atomic(tx=>{const v=tx.get('count'); tx.put('count',v+1); return v;}); return new Response(String(n));}}",memory);
    prepare(5,"export default {async fetch(req,env){return new Response(String(await env.M.get('entity2').read(tx=>tx.get('count'))));}}",memory);
    var request = HttpRequest {};
    var wire: u8[>..] = [];
    assert(scriptw_request(request,"GET","https://fixture.example.com/",wire));
    for i in 32 {
        let key = 1+(i/4)%2;
        let lane = i%2;
        assert(dd_scriptw_submit(lane,key,wire,0,executor::deadline(5000),false,StorageToken {}) == 0);
        assert(linux::wait_one(fd,linux::READ,5000) == linux::READ);
        assert(tcp::completion_fd() == fd);
        let reply, ok = qpoll<ScriptResult>();
        assert(ok && reply.lane == lane && (reply.op == -2 || reply.op == 5));
        var body: u8[>..] = [];
        var headers: u8[>..] = [];
        var status: i64 = 0;
        assert(scriptw_response(reply.data[..reply.first],status,headers,body,false));
        assert(status == 200);
        if key == 1 { assert(body[..] == "first"); } else { assert(body[..] == "second"); }
    }
    var err: u8[>..] = [];
    lookup(fd,wire);
    assert(!scriptw_compile(6,source,"",err) && err[..] == "new module requires a new generation");
    assert(core_threads[0] >= 0 && script_owners[0] == 0 && script_owners[1] == 0);
    join_script_executors();
    let old = inherited[1].native;
    assert(inherited[1].key == 2 && guest_index(old) >= 0);
    script_forget(2);
    assert(guest_index(old) < 0 && script_cache.modules.len == 4);
    for item,i in script_cache.modules {
        assert(inherited[i].key == item.key && inherited[i].native == item.native);
    }
    for entry in inherited { assert(entry.key != 2 && entry.native != old); }
    script_shutdown();
    for slot in guests { assert(slot.id == 0); }
    for entry in inherited { assert(entry.key == 0); }
    assert(script_cache.modules.len == 0);
    assert(completion::shutdown() == 0);
    write_stdout("registered core 32 replies\n");
}
