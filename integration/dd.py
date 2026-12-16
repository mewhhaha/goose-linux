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


def prepare(stage):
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
    dd = stage / f"dd-{REV}"
    src = dd / "src"
    (src / "linux").symlink_to(ROOT / "src/linux")
    shutil.copyfile(ROOT / "integration/dd_host.goose", src / "dd_host.goose")
    tcp = src / "platform/tcp.goose"
    old = tcp.read_text()
    tcp.write_text(old[:old.index("// The native layer")] +
                   (ROOT / "integration/tcp.goose").read_text() + "\n" +
                   old[old.index("// A queued"):old.index("// Drain notifications")])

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
    return dd
