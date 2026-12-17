#!/usr/bin/env python3
"""Build a trusted Goose entry point as direct Wasm, then a static Linux ELF."""

import argparse
import hashlib
import importlib.util
import os
import platform
import subprocess
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = Path(os.getenv("BUILD_OUT", ROOT / "build")).resolve()
OPT = os.getenv("GOOSE_OPT", "-O2")
GOOSE = "goose-to-wasm-v2026.6-2-linux-x64"
REV = "5349e35a9270489c0b3c622598d2223ea6611d55"
ARCHIVES = [
    (f"https://github.com/mewhhaha/goose-to-wasm/releases/download/v2026.6-2/{GOOSE}.tar.gz",
     "657e8b1a0c5cda9d3ee6511df7162bd46efd991dbfda9a17d563f0ebea4c1228"),
    ("https://github.com/mewhhaha/wtime/releases/download/v0.14.0/"
     "wtime-aot-v0.14.0-x86_64-unknown-linux-gnu.tar.gz",
     "a644f9a08e5052436e789c1bdd5c9bfed0be24699f2f9012e5482bda67516e44"),
    (f"https://codeload.github.com/mewhhaha/wtime/tar.gz/{REV}",
     "dd5d4e6ed1918a6ac9756e7cc4f4fdc09e69db8e9ce9284234b0aae1efe2cb94"),
]


def unpack(stage):
    # Cache only the archives. Check each one again before running any code.
    for url, sha in ARCHIVES:
        path = OUT / (sha + ".tar.gz")
        if not path.exists():
            temp = stage / "download"
            subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", temp, url], check=True)
            if hashlib.sha256(temp.read_bytes()).hexdigest() != sha:
                raise SystemExit(f"SHA256 mismatch for {url}")
            temp.replace(path)
        if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            raise SystemExit(f"Corrupt archive. Remove {path} and retry.")
        with tarfile.open(path) as archive:
            members = archive.getmembers()
            if REV in url:
                members = [m for m in members if m.name.startswith(
                    (f"wtime-{REV}/src/", f"wtime-{REV}/scripts/"))]
            archive.extractall(stage, members=members, filter="data")


def install_runner_bindings(wtime_root):
    """Extend a disposable, verified wtime source tree before building its linker."""
    aot = wtime_root / "src/aot"
    backend = aot / "x64_process.goose"
    text = backend.read_text()
    for marker, addition in [
        ('name == "wt_ctl" ||', ' name == "gl_ignore_pipe" || name == "gl_adopt" || name == "gl_supply" || name == "gl_abandoned" || name == "gl_receive" || name == "gl_reap_adopted" || name == "gl_sndbuf" || name == "gl_ofd" || name == "gl_shared" || name == "gl_region_copy" ||'),
        ('else if name == "sys_fcntl" { process_syscall(a, 72, 3, 0); }',
         '\n    else if name == "sys_ofd_fcntl" { process_syscall(a, 72, 3, 4); }'),
        ('else if name == "sys_fstat" { process_syscall(a, 5, 2, 2); }',
         """
    else if name == "gl_frame_address" {
        x64_mov_rm(a,true,RAX,RSP,8);
        x64_add_rr(a,true,RAX,R12);
        host_return(a,1,true);
    }
    else if name == "sys_gl_sendmsg" { process_syscall(a,46,3,2); }
    else if name == "sys_gl_recvmsg" { process_syscall(a,47,3,2); }
    else if name == "sys_gl_pin" { process_syscall(a, 203, 3, 4); }
    else if name == "sys_gl_map" { process_syscall(a, 9, 6, 0); }
    else if name == "gl_runtime" {
        x64_mov_rm(a,true,RAX,R15,SAVED_CTX);
        x64_add_ri(a,true,RAX,960);
        host_return(a,0,true);
    }
    else if name == "gl_slot" {
        x64_mov_rm(a,true,RAX,R15,SAVED_CTX);
        x64_add_ri(a,true,RAX,1016);
        host_return(a,0,true);
    }"""),
    ]:
        if text.count(marker) != 1:
            raise SystemExit("unexpected private x64 process ABI")
        text = text.replace(marker, marker + addition)
    child = "    support_leave(a);"
    if text.count(child) != 1:
        raise SystemExit("unexpected private call frame")
    text = text.replace(child, child + """
    if name == "thread_spawn" && a.gl_restart >= 0 {
        let parent = x64_new_label(a);
        x64_test_rr(a,true,RAX,RAX);
        x64_jcc(a,CC_NE,parent);
        x64_mov_rr(a,true,RSP,R15);
        x64_mov_mi32(a,true,R15,1016,0);
        x64_jmp(a,a.gl_restart);
        x64_bind(a,parent);
    }""")
    # The process ABI carries values in 64-bit stack slots. Permit float
    # bits only for the two exact FMA aliases. Keep all other checks.
    for old, new in [
        ("let slices = argc - ty.len1;", "let fused = gl_fma_binding(m,imp).len != 0;\n    let slices = argc - ty.len1;"),
        ("if k != wtype::ValKind.I64 && (i < slices", "if !fused && k != wtype::ValKind.I64 && (i < slices"),
        ("if k != wtype::ValKind.I32 && k != wtype::ValKind.I64 { x64_jmp(a, fail);",
         "if !fused && k != wtype::ValKind.I32 && k != wtype::ValKind.I64 { x64_jmp(a, fail);"),
    ]:
        if text.count(old) != 1:
            raise SystemExit("unexpected x64 process call ABI")
        text = text.replace(old, new)
    backend.write_text(text + (ROOT / "support/fma_x64.goose").read_text()
                       + (ROOT / "support/affinity.goose").read_text()
                       + (ROOT / "support/scheduler_x64.goose").read_text())
    # The pinned x64 launcher's context is 1024 bytes. Reserve its last
    # word for private mapping metadata and 960..999 for workers. Assert the layout on each build.
    host = (aot / "x64_host.goose").read_text()
    if "OWNER_CONTROL: i32 = 944;" not in host or "1016" in host:
        raise SystemExit("unexpected private context layout")
    # Match the same signature at admission, support selection and binding.
    for file, edits in {
        "standalone_imports.goose": [
            ('if group == "env" && process_import(name) {',
             'if (group == "env" && process_import(name)) || gl_binding(m, imp).len != 0 {'),
        ],
        "x64_asm.goose": [
            ('platform_call: i64 = -1,', 'platform_call: i64 = -1, gl_restart: i64 = -1,'),
        ],
        "x64_codegen.goose": [
            ('let entry_lbl = x64_new_label(a);', """let entry_lbl = x64_new_label(a);
    if !cdylib {
        for imp in m.imports {
            if gl_binding(m,imp) == "gl_spawn" { a.gl_restart = x64_new_label(a); break; }
        }
    }"""),
            ('if process && (process_import(name) ||',
             'if process && (name == "gl_expire" || name == "gl_pin_cpu" || name == "gl_fma64" || name == "gl_fma32" || name == "gl_spawn" || name == "gl_wait" || name == "gl_qput" || name == "gl_qget" || name == "gl_qpoll" || name == "gl_qlimit" || process_import(name) ||'),
            ('process_primitive(a, wdec::mod_slice(lib, imp.name_span),',
             'if wdec::mod_slice(lib, imp.name_span) == "gl_packet" { gl_packet_call(a,m,functions,code.failure); continue; }\n            process_primitive(a, wdec::mod_slice(lib, imp.name_span),'),
            ('let command = if thread >= 0', """x64_mov_mi32(a,true,R15,960,0);
    x64_mov_mi32(a,true,R15,968,0);
    if a.gl_restart >= 0 { x64_bind(a,a.gl_restart); }
    let command = if thread >= 0"""),
            ('if command >= 0 { x64_ret(a); x64_bind(a,command); }',
             'if command >= 0 { x64_ret(a); x64_bind(a,command); }\n    gl_dispatch(a,m,func_lbls,trap_lbl,exit_lbl);'),
            ('x64_add_ri(a, true, R14, 1024);      // globals at R14',
             'x64_add_ri(a, true, R14, 1024);      // globals at R14\n    x64_mov_mi32(a,true,R15,1016,0);'),
            ('&& mod_name == "env" && process_import(name) { return true; }',
             '&& ((mod_name == "env" && process_import(name)) || gl_binding(m, imp).len != 0) { return true; }'),
            ('if wdec::mod_slice(m, imp.module_span) == "env" && process_import(wdec::mod_slice(m, imp.name_span)) {',
             'if (wdec::mod_slice(m, imp.module_span) == "env" && process_import(wdec::mod_slice(m, imp.name_span))) || gl_binding(m, imp).len != 0 {'),
            ('if wdec::mod_slice(m, imp.module_span) != "env" || wdec::mod_slice(m, imp.name_span) != name { continue; }',
             'if gl_binding(m, imp) != name && (name == "gl_expire" || name == "gl_pin_cpu" || name == "gl_fma64" || name == "gl_fma32" || wdec::mod_slice(m, imp.module_span) != "env" || wdec::mod_slice(m, imp.name_span) != name) { continue; }'),
        ],
    }.items():
        path = aot / file
        source = path.read_text()
        for marker, replacement in edits:
            if source.count(marker) != 1:
                raise SystemExit(f"unexpected x64 import resolver in {file}")
            source = source.replace(marker, replacement)
        path.write_text(source)
    with (aot / "support/runner.goose").open("ab") as runner:
        runner.write((ROOT / "support/fma.goose").read_bytes())
        runner.write((ROOT / "support/ofd.goose").read_bytes())
        runner.write((ROOT / "support/socket.goose").read_bytes())
        runner.write((ROOT / "support/reserve.goose").read_bytes())
        runner.write((ROOT / "support/shared.goose").read_bytes())
        runner.write((ROOT / "support/scheduler.goose").read_bytes())
        runner.write((ROOT / "support/executor.goose").read_bytes())


def build(stage, sources, native_runner=False, large_host=False, *, lower=None):
    install_runner_bindings(stage / f"wtime-{REV}")
    goosew = str(stage / GOOSE / "bin/goosew")
    bootstrap = str(stage / "wtime-aot")
    script = stage / f"wtime-{REV}/scripts/build.py"
    spec = importlib.util.spec_from_file_location("wtime_build", script)
    wtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wtime)
    # Large compiler hosts include DD's bundled Scriptw compiler. goosew
    # partitions memory64 virtual space into fixed allocation regions.
    if large_host:
        wtime.AOT_PAGES = "4194304"
        # Only the private build-time linker decodes the trusted DD host.
        # DD's own config_untrusted_worker and runtime limits stay intact.
        limits = stage / f"wtime-{REV}/src/types/features.goose"
        original = limits.read_text()
        field = "max_instructions: i64 = 10000000,"
        if original.count(field) != 1:
            raise SystemExit("unexpected private decoder configuration")
        limits.write_text(original.replace(field, "max_instructions: i64 = 16000000,"))

    cache = OUT / "cache"
    cache.mkdir(exist_ok=True)
    if native_runner:
        sources = [Path("store_runner.goose")]
    for source in sources:
        wasm = OUT / (source.stem + ".wasm")
        elf = OUT / (source.stem + ".elf")
        pages = "8388608" if native_runner else "1048576" if large_host else "65536"
        flags = ["--target", "wasm-direct", "--wasm-memory64", "--wasm-max-pages",
                 pages, "--cache-dir", str(cache), OPT, "-o", str(wasm)]
        if native_runner:
            wtime.build_linux_host(goosew, flags, memory_views=True)
        else:
            subprocess.run([goosew, source.resolve(), *flags], check=True)
        if lower is not None:
            raw = wasm.with_suffix(".raw.wasm")
            wasm.rename(raw)
            lower(raw, wasm)
        # This upstream helper creates a temporary linker with runner.goose
        # embedded. The release compiler alone cannot resolve wt_socket etc.
        wtime.link_linux_host(goosew, bootstrap, wtime.tool_digest(bootstrap),
                              cache, OPT, wasm, elf, "x64")
        print(elf)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--large-host", action="store_true",
                        help="use larger sparse regions for the trusted host and its build-time linker")
    parser.add_argument("--native-runner", action="store_true",
                        help="build the pinned Linux x64 wtime Store runner for trusted image tests")
    parser.add_argument("sources", nargs="*", type=Path)
    args = parser.parse_args()
    if args.native_runner and args.sources:
        parser.error("choose either a Store runner or application sources")
    if not args.sources and not args.native_runner:
        args.sources = [ROOT / "src/loopback.goose"]
    if OPT not in ("-O0", "-O2"):
        parser.error("GOOSE_OPT must be -O0 or -O2")
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        parser.error("this build requires Linux x86-64")
    if len({s.stem for s in args.sources}) != len(args.sources):
        parser.error("source basenames must be unique")
    OUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUT) as directory:
        stage = Path(directory)
        unpack(stage)
        build(stage, args.sources, args.native_runner, args.large_host)


if __name__ == "__main__":
    main()
