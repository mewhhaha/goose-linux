"""Exercise the registered native guest and check the actual DD server link."""
import argparse
import os
from pathlib import Path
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


def check(checkout, strict, codecs, https, sockets):
    missing = MISSING if codecs is None else {k: v for k,v in MISSING.items() if not k.startswith("dd_encoder_")}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        tree = full_dd.sources(work)
        elf = owner.build(work, checkout, tree)
        owner.register(work, tree, elf)
        dd.bind_server_platform(tree)
        if codecs is not None:
            import codec_registration
            codec_registration.install(work, codecs, tree)
        if https is not None:
            import http_registration
            http_registration.install(work, https, tree)
            missing = {k: v for k,v in missing.items() if not k.startswith("http_")}
            if len(missing) != 5 or not all(k.startswith("evp_") for k in missing):
                raise ValueError("review WebCrypto inventory")
        if sockets:
            # Only the dedicated disposable entry receives write authority.
            (work/"socket-test").touch()
        trace = work/"compile.trace"
        start = time.monotonic()
        p = subprocess.run(["strace", "-qq", "-f", "-e", "trace=execve,execveat,open,openat,openat2",
                            "-s", "1024", "-o", trace, sys.executable, dd.ROOT/"integration/full_guest.py", work, tree],
                           cwd=dd.ROOT, capture_output=True, timeout=400, env=dict(os.environ, GOOSEW_DAEMON="0"))
        stage = work/"guest"
        lines = [line for line in p.stderr.decode().splitlines() if line.startswith("unbound ")]
        expected = [f"unbound env.{name} FuncType {{ params: [{', '.join(['I64']*n)}], results: [{ret}] }}"
                    for name, (n, ret) in missing.items()]
        if p.returncode != 4 or (stage/"native.elf").exists() or sorted(lines) != sorted(expected):
            raise SystemExit(f"full server blocker changed, require review {p.returncode} {p.stderr[:3200]!r}")
        tools = native_audit.check_compiler(trace)
        imports(stage/"native.wasm", missing)
        imports(stage/"ready.wasm", {})
        print(f"registered cold builds {time.monotonic()-start:.3f}s", sorted(tools))
        native_audit.static_elf(stage/"probe.elf")
        if sockets:
            import group_oracle
            group_oracle.prepare(work, checkout, owner.OWNER)
        test = "test_shard_sockets.py" if sockets else "registered_kv.py"
        subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -B "$@"',
                        "gate", dd.ROOT/"integration"/test,stage,tree],
                       cwd=work,check=True,timeout=240 if sockets else 100)
        print("::warning::BLOCKED full native DD after SQL, completion and guest registration", ", ".join(missing))
        if strict:
            raise SystemExit(1)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--check-blocker", action="store_true")
    parser.add_argument("codecs", type=Path, nargs="?")
    parser.add_argument("--https", type=Path)
    parser.add_argument("--sockets", action="store_true")
    args = parser.parse_args()
    if args.sockets and not args.check_blocker:
        parser.error("--sockets requires --check-blocker for the disposable fixture")
    if (args.https is not None or args.sockets) and args.codecs is None:
        parser.error("required: codecs checkout")
    if args.codecs is None and not args.check_blocker:
        parser.error("required: codecs checkout")
    if args.codecs is None:
        print("::notice::L51 encoder registration NOT RUN. Guest-only negative control.")
    if args.https is None:
        print("::notice::Managed HTTP registration NOT RUN. Use --https for the composed gate.")
    check(args.checkout, not args.check_blocker, args.codecs, args.https, args.sockets)
