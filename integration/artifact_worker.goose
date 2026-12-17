// One immutable generation. Only the trusted build supplies worker source.
// No files, module images or deployment requests are accepted over HTTP.
import std;
import os;
import json;
import guest.dd_artifact;
import guest.abi;
import dd_common;
import dd_crypto;
import dd_http;
import platform.http;
import scriptw.host;
import scriptw.storage;
import runtime.executor;
import linux.completion;
import linux.poll;
import linux.tcp;
import linux.fd;
import linux.file;

extern fn gl_private(fd: i64, directory: i64) -> i64;
import linux.termination;

fn prepare(source: const u8[:]) -> bool {
    var artifact: u8[>..] = [];
    sha256_bytes(source,artifact);
    var err: u8[>..] = [];
    if !scriptw_emit(source,"","",true,artifact,err) {
        write_stderr(err);
        return false;
    }
    var checksum: u8[>..] = [];
    sha256_bytes(artifact,checksum);
    artifact.append(checksum);
    // A corrupted artifact must never reach the native loader.
    let last = artifact.len-1;
    artifact[last] ^= 1;
    assert(!scriptw_install(1,artifact[..32],artifact[..],true,true));
    artifact[last] ^= 1;
    if !scriptw_install(1,artifact[..32],artifact[..],true,true) { return false; }
    let item = script_cache.modules[0];
    assert(item.native > 0);
    assert(dd_guest_open(item.native,item.tag,"",0,1) == 0);
    assert(dd_guest_read(item.native,guest::COPY_IMAGE,0,[]) == -1);
    let child = dd_guest_open(item.native,item.tag,"",0,0);
    assert(child > 0 && dd_guest_step(child,guest::COPY_IMAGE,0,0,[]) == -1);
    dd_guest_close(child);
    assert(dd_guest_step(child,guest::COPY_IMAGE,0,0,[]) == -1);
    return true;
}

fn dispatch(req: const HttpRequest&, response: u8[>..]&) -> bool {
    var url: u8[>..] = [];
    url.append("http://fixture.local");
    url.append(req.target[..]);
    var wire: u8[>..] = [];
    if !scriptw_request(req,req.method[..],url[..],wire) { return false; }
    var result: u8[>..] = [];
    var logs: u8[>..] = [];
    var errors: u8[>..] = [];
    let op = dd_scriptw_step(0,1,wire,0,false,result,logs,errors);
    if op != -2 && op != 5 {
        // This fixture grants no storage, streaming or outbound services.
        // Retire any suspended continuation before the next request.
        script_evict(0);
        return false;
    }
    var status: i64 = 0;
    var headers: u8[>..] = [];
    var body: u8[>..] = [];
    if !scriptw_response(result[..],status,headers,body,false) { return false; }
    http_write_response(status,"",headers,body,req.method[..] == "HEAD",false,response);
    return true;
}

fn exchange(fd: i64) {
    var request = HttpRequest {};
    var input: u8[>..] = [];
    var output: u8[>..] = [];
    let end = executor::deadline(5000);
    var chunk: u8[4096] = [0;4096];
    while input.len < 65536 && !executor::expired(end) {
        let mask = linux::wait_one(fd,linux::READ,executor::wait_ms(end,5000));
        if mask == linux::INTR { continue; }
        if mask <= 0 { return; }
        let n = linux::read(fd,chunk[..]);
        if n == linux::INTR || n == linux::AGAIN { continue; }
        if n <= 0 { return; }
        input.append(chunk[..n]);
        let parsed = http_parse_request(input,32768,request);
        if parsed == 0 { continue; }
        if parsed == 1 && input.len <= 65536 {
            if !dispatch(request,output) { http_write_response(502,"","","",false,false,output); }
        }
        break;
    }
    if output.len == 0 { http_write_response(400,"","","",false,false,output); }
    var sent: i64 = 0;
    while sent < output.len && !executor::expired(end) {
        let mask = linux::wait_one(fd,linux::WRITE,executor::wait_ms(end,5000));
        if mask == linux::INTR { continue; }
        if mask <= 0 { return; }
        let n = linux::write(fd,output[sent..]);
        if n == linux::INTR || n == linux::AGAIN { continue; }
        if n <= 0 { return; }
        sent += n;
    }
}

fn main() {
    let argv = args();
    if argv.len == 2 && argv[1] == "--check-cache" {
        var dir = linux::Directory {};
        assert(linux::directory(".",dir) == 0);
        var file = linux::File {};
        assert(linux::open_readonly(dir,"artifact",file) == 0);
        if gl_private(dir.handle-1,1) == 1 && gl_private(file.handle-1,0) == 1 { write_stdout("private"); }
        assert(linux::close(file) == 0 && linux::close(dir) == 0);
        return;
    }
    termination::install();
    executor::init(1);
    assert(completion::descriptor() >= 0);
    if !prepare(embed_file("guest/worker.js")) { exit(1); }
    let listener = linux::listen(linux::LOOPBACK,0,8);
    assert(listener >= 0);
    var line: u8[>..] = [];
    format(line,"127.0.0.1:",linux::local_port(listener),"\n");
    write_stdout(line);
    flush_stdout();
    while !termination::requested() {
        let mask = linux::wait_one(listener,linux::READ,100);
        if mask == 0 || mask == linux::INTR { continue; }
        assert(mask == linux::READ);
        let fd = linux::accept(listener);
        if fd == linux::AGAIN || fd == linux::INTR { continue; }
        assert(fd >= 0);
        exchange(fd);
        assert(linux::close(fd) == 0);
        assert(completion::descriptor() >= 0);
    }
    script_shutdown();
    assert(linux::close(listener) == 0);
    assert(completion::shutdown() == 0);
}
