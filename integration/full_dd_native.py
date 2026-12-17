"""Exercise the registered native guest and check the actual DD server link."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import dd
import full_dd
import native_audit
import sql_registration as owner

# All arguments are i64. The result is (), i32 or i64.
MISSING = {
    "http_perform": (11, "I64"), "http_size": (1, "I64"), "http_take": (3, ""),
    "http_authority": (4, "I64"), "http_cancel_set": (2, ""), "http_close": (0, ""),
    "evp_digest": (5, "I32"), "evp_hmac": (7, "I32"), "evp_gcm": (12, "I32"),
    "evp_pbkdf2": (8, "I32"), "evp_hkdf": (9, "I32"),
    "dd_encoder_new": (1, "I64"), "dd_encoder_write": (6, "I64"), "dd_encoder_drop": (1, ""),
}


def imports(module, missing):
    import dd_link
    section, _, types = dd_link.check(module, {})
    stream = section(2)
    expected = {name: (b"~"*size, {"I64": b"~", "I32": b"\x7f", "": b""}[result])
                for name, (size, result) in missing.items()}
    expected.update(gl_interrupt=(b"~", b"~"), thread_spawn=(b"\x7f~\x7f\x7f", b"~"))
    for _ in range(dd_link.unsigned(stream)):
        namespace, name = dd_link.vector(stream), dd_link.vector(stream).decode()
        if stream.read(1) != b"\0":
            raise ValueError(name)
        signature = types[dd_link.unsigned(stream)]
        if name in expected:
            if signature != expected.pop(name) or namespace != (b"goose" if name == "thread_spawn" else b"env"):
                raise ValueError((namespace, name, signature))
        elif name.startswith(("dd_", "http_", "evp_")) and name != "dd_guest_interrupt":
            raise ValueError(("unbound external", name))
    if expected:
        raise ValueError(("missing imports", expected))


# Keep the exact L70 control in sql_registration. The ordinary paired
# server uses the indexed owner. Historical negative controls stay pinned.
INDEXED = "80d881be842827508e49fe9587f4e00c6d9c0988"
# Paired performance builds only. Preserve the existing conformance pins.
PROFILE_SQLITE = "0b59d9ec11bb390b5074ac09f254c8b7a99b222d"


def check(args, revision, save=None, *, read_build=None):
    if read_build is not None:
        assert revision in (INDEXED,PROFILE_SQLITE) and save is None
        assert args.persist and args.deployment

    checkout, codecs, https = args.checkout, args.codecs, args.https
    sockets, callbacks = args.sockets, args.callbacks
    exercise, persist = args.exercise_js or args.deployment, args.persist
    missing = MISSING if codecs is None else {k: v for k,v in MISSING.items() if not k.startswith("dd_encoder_")}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        tree = full_dd.sources(work)
        elf = owner.build(work, checkout, tree, revision=revision)
        owner.register(work, tree, elf)
        dd.bind_server_platform(tree)
        if codecs is not None:
            import codec_registration
            codec_registration.install(work, codecs, tree)
        if https is not None:
            import http_registration
            http_registration.install(work, https, tree, exercise, extended=args.exercise_js)
            missing = {k: v for k,v in missing.items() if not k.startswith("http_")}
            if len(missing) != 5 or not all(k.startswith("evp_") for k in missing):
                raise ValueError("review WebCrypto inventory")
            missing = {}
        if sockets:
            # Only the dedicated disposable entry receives write authority.
            (work/"socket-test").touch()
        if persist:
            import live_registered
            (work/"persistent-test").touch()
            live_registered.install(tree)
            if revision == INDEXED or read_build is not None:
                import read_cost
                live_registered.install_snapshot(tree)
                read_cost.install_scope(tree)
                if read_build is None or read_build.variant in ("candidate","timed","direct","direct-timed","direct-keys","direct-rows","direct-rows-map","direct-rows-map-phases","direct-rows-phases","direct-rows-cost","direct-keys-cost","direct-keys-timed","direct-keys-counted"):
                    import js_strings
                    js_strings.install(tree)
                    if read_build is not None and read_build.variant.startswith("direct"):
                        js_strings.direct(tree)
                        if read_build.variant.startswith("direct-keys"):
                            js_strings.repeated(tree)
                        if read_build.variant.startswith("direct-rows"):
                            import row_snapshot
                            row_snapshot.install(tree)
                            if read_build.variant.startswith("direct-rows-map"):
                                import snapshot_map
                                snapshot_map.install(tree)
                            if read_build.variant.endswith("-phases"):
                                import vm_phases
                                vm_phases.install(tree, "map" in read_build.variant)
                        if read_build.variant.endswith("-cost"):
                            import row_cost
                            row_cost.install(tree,read_build.variant == "direct-rows-cost")
                if read_build is not None and read_build.variant in ("timed","timed-before","direct-timed","direct-keys-timed","direct-keys-counted"):
                    import read_profile
                    read_profile.install(tree)
                    if read_build.variant == "direct-keys-counted":
                        read_profile.key_counts(tree)
            if exercise:
                http_registration.wire_store(work,tree)
            live_registered.watch_sql(tree)
        if callbacks:
            (work/"callback-test").touch()
        trace = work/"compile.trace"
        start = time.monotonic()
        p = subprocess.run(["strace", "-qq", "-f", "-e", "trace=execve,execveat,open,openat,openat2",
                            "-s", "1024", "-o", trace, sys.executable, dd.ROOT/"integration/full_guest.py", work, tree],
                           cwd=dd.ROOT, capture_output=True, timeout=400, env=dict(os.environ, GOOSEW_DAEMON="0"))
        stage = work/"guest"
        lines = [line for line in p.stderr.decode().splitlines() if line.startswith("unbound ")]
        expected = [f"unbound env.{name} FuncType {{ params: [{', '.join(['I64']*n)}], results: [{ret}] }}"
                    for name, (n, ret) in missing.items()]
        if not missing:
            if p.returncode or lines or not (stage/"native.elf").is_file():
                raise SystemExit(f"full link failed {p.returncode} {p.stderr[-3200:]!r}")
        elif p.returncode != 4 or (stage/"native.elf").exists() or sorted(lines) != sorted(expected):
            raise SystemExit(f"full server blocker changed, require review {p.returncode} {p.stderr[:3200]!r}")
        tools = native_audit.check_compiler(trace)
        imports(stage/"native.wasm", missing)
        imports(stage/"ready.wasm", {})
        print(f"registered cold builds {time.monotonic()-start:.3f}s", sorted(tools))
        native_audit.static_elf(stage/"probe.elf")
        if not missing:
            server = stage/"native.elf"
            native_audit.static_elf(server)
            fingerprint = sha256(server.read_bytes()).hexdigest()
            help_text = subprocess.run([server,"--","--help"],cwd=work,env={},capture_output=True,
                                       timeout=15,check=True)
            assert not help_text.stderr and help_text.stdout.startswith(b"Usage: dd_server "),help_text
            print("PASS full static DD ELF --help, empty environment", flush=True)
            if read_build is not None:
                # The isolated performance selector has no release status.
                # Never reach it from the normal conformance CLI or CI.
                with server.open("rb") as src, read_build.output.open("xb") as out:
                    shutil.copyfileobj(src,out)
                read_build.output.chmod(0o700)
                print("PERFORMANCE ONLY", read_build.variant, fingerprint,
                      "signed deployment and conformance NOT RUN")
                return
            if persist:
                subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -B "$@"',
                                "gate", dd.ROOT/"integration/live_registered.py",server],
                               cwd=work,check=True,timeout=180)
            if exercise:
                http_registration.exercise_js(work,server,persist=persist, deployment=args.deployment)
            assert sha256(server.read_bytes()).hexdigest() == fingerprint
            print("Unchanged registered DD server SHA256",fingerprint,flush=True)
            if save:
                shutil.copy2(server,save/revision)
                assert sha256((save/revision).read_bytes()).hexdigest() == fingerprint
                if revision == INDEXED:
                    subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -uB "$@"',
                                    "memory",dd.ROOT/"integration/memory_contract.py",args.read_cost.resolve(),
                                    save/INDEXED],cwd=work,check=True,timeout=150)
                    subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -uB "$@"',
                                    "transfer",dd.ROOT/"integration/test_snapshot_transfer.py",args.read_cost.resolve(),
                                    save/INDEXED],cwd=work,check=True,timeout=100)
                    subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -uB "$@"',
                                    "reads",dd.ROOT/"integration/read_cost.py",args.read_cost.resolve(),
                                    save/owner.OWNER,save/INDEXED],cwd=work,check=True,timeout=480)
        if sockets or callbacks:
            import group_oracle
            group_oracle.prepare(work, checkout, revision)
        test = "test_shard_sockets.py" if sockets else "registered_kv.py"
        if callbacks:
            test = "test_callbacks.py"
        subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -B "$@"',
                        "gate", dd.ROOT/"integration"/test,stage,tree],
                       cwd=work,check=True,timeout=240 if sockets or callbacks else 100)
        if not missing:
            print("PASS registered DD link and independent probe")
            return
        print("::warning::BLOCKED full native DD after SQL, completion and guest registration", ", ".join(missing))
        if not args.check_blocker:
            raise SystemExit(1)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--check-blocker", action="store_true")
    parser.add_argument("--read-cost",type=Path,metavar="STOCK_DD")
    parser.add_argument("codecs", type=Path, nargs="?")
    parser.add_argument("--https", type=Path)
    mode = parser.add_mutually_exclusive_group()
    fixture = parser.add_mutually_exclusive_group()
    fixture.add_argument("--exercise-js",action="store_true")
    fixture.add_argument("--deployment",action="store_true")
    for name in ("--sockets","--callbacks","--persist"):
        mode.add_argument(name, action="store_true")
    args = parser.parse_args()
    if args.deployment and not args.persist:
        parser.error("--deployment requires --persist")
    if args.https is not None and args.check_blocker:
        parser.error("the composed gate requires a successful link. Remove --check-blocker")
    if (args.https is not None or args.sockets) and args.codecs is None:
        parser.error("required: codecs checkout")
    if (args.sockets or args.exercise_js or args.callbacks or args.persist) and args.https is None:
        parser.error("required: --https checkout")
    if args.codecs is None and not args.check_blocker:
        parser.error("required: codecs checkout")
    if args.codecs is None:
        print("::notice::L51 encoder registration NOT RUN. Guest-only negative control.")
    if args.https is None:
        print("::notice::Managed HTTP registration NOT RUN. Use --https for the composed gate.")
    if args.read_cost:
        if not args.deployment:
            parser.error("--read-cost requires --persist --deployment")
        from test_handoff import STOCK
        if sha256(args.read_cost.read_bytes()).hexdigest() != STOCK:
            parser.error("unexpected stock DD digest")
        with tempfile.TemporaryDirectory() as tmp:
            for pin in (owner.OWNER,INDEXED):
                check(args,pin,Path(tmp))
    else:
        if args.deployment:
            print("::notice::L79 matched stock read cost NOT RUN. Supply --read-cost STOCK_DD.")
        check(args,INDEXED if args.https and not args.exercise_js else owner.OWNER)
