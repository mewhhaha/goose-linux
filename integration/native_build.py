"""Private, transient direct linker for the pinned DD guest driver only."""
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

from dd import OUT, ROOT, REV
sys.path.insert(0, str(ROOT))
import build

WT = "b7bbde582cb0343fb404662cf60cf46708744858"
SHA = "f87b98eaee971505eb8068b0c09de28feec996050d3394bff3360b1635346512"


def prepare_driver(src, tree):
    # Keep the private native pointer resolver inside one audited build.
    # Start at the standalone _start export exactly once, with no DSO init.
    linker = tree / "src/c_api_link.goose"
    text = linker.read_text()
    text = text[:text.index("    for ex in m.exports")] + text[text.index("    check(wval::validate_"):]
    # Up to v0.18.52 the validator call here does not record operand widths, so
    # a dropped 128-bit call result shifted the values below it on the stack.
    text = text.replace("wval::validate_module(m,", "wval::validate_for_codegen(m,")
    if text.count("wval::validate_for_codegen(m,") != 1:
        raise ValueError("Review the validator call in c_api_link.goose")
    # Since v0.18.54 the linker also takes the step that compiles pieces.
    pieces = "fn x64_no_pieces(" in (tree / "src/aot/x64_codegen.goose").read_text()
    linker.write_text(text[:text.index("    // Only the public library")] + f'''
    check(waot::compile_x64_with_linker(m,false,true,NUMBERS,PROCESS,&pgo,out,
        "","",false,{"waot::x64_no_pieces," if pieces else ""}waot::c_binding));
    if !write_file_atomic(argv[2],out) {{ exit(1); }}
}}
''')
    dest = tree / "src/guest"
    shutil.copytree(src / "guest", dest)
    return dest


def adapt(src, tree, restart):
    dest = prepare_driver(src, tree)
    driver = dest / "driver.goose"
    text = driver.read_text()
    # Closed workers require no C callback or import dispatch. Their linker
    # has no definitions and the host rejects all imports and start sections.
    driver.write_text(text[:text.index('    let wasi =')] +
                      "    if l == 0 { dd_close(h); return 0; }\n" +
                      text[text.index("    // Only the immutable"):])
    shutil.copyfile(ROOT / "integration/native_dd.goose", dest / "native_dd.goose")
    shutil.copyfile(src / "runtime/executor.goose", dest / "executor.goose")
    for folder in ["platform", "linux"]:
        (tree / "src" / folder).symlink_to(src / folder)
    modules = ["dd_common", "dd_crypto", "dd_http", "dd_wasm", "deploy", "dd_host"]
    if restart:
        modules.extend(["sqlite", "restore"])
        (tree / "src/sqlite").symlink_to(src / "sqlite")
    for name in modules:
        filename = name + ".goose"
        text = (src / filename).read_text().replace("import wtime.", "import ")
        for module in modules:
            text = text.replace(f"import {module};", f"import guest.{module};")
        if name == "dd_host":
            text = text.replace("import runtime.executor;", "import guest.executor;")
            start = text.index("    if !live.control {")
            end = text.index("    let stop = linux::shutdown_fd();")
            if restart:
                text = ("import guest.restore;\n" + text[:start] +
                        '    if !live.control || !restore(live) { exit(2); }\n' + text[end:])
            else:
                text = text[:start] + '    if !live.control { exit(2); }\n' + text[end:]
            text = text.replace("rt_run_wasm(module_id, input,", "rt_run_wasm(live.guest, input,")
        if name == "dd_wasm":
            text = "import guest.native_dd;\n" + text
            text = text.replace("    var s = wrt::Store {};\n    let inst, e = wasm_start(s, id);",
                                """    if g_wtime.modules[id.index].imports_len != 0 || g_wtime.modules[id.index].has_start { return false; }
    var s = wrt::Store {};
    let inst, e = wasm_start(s, id);""")
            text = text.replace("if !found || mem.kind", "if !alloc || !fetch || !found || mem.kind")
            i = text.index("fn rt_run_wasm")
            text = text[:i] + text[i:].replace("module_id: wrt::ModuleHandle", "module_bytes: const u8[:]")
            text = text[:text.index("    var s = wrt::Store {};", i)] + "    let fetch = true;\n" + text[text.index("    var payload:", i):]
            text = text[:text.index("    let ptr = wasm_copy_in", i)] + """    var raw: u8[>..] = [];
    if !native_fetch(module_bytes,payload,raw) { return false; }
""" + text[text.index("    var pos: i64 = 0;", text.index("    let ptr = wasm_copy_in", i)):]
            if "imports_len != 0" not in text or "!alloc || !fetch" not in text:
                raise ValueError("closed worker constraints missing")
        (dest / filename).write_text(text)


def compile_host(work, restart, bridge=False, event=False, *, server=None, lower=None):
    dd = work / ("dd-"+REV)
    build.unpack(work)
    source = OUT / (SHA + ".tar.gz")
    if not source.exists():
        tmp = work / "source.tar.gz"
        subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", tmp,
                        f"https://codeload.github.com/mewhhaha/wtime/tar.gz/{WT}"], check=True)
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != SHA:
            raise ValueError("wtime archive mismatch")
        shutil.move(tmp, source)
    if hashlib.sha256(source.read_bytes()).hexdigest() != SHA:
        raise ValueError("unverified wtime")
    with tarfile.open(source) as a:
        a.extractall(work, members=[m for m in a if m.name.startswith(
            (f"wtime-{WT}/src/", f"wtime-{WT}/scripts/"))], filter="data")
    tree = work / ("wtime-"+WT)
    if server is not None:
        import full_guest
        prepare_driver(server, tree)
        build.install_runner_bindings(tree)
        full_guest.install(tree, server)
    else:
        adapt(dd / "src", tree, restart)
    if event:
        import native_event
        build.install_runner_bindings(tree)
        native_event.install(tree, work / "fixture/server")
    if bridge:
        from native_bridge import entry
        (tree / "src/guest/dd_host.goose").write_text(entry())
    spec = importlib.util.spec_from_file_location("wt", tree / "scripts/build.py")
    w = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(w)
    goosew = str(work / build.GOOSE / "bin/goosew")
    cache = work / "cache"
    cache.mkdir()

    def flags(name, pages):
        return ["--target", "wasm-direct", "--wasm-memory64", "--wasm-fixed-regions", "--wasm-max-pages", str(pages),
                "--cache-dir", str(cache), build.OPT, "-o", str(work/name)]

    w.build_linux_host(goosew, flags("native.wasm", 4194304), "guest/dd_host.goose")
    if server is not None:
        from event_loop import block
        wasm = (server/"dd_wasm.goose").read_text()
        compiler = block(wasm,"const READABLE_JS:","var g_pool_wasm") + block(wasm,"fn scriptw_compile(","const DD_LOG")
        compiler = compiler.replace('embed_file("dd_', 'embed_file("guest/dd_')
        request = block((server/"dd_worker.goose").read_text(),"fn scriptw_request(","// --- Invoke a worker\x27s fetch")
        storage = (server/"dd_storage.goose").read_text()
        from event_loop import replace
        worker = block(storage,"thread_fn sql_worker()", "var db_threads:")
        execute = block(worker,"        var rows: u8[>..] = [];", "        let token = if ok")
        storage_service = (ROOT/"integration/shard_owner.goose").read_text()
        storage_service = replace(storage_service, "        // Insert the pinned DD sql_worker execution block here.", execute)
        query = block((server/"dd_scheduler.goose").read_text(), '"SELECT value FROM worker_kv WHERE', '", p);')
        kv = 'const LOOKUP: const u8[:] = '+query+'";\n'+(ROOT/"integration/registered_kv.goose").read_text()
        probe = (ROOT/"integration/registered_guest.goose").read_text()
        if (server/"codecs").is_dir():
            # Select the identical provider for an independent entry.
            # Everything from track_encoding on needs DD's global socket table.
            dest = tree/"src/guest"
            service = (dest/"dd_encoding.goose").read_text().split("fn track_encoding(",1)[0]
            service = replace(service,"import guest.dd_conn;\n","")
            (dest/"dd_encoder_service.goose").write_text(service)
            probe = replace(probe, "    script_shutdown();", "    registered_encoding(fd);\n    script_shutdown();")
            probe += (ROOT/"integration/registered_encoding.goose").read_text()
        if (work.parent/"socket-test").exists():
            import socket_dispatch
            program = socket_dispatch.select(server, storage, query, request, compiler)
        else:
            program = probe+request+compiler+storage_service+kv
        if (work.parent/"callback-test").exists():
            import dd_registered
            from dd_batch_stage import dispatch
            program = dispatch(dd_registered.lanes(program,storage),server,ROOT/"integration/shard_sockets.goose")
        (tree/"src/guest/registered_guest.goose").write_text(program)
        w.build_linux_host(goosew, flags("probe.wasm", 4194304), "guest/registered_guest.goose")
        lower(work/"probe.wasm",work/"ready.wasm")
    if lower is not None:
        (work/"native.wasm").rename(work/"raw.wasm")
        lower(work/"raw.wasm", work/"native.wasm")
    w.build_goose(goosew, "src/c_api_link.goose", flags("linker.wasm", 4194304 if event or server is not None else w.AOT_PAGES))
    linker = work / "linker"
    subprocess.run([work / "wtime-aot", work / "linker.wasm", "--backend", "x64", "-o", linker], check=True)
    linker.chmod(0o700)
    if server is not None:
        subprocess.run([linker, "--allow-files", ".", "--", "ready.wasm", "probe.elf"], cwd=work, check=True)
        (work/"probe.elf").chmod(0o700)
    result = subprocess.run([linker, "--allow-files", ".", "--", "native.wasm", "native.elf"], cwd=work)
    if result.returncode:
        raise SystemExit(result.returncode)
    linker.unlink()
    (work / "linker.wasm").unlink()
    (work / "native.elf").chmod(0o700)


if __name__ == "__main__":
    if build.OPT not in ("-O0", "-O2") or os.getenv("GOOSEW_DAEMON") != "0":
        raise SystemExit("use test_native_dd.py")
    if sys.argv[2:] not in ([], ["--restart"], ["--bridge"], ["--event"]):
        raise SystemExit("unknown native fixture")
    compile_host(Path(sys.argv[1]).resolve(), sys.argv[2:] == ["--restart"], sys.argv[2:] == ["--bridge"], sys.argv[2:] == ["--event"])
