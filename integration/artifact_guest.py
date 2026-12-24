"""Current DD's compiler exports immutable module images before executor fork."""
import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import dd
from event_loop import block, cut, replace


def bind_artifacts(host, owner):
    owner = cut(owner, "fn dd_guest_open(", "fn open_guest(")
    owner = replace(owner, "fn dd_guest_read(", "fn read_guest(")
    owner = replace(owner, "fn dd_guest_step(", "fn step_guest(")
    owner += (dd.ROOT/"integration/artifact_owner.goose").read_text()
    declarations = block(host, "extern fn dd_guest_enabled", "root struct ScriptIO")
    signatures = re.findall(r"extern (fn dd_guest_\w+\(.*?\)(?: -> (?:i64|bool))?) =", declarations)
    if len(signatures) != 8 or any(s not in owner.replace("image: i64 = 0", "image: i64") for s in signatures):
        raise ValueError("unexpected DD artifact ABI")
    host = replace(host, declarations, owner+"\n")
    host = cut(host, "                let e = if native == 0 && dd_guest_enabled()", "                finish_turn(lane,io,out,e);",
               "                let e = script_execute(eng,module,lane,task.data[..],io,out,store,image,budget,task.warm,task);\n")
    return replace(host, "    while script_cache.modules.len >= SCRIPT_MODULES", """    assert(native > 0);
    for pid in core_threads { assert(pid < 0); }
    while script_cache.modules.len >= SCRIPT_MODULES""")


def compile_worker(work, source, wtime, goosew, bootstrap, opt):
    """Build only a trusted DD host. Never expose the temporary pointer linker."""
    import native_build
    import native_event
    import full_guest
    import build

    if opt not in ("-O0", "-O2"):
        raise ValueError(opt)
    tree = work/"wtime"
    src = work/"dd"
    for folder in ("scripts", "src"):
        shutil.copytree(wtime/folder, tree/folder, ignore=shutil.ignore_patterns("guest"))
    shutil.copytree(source, src, ignore=shutil.ignore_patterns("wtime"))
    dd.install_tcp(src)
    native_build.prepare_driver(src, tree)
    build.install_runner_bindings(tree)
    full_guest.install(tree, src, artifacts=True)
    cache_binding(tree)
    root = tree/"src"
    # This selector has no SQL grants. Only typed messages can cross the fork.
    storage = root/"scriptw/storage.goose"
    storage.write_text(block(storage.read_text(), "struct StorageToken", "struct StorageRow"))
    worker = block((src/"dd_worker.goose").read_text(), "fn scriptw_request(", "// --- Invoke a worker")
    worker = replace(worker, "if g_rt.dev_upload { 2 } else { 0 }", "0")
    artifact = root/"guest/dd_artifact.goose"
    code = cut(artifact.read_text(), "extern fn dd_artifact_id", "fn scriptw_emit(")
    code = cut(code, "// stdin carries", "fn scriptw_install(")
    code = code[:code.index("fn scriptw_prepare(")]
    code = replace(code, "import platform.crypto;", "")
    code = replace(code, "    var digest: u8[32] = [0;32];\n    if !webcrypto::digest(2,data[..end],digest) ||",
                   "    var digest: u8[>..] = [];\n    sha256_bytes(data[..end],digest);\n    if")
    artifact.write_text(code)
    shutil.copyfile(dd.ROOT/"integration/artifact_worker.js",root/"guest/worker.js")
    entry = dd.ROOT/"integration/artifact_worker.goose"
    (root/"guest/probe.goose").write_text(native_event.modules(entry.read_text()) + "\n" + worker)
    link_host(work, tree, goosew, bootstrap, opt, "guest/probe.goose")


def link_host(work, tree, goosew, bootstrap, opt, entry, *, lower=None):
    """Use the same guarded linker for a worker or a registered DD server."""
    if opt not in ("-O0", "-O2"):
        raise ValueError(opt)
    spec = importlib.util.spec_from_file_location("wt", tree/"scripts/build.py")
    wt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wt)
    cache = work/"cache"
    cache.mkdir(exist_ok=True)

    def flags(name):
        return ["--target","wasm-direct","--wasm-memory64","--wasm-fixed-regions","--wasm-max-pages","4194304",
                "--cache-dir",str(cache),opt,"-o",str(work/name)]

    wt.build_linux_host(str(goosew), flags("worker.wasm"), entry)
    if lower is not None:
        (work/"worker.wasm").replace(work/"unbound.wasm")
        lower(work/"unbound.wasm", work/"worker.wasm")
    wt.build_goose(str(goosew),"src/c_api_link.goose",flags("linker.wasm"))
    linker = work/"linker"
    subprocess.run([bootstrap,work/"linker.wasm","--backend","x64","-o",linker],check=True)
    linker.chmod(0o700)
    subprocess.run([linker,"--allow-files",".","--","worker.wasm","worker.elf"],cwd=work,check=True)
    elf = work/"worker.elf"
    linker.unlink()
    (work/"linker.wasm").unlink()
    elf.chmod(0o700)


def cache_binding(tree):
    """Restrict the private-file check to trusted DD server builds."""
    aot = tree/"src/aot"
    proc = aot/"x64_process.goose"
    proc.write_text(replace(proc.read_text(), 'name == "gl_interrupt" ||',
                            'name == "gl_private" || name == "gl_interrupt" ||'))
    runner = aot/"support/runner.goose"
    runner.write_text(runner.read_text() + (dd.ROOT/"integration/private_cache.goose").read_text())


if __name__ == "__main__":
    compile_worker(*[Path(arg).resolve() for arg in sys.argv[1:6]], sys.argv[6])
