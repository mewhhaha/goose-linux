"""Pinned same-memory DD SQL provider and shared Linux registration."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

import dd
sys.path.insert(0, str(dd.ROOT / 'tests'))
from audit import check_trace, static_elf

OWNER = "e5d4d93e626390bf9604f33c00cb487ad1bab6ce"


def build(work, checkout, src, *, control=False, revision=OWNER):
    data = subprocess.check_output(["git", "-C", checkout, "archive", revision, "sqlite", "sqlite.goose",
                                    "tests/dd/sql_trace.goose", "tests/dd/points.goose",
                                    "tests/dd/callbacks.goose", "tests/dd/dispatch.goose", "tests/dd/native_lanes.goose",
                                    "tests/dd/group_source.py", "tests/dd/candidate.goose",
                                    "tests/dd/group_trace.goose", "tests/dd/mutations.goose",
                                    "tests/dd_dispatch.py", "tests/dd_lanes.py",
                                    "scripts/dd_registered.py", "scripts/dd_batch_stage.py",
                                    "tests/dd/cache.goose", "scripts/dd_cache_stage.py",
                                    "scripts/dd_relocate.py", "vendor/dd-abi",
                                    "scripts/dd_link.py", "scripts/dd_observer.py", "scripts/reference.sh"])
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(work, filter="data")
    catalog = dd.ROOT/"integration/sql_abi.tsv"
    if catalog.read_bytes() != (work/"vendor/dd-abi/sql_abi.tsv").read_bytes():
        raise ValueError("memory64 ABI mismatch")
    # L36 and the full host stay read-only. Allow control initialization
    # only on explicit init/start-save and retain the two reset-cut grants.
    fixture = work/"tests/dd/sql_trace.goose"
    trace = fixture.read_text()
    grants = ("ddsql::allow_writes = true;", "ddsql::allow_checkpoints = true;",
              'ddsql::allow_control_init = op == "init" || op == "start-save";')
    # Keep the startup fixture out of the read and control selectors.
    # Its four capabilities are tied to a distinct storage invocation.
    # The standalone scoped-read probe belongs to the storage-only
    # selector too. Never copy its diagnostic entry into the server.
    start = "fn measured_read(" if "fn measured_read(" in trace else "fn startup("
    startup = trace[trace.index(start):trace.index("fn main()")]
    capabilities = (*grants[:2],"ddsql::allow_control_init = true;","ddsql::allow_storage_init = true;")
    if [startup.count(g) for g in capabilities] != [1,1,1,1] or trace.count("ddsql::allow_") != 12:
        raise ValueError("review storage grants")
    entry = '    if argv.len >= 3 && argv[1] == "disposable-storage" { startup(argv[..]); return; }'
    if trace.count(entry) != 1:
        raise ValueError("review startup entry")
    trace = trace.replace(startup,"").replace(entry,"")
    if [trace.count(g) for g in grants] != [4,3,1]:
        raise ValueError("review owner write policy")
    cut = trace.index('    if argv.len == 4 && argv[1] == "disposable-write"')
    prefix, rest = trace[:cut], trace[cut:]
    if [prefix.count(g) for g in grants] != [2,2,1]:
        raise ValueError("review control grants")
    for grant in grants:
        rest = rest.replace(grant,"")
        if not control:
            prefix = prefix.replace(grant,"")
    fixture.write_text(prefix+rest)
    # The sibling owns SQL, signature checks and intrinsic lowering. Supply
    # this checkout's pager sources, tools and Linux runner to that build.
    (work/"vendor/goose-linux").symlink_to(dd.ROOT)
    tools = work/"toolchain/linux"
    tools.mkdir(parents=True)
    for path in dd.OUT.glob("*.tar.gz"):
        (tools/path.name).symlink_to(path)
    (work/"out").mkdir()
    trace = work/"calls"
    opt = os.environ.get("GOOSE_OPT","-O2")
    assert opt in ("-O0","-O2")
    subprocess.run(["strace","-f","-qq","-s","1024","-e","trace=execve,execveat,open,openat,openat2",
                    "-o",trace,sys.executable,"scripts/dd_link.py",src,opt], cwd=work,
                   env=dict(os.environ, GOOSEW_DAEMON="0"), check=True, timeout=180)
    names = check_trace(trace)
    elf = work/"out/dd-sql"
    static_elf(elf)
    sys.path.insert(0,str(work/"scripts"))
    import dd_link
    assert set(dd_link.CATALOG_TYPES) == dd_link.BOUND and len(dd_link.BOUND) == 22
    dd_link.check(elf.with_suffix(".unlinked.wasm"), {n: dd_link.CATALOG_TYPES[n] for n in dd_link.BOUND})
    dd_link.check(elf.with_suffix(".wasm"), {})
    print("SQL owner", revision, sorted(names), "registered",len(dd_link.BOUND))
    return elf


def register(work, tree, elf):
    """Apply the exact SQL provider validated by build() to full DD."""
    import dd_link
    shutil.copytree(work/"sqlite", tree/"sqlite", dirs_exist_ok=True)
    shutil.copy2(work/"sqlite.goose", tree)
    shutil.copytree(dd.ROOT/"src/linux", tree/"linux")
    dd_link.bind_guest(elf.with_suffix(".unlinked.wasm"), tree/"sqlite/host.goose")


def link(work, tree):
    """Run the verified memory64 lowering before the standard Linux linker."""
    import dd_link
    import build as host
    host.OUT = work/"toolchain/linux"
    with tempfile.TemporaryDirectory(dir=host.OUT) as tmp:
        stage = Path(tmp)
        host.unpack(stage)
        host.build(stage, [tree/"dd_server.goose"], large_host=True, lower=dd_link.intrinsics)


if __name__ == "__main__":
    work, tree = map(Path, sys.argv[1:])
    sys.path.insert(0,str(work/"scripts"))
    sys.path.insert(0,str(dd.ROOT))
    link(work, tree)
