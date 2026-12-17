"""Stage pinned DD modules for a standalone direct worker build. No source edits upstream."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build"
REV = "ca6dff2f2a5a09cafd2ce8e27f53ab5fccdcbeae"
SHA = "abc1b96ae7ce0fb84e089784c224b0df8a245bd7c0c85ed899104c989a560f67"
SQLITE_PIN = "dbe93e56f897e47c2c8084ce982a833032fb070b"


def unpack_dd(stage):
    OUT.mkdir(exist_ok=True)
    path = OUT / "dd.tar.gz"
    if not path.exists():
        tmp = stage / "dd.tar.gz"
        subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", tmp,
                        f"https://codeload.github.com/mewhhaha/dd/tar.gz/{REV}"], check=True)
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != SHA:
            raise SystemExit("unverified DD source")
        shutil.move(tmp, path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA:
        raise SystemExit("unverified DD archive")
    with tarfile.open(path) as a:
        a.extractall(stage, filter="data")
    return stage / f"dd-{REV}"


def install_completion(src):
    """Bind only the two verified DD declarations in a disposable source tree."""
    for path, declaration, binding in (
        ("runtime/notify.goose", 'extern fn dd_notify() = "dd_notify";',
         'fn dd_notify() { assert(completion::signal() == 0); }'),
        ("platform/tcp.goose", 'extern fn completion_fd() -> i64 = "dd_completion_fd";',
         'fn completion_fd() -> i64 { let fd = completion::descriptor(); assert(fd >= 0); return fd; }'),
    ):
        target = src / path
        original = target.read_text()
        if original.count(declaration) != 1:
            raise ValueError(f"DD completion ABI changed in {path}")
        target.write_text(original.replace(declaration, "import linux.completion;\n"+binding))


def install_tcp(src):
    (src / "linux").symlink_to(ROOT / "src/linux")
    bind_server_platform(src)


def bind_server_platform(src):
    """For a staged command with this revision of src/linux already present."""
    process = src / "platform/process.goose"
    text = process.read_text()
    for old, new in (
        ('extern fn install_signals() = "posix_signals";',
         'import linux.termination;\nfn install_signals() { termination::install(); }'),
        ('extern fn interrupted() -> bool = "posix_interrupted";',
         'fn interrupted() -> bool { termination::requested() }'),
        ('extern fn exit(code: i64) = "process_exit";',
         'fn exit(code: i64) { termination::terminate(code); }'),
    ):
        if text.count(old) != 1:
            raise ValueError("DD process ABI changed")
        text = text.replace(old, new)
    process.write_text(text)
    tcp = src / "platform/tcp.goose"
    old = tcp.read_text()
    tcp.write_text(old[:old.index("// The native layer")] +
                   (ROOT / "integration/tcp.goose").read_text() + "\n" +
                   old[old.index("// A queued"):])
    install_completion(src)


def prepare(stage):
    dd = unpack_dd(stage)
    src = dd / "src"
    install_tcp(src)
    shutil.copyfile(ROOT / "integration/dd_host.goose", src / "dd_host.goose")

    # The pinned tree imports the Scriptw compiler and DD's storage singleton
    # even for the interpreted path. Select only the interpreter functions and
    # inject the prevalidated module handle in place of its registry lookup.
    wasm = src / "dd_wasm.goose"
    w = wasm.read_text()
    worker = (src / "dd_worker.goose").read_text()
    invoke = worker[worker.index("fn rt_run_wasm"):worker.index("fn ws_register")]
    invoke = (invoke[:invoke.index("    var w =")] + invoke[invoke.index("    var doc:"):])
    invoke = invoke.replace("idx: i64", "module_id: wrt::ModuleHandle").replace("w.wasm_module", "module_id")
    header = worker[worker.index("fn worker_header_valid"):worker.index("fn scriptw_response(")]
    wasm.write_text(w[:w.index("import scriptw.host")] + "import json;\nimport base64;\nimport platform.http;\n" +
                    w[w.index("var g_pool_wasm"):w.index("fn scriptw_compile")] +
                    w[w.index("const DD_LOG"):w.index("// Only the bounded host cache")] + header + invoke)
    package_sources(src, worker)
    return dd


def package_sources(src, worker):
    """Select the offline package-deploy path and server's pure Wasm parser."""
    import re
    cli = (src / "dd_cli.goose").read_text()
    package = cli[cli.index("        if cmd_idx + 2 >= argc", cli.index('if cmd[..] == "deploy"')):]
    package = (package[:package.index('            else if fl[..] == "--assets-dir"')] +
               '            else { exit(2); }\n            j += 1;\n        }\n' +
               package[package.index("        var file_bytes:"):package.index("        if assets_dir.len > 0")] +
               package[package.index("        var body: u8[>..] = [];", package.index("        let is_wasm_file")):
                       package.index("        finish_deploy(")])
    package = package.replace("var filter = AssetFilter {};", "").replace("process::exit", "exit")
    (src / "dd_package.goose").write_text("""import std;
import os;
import json;
import base64;
import dd_common;
fn main() {
    let argc = arg_count();
    let cmd_idx: i64 = 1;
    var cmd: u8[>..] = [];
    arg(cmd_idx, cmd);
    if cmd[..] != "package-deploy" { exit(2); }
""" + package + '    write_stdout(body);\n    write_stdout("\\n");\n}\n')

    server = (src / "dd_server.goose").read_text()
    deploy = server[server.index("fn handle_deploy_request"):server.index("fn handle_mint_token")]
    parse = deploy[deploy.index("    var doc:"):deploy.index("    if is_public_endpoint {\n        var cap_err")]
    parse = re.sub(r"send_error\(cidx, ERR_BAD_REQUEST, (.*?), is_head, req.keep_alive\);", r"err_out.append(\1);", parse)
    parse = parse.replace("return;", "return false;")
    guest = worker[worker.index("    // Detect pure Wasm worker"):worker.index("    var scriptw = false;", worker.index("    // Detect pure Wasm worker"))]
    reply = deploy[deploy.index('    resp_body.append('):deploy.index('    send_json(cidx, 200, resp_body')]
    route = server[server.index("fn extract_public_worker_from_host"):server.index("fn route_public")]
    route = route.replace("g_srv.public_base_domain[..]", '"fixture.test"')
    response = worker[worker.index("fn decode_response("):worker.index("// --- Invoke a worker's wake")]
    entry = (ROOT / "integration/deploy.goose").read_text()
    for key, code in [("// DD_PARSE", parse), ("// DD_MODULE", guest), ("// DD_REPLY", reply)]:
        if entry.count(key) != 1 or not code.strip():
            raise ValueError(key)
        entry = entry.replace(key, code)
    (src / "deploy.goose").write_text(entry + route + response)
