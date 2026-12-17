"""Insert clock marks in DD's generated standalone source or a fresh native copy."""
from pathlib import Path
import subprocess
import sys

DD = "2ee9304f0a3d877faef578594060a46b8b577e1a"


def edit(path, anchor, value):
    code = path.read_text()
    if code.count(anchor) != 1:
        raise ValueError((path.name, anchor, code.count(anchor)))
    path.write_text(code.replace(anchor, value))


def mark(path, anchor, label, after=False, value="clock_ns()"):
    # A single write. The event-loop owner is waiting for its one child.
    line = f'''if true {{
        let l90_tick = {value};
        var l90_msg: u8[>..] = [];
        l90_msg.append("L90 {label} ");
        format_int(l90_msg,l90_tick);
        l90_msg.push('\\n');
        write_stderr(l90_msg[..]);
    }}'''
    edit(path, anchor, anchor+"\n    "+line if after else line+"\n    "+anchor)


def add(root, standalone):
    guest = root/"guest" if standalone else root
    server = guest/("dd_host.goose" if standalone else "dd_server.goose")
    worker = guest/"dd_worker.goose"
    art = guest/"dd_artifact.goose"
    host = root/"scriptw/host.goose"
    mark(server, "process::install_signals();", "main")
    mark(server, "rt_restore_from_storage();", "restore")
    mark(server, "rt_expire_temporary_workers();\n    init_fetches();", "restored")
    mark(server, "write_stderr(startup_msg[..]);", "banner")
    mark(worker, "if !ctrl_load_active_deployments(g_storage, res)", "lookup")
    mark(worker, "if !rt_prepare_worker(candidate, wname,", "prepare")
    mark(worker, "if !scriptw_prepare(scriptw_id,", "artifact")
    mark(worker, "if !scriptw_run(SYNC_LANE, scriptw_id,", "executor")
    mark(worker, "let moff, mlen = rt_push_str(server_modules_json);", "executed")
    mark(host, "let rc = dd_scriptw_submit(lane,key,data,status,0,warm,StorageToken {});", "submit")
    mark(host, "if script_threads[lane] < 0 { script_threads[lane] = thread_spawn(script_thread,lane); }", "spawn")
    mark(host, "script_send(lane,msg);", "send")
    mark(host, "let reply = qget<SyncResult>();", "received", True)
    mark(host, "script_unpack(reply.message,a,b,c);", "unpack")
    mark(art, "if !sw::compile_dd_worker_js(", "js")
    mark(art, "if bytes.len > SCRIPT_CODE_LIMIT", "validate")
    mark(art, "native = dd_guest_open(0,tag,bytes,0,0);", "codegen")
    mark(art, "put_u32_le(out,bytes.len as! u32);", "serialize")
    mark(art, "if data.len <= ARTIFACT_HEADER", "install")
    mark(art, "let n: i64 = get_u32_le(data,32);", "verified")
    mark(art, "native = dd_guest_open(0,tag,data[ARTIFACT_HEADER+n..end],0,1);", "loaded", True)
    mark(art, "if native == 0 && required", "image_bytes", value="end-ARTIFACT_HEADER-n")
    mark(art, "if native == 0 && required", "wasm_bytes", value="n")
    mark(art, "else { script_publish(key,data[ARTIFACT_HEADER..ARTIFACT_HEADER+n],native,tag); }" if standalone
         else "script_publish(key,data[ARTIFACT_HEADER..ARTIFACT_HEADER+n],native,tag);", "published", True)
    if standalone:
        mark(art,"let hit = cache && read_artifact", "read")
        mark(art,"let worker = thread_spawn(compile_artifact);", "compile")
        mark(art,"thread_wait(worker);", "compiled", True)
        mark(art,"sha256_bytes(artifact,digest);", "seal")
        mark(art,"artifact.append(digest);", "sealed", True)
        mark(art,"if cache && !write_file_atomic", "persist")
    else:
        mark(art,"if script_cache.artifact_dir.len > 0", "read")
        mark(art,"let fd = dd_compile_worker(request[..]);", "compile")
        mark(art,"if result[0] == 0", "compiled")
        mark(art,"var checksum: u8[32]", "seal")
        mark(art,"out.append(checksum);", "sealed", True)
        mark(art,"if path.len > 0 && !write_file_atomic", "persist")


def stage(dd, dest, mode):
    if subprocess.check_output(["git","-C",dd,"rev-parse","HEAD"],text=True).strip() != DD:
        raise ValueError("wrong DD checkout")
    if dest.exists() or mode not in ("native","standalone"):
        raise ValueError("expected a fresh destination and native or standalone")
    subprocess.run(["git","clone","-q","--no-local","--no-checkout",dd,dest],check=True)
    subprocess.run(["git","-C",dest,"checkout","-q","--detach",DD],check=True)
    if mode == "native":
        add(dest/"src",False)
    else:
        hook = dest/"experiments/standalone/stage.py"
        anchor = "    digest = hashlib.sha256(opt.encode())"
        # Insert before the normal build fingerprint, after DD staging.
        edit(hook,anchor,"    import runpy\n    runpy.run_path("+repr(str(Path(__file__).resolve()))+
             ")['add'](tree/'src',True)\n"+anchor)


if __name__ == "__main__":
    stage(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3])
