"""Full DD link experiment. Resolve immutable Scriptw keys at the consuming core."""
from pathlib import Path
import re
import shutil
import sys

from dd import ROOT
from event_loop import block, cut, replace
import native_build
import native_event


def bind(host, *, artifacts=False):
    # The bundled DD interpreter uses a different Store revision. This
    # selector requires native instances, including synchronous validation.
    host = cut(host, "            wrt::store_init(s,eng);", "        let empty: wtype::Value",
               '            return wtype::err_new(wtype::ErrorKind.Host,"native guest required");\n        }\n')
    # A process must never use the supervisor's SQL registry or observer
    # tokens locally. Route all reads over the existing DD scheduler path.
    host = cut(host, "    pending_op: i64", "    native: i64")
    host = cut(host, "    kv: KvRows", "    scheduled_read: bool")
    host = cut(host, "    io.kv.count = 0;", "}\n\n// The Store here")
    host = cut(host, "        } else if io.pinned {", "        if local {", "        }\n")
    host = cut(host, "                io.pending_op = 0;", "                script_publish(lane,op,")
    host = cut(host, "            if op == 1 {\n                remember_kv", "            io.reply.append(reply.data);")
    host = cut(host, "            if io.pending_op == 1 {", "            io.reply.append(task.data);")
    host = cut(host, "    // A trap or deadline can interrupt", "    var op: i64 = -2;")
    host = replace(host, "        let first = memory && buf[ends[1]] == 'p';\n", "")
    # Only the scheduler can use the database handle or its version.
    # Memory still needs the expected revision to order release.
    host = replace(host, "    var msg = ScriptTask { lane: lane, key: key,",
                   "    let local_token = StorageToken { expected: token.expected, .. };\n"
                   "    var msg = ScriptTask { lane: lane, key: key,")
    host = replace(host, "deadline: deadline, token: token, ..", "deadline: deadline, token: local_token, ..")
    host = replace(host, "    if task.key == SCRIPTW_EVICT {\n",
                   "    assert(task.token.observer == -1 && task.token.version == -1);\n    if task.key == SCRIPTW_EVICT {\n")
    owner = (ROOT/"integration/guest_owner.goose").read_text()
    if artifacts:
        from artifact_guest import bind_artifacts
        host = bind_artifacts(host, owner)
    else:
        host = bind_legacy(host, owner)
    # Retain only the immutable module key in the request. A core can
    # receive several keys, and may evict a lane between requests.
    host = cut(host, "        if entry.native != 0 {", "        return true;\n    }\n    return false;\n}\n\nfn start_turn",
               "        assert(entry.native > 0);\n        script_cache.native_loads += 1;\n")
    host = replace(host, "if msg.native != 0 && lane != SYNC_LANE", "if lane != SYNC_LANE")
    host = replace(host, "        if task.native != 0 { io.native = task.native; }", """        assert(task.native == 0 && task.code_len == 0);
        if io.native == 0 { io.native = local_guest(task.key); }""")
    host = cut(host, "        let native = task.native;", "        while task.key == key {", """        assert(task.native == 0 && task.code_len == 0 && lane == SYNC_LANE);
        let native = local_guest(key);
        var module = wrt::ModuleHandle {};
""")
    # Closing a suspended instance also retires its continuation. Leaving
    # waiting set would feed the next fresh request into the resume branch.
    host = replace(host, "fn retire_native(io: ScriptIO&) {", """fn retire_native(io: ScriptIO&) {
    io.waiting = false;
    io.scheduled_read = false;
    io.fuel = 0;""")
    # Keep the generation's template references until the last join.
    drop = "    while script_cache.modules.len > 0 { script_remove(script_cache.modules.len-1); }"
    host = replace(host, drop, "")
    host = replace(host, "        script_threads[lane] = -1;\n    }\n}",
                   "        script_threads[lane] = -1;\n    }\n"+drop+"\n}")
    # Quiescence is enforced by the DD scheduler, after the last
    # continuation returns. Retain immutable code on failed staging.
    host = replace(host,"fn script_shutdown() {","fn join_script_executors() {")
    host = replace(host,drop,"""}

fn script_shutdown() {
    join_script_executors();
"""+drop)
    # A sync invocation can yield several times. Reap only on its terminal
    # result. The next validation must see the latest module set.
    host = replace(host, "    script_unpack(reply.message,a,b,c);", """    if reply.message.op < 0 {
        let stop = ScriptTask { key: -1, .. };
        script_send(SYNC_LANE,stop);
        thread_wait(script_threads[SYNC_LANE]);
        script_threads[SYNC_LANE] = -1;
        script_keys[SYNC_LANE] = 0;
    }
    script_unpack(reply.message,a,b,c);""")
    return host + """
fn local_guest(key: i64) -> i64 {
    for item in inherited {
        if item.key == key {
            let id = dd_guest_open(item.native,item.tag,"",0);
            assert(id > 0);
            return id;
        }
    }
    assert(false);
    return 0;
}
"""


def bind_legacy(host, owner):
    declarations = block(host, "extern fn dd_guest_interrupt", "root struct ScriptIO")
    signatures = re.findall(r"extern (fn dd_guest_\w+\(.*?\)(?: -> i64)?) =", declarations)
    if len(signatures) != 7 or any(s not in owner for s in signatures):
        raise ValueError("unexpected DD guest ABI")
    host = replace(host, declarations, owner+"\n")
    # Each generation must finish compiling before dispatching public
    # requests. Reject a mutable late load before changing any templates.
    host = replace(host, "    if bytes.len > SCRIPT_CODE_LIMIT", """    for pid in core_threads {
        if pid >= 0 { err.append("new module requires a new generation"); return false; }
    }
    if bytes.len > SCRIPT_CODE_LIMIT""")
    mode = block(host, "    var mode: u8[>..] = [];", "    var native: i64 = 0;")
    if host.count(mode) != 2:
        raise ValueError("review native mode")
    host = host.replace(mode, "")
    host = cut(host, "                let e = if native == 0 && mode", "                finish_turn(lane,io,out,e);",
               "                let e = script_execute(eng,module,lane,task.data[..],io,out,store,image,budget,task.warm,task);\n")
    host = replace(host, '    if mode[..] != "0" && !eng.modules[0].has_start &&',
                   '    if eng.modules[0].imports_len == 4 && !eng.modules[0].has_start &&')
    host = replace(host, "    script_cache.tick += 1;\n    script_cache.modules.push", """    if native <= 0 { err.append("native Scriptw module unavailable"); return false; }
    script_cache.tick += 1;
    script_cache.modules.push""")
    return host


def install(tree, src, *, artifacts=False):
    native_event.prepare_driver(tree, src)
    # The optimized host plus codecs exhausts the default 10M checks.
    # Budget one bounded 16M pass in the private host build tool only.
    linker = tree/"src/c_api_link.goose"
    linker.write_text(replace(linker.read_text(), "limits.max_instructions = 16000000;",
                              "limits.max_instructions = 16000000; limits.max_type_work = 16000000;"))
    root = tree/"src"
    dest = root/"guest"
    names = {p.stem for p in src.glob("*.goose")}
    def module(text):
        def local(m):
            name = m[1]
            if name.startswith("wtime."):
                name = name[6:]
            elif name in names:
                name = "guest."+name
            elif name in ("runtime.executor", "runtime.notify"):
                name = "guest."+name.split(".")[1]
            return "import "+name+";"
        return re.sub(r"import ([\w.]+);",local,text)

    if (src/"codecs").is_dir():
        shutil.copytree(src/"codecs",root/"codecs")
    for folder in ("platform", "sqlite", "scriptw", "linux"):
        # Current wtime has its own platform directory. Never overwrite or
        # rewrite any of the embedding library's modules.
        if not artifacts or folder != "platform":
            shutil.copytree(src/folder,root/folder)
            for file in (root/folder).rglob("*.goose"):
                file.write_text(module(file.read_text()))
            continue
        for source in (src/folder).rglob("*.goose"):
            dest_file = root/source.relative_to(src)
            if dest_file.exists():
                raise ValueError(f"duplicate module {dest_file}")
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            dest_file.write_text(module(source.read_text()))
    shutil.copyfile(src/"runtime/executor.goose",dest/"executor.goose")
    for file in src.glob("dd_*.js"):
        shutil.copyfile(file,dest/file.name)
    for file in src.glob("*.goose"):
        target = "dd_host.goose" if file.name == "dd_server.goose" else file.name
        (dest/target).write_text(module(file.read_text()))
    if (src.parent/"persistent-test").exists():
        import live_registered
        live_registered.install_workers(dest,src)
    host = root/"scriptw/host.goose"
    text = bind(host.read_text(), artifacts=artifacts)
    for marker in ("    script_cache.bytes.append(bytes);", "    let _ = script_cache.modules.pop();"):
        text = replace(text,marker,marker+"\n    refresh_templates();")
    host.write_text(text+"""
struct Template { key: i64 = 0, native: i64 = 0, tag: u64 = 0 }
var inherited: Template[8] = [Template {};8];

// A forget may be followed by a fork without an intervening compile.
// Never publish a retired native ID in that child's snapshot.
fn refresh_templates() {
    inherited = [Template {};8];
    for item,i in script_cache.modules {
        let slot = guest_index(item.native);
        assert(slot >= 0 && guests[slot].template && guests[slot].tag == item.tag);
        inherited[i] = Template { item.key,item.native,item.tag };
    }
}
""")


if __name__ == "__main__":
    work, src = map(Path, sys.argv[1:])
    sys.path.insert(0, str(work/"scripts"))
    import dd_link
    stage = work/"guest"
    stage.mkdir()
    native_build.compile_host(stage,False,server=src,lower=dd_link.intrinsics)
