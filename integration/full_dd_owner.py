"""Negative full-server control with the real same-memory read owner staged."""
import argparse
import sys
import os
from pathlib import Path
import subprocess
import tempfile

import dd
import full_dd
import sql_registration as owner


def check(checkout, strict):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        tree = full_dd.sources(work)
        elf = owner.build(work, checkout, tree)
        import dd_link
        owner.register(work, tree, elf)
        dd.bind_server_platform(tree)
        products = work/"toolchain/linux"
        p = subprocess.run([sys.executable,owner.__file__,work,tree],
                           cwd=dd.ROOT, capture_output=True, timeout=300,
                           env=dict(os.environ, BUILD_OUT=str(products), GOOSEW_DAEMON="0"))
        wasm = products/"dd_server.wasm"
        if not wasm.is_file():
            raise SystemExit(p.stderr[-2000:])
        with wasm.open("rb") as module:
            remaining = dd_link.imports(module)
        if remaining:
            raise SystemExit(f"unexpected residual SQL imports {remaining}")
        section, _, types = dd_link.check(wasm, {})
        stream = section(2)
        resolved = {}
        for _ in range(dd_link.unsigned(stream)):
            namespace, name = dd_link.vector(stream), dd_link.vector(stream)
            if (name.startswith(b"posix_") and name != b"posix_pin_cpu") or name == b"process_exit":
                raise ValueError(("residual platform import", name))
            if stream.read(1) != b"\0" or name in (b"dd_address", b"dd_copy_in", b"dd_copy_out", b"dd_completion_fd", b"dd_notify"):
                raise ValueError((namespace,name))
            signature = types[dd_link.unsigned(stream)]
            if namespace == b"env" and name in (b"gs_mul_add", b"gs_mul_addf", b"dd_guest_interrupt", b"posix_pin_cpu"):
                if name in resolved:
                    raise ValueError(name)
                resolved[name] = signature
        if resolved != {b"gs_mul_add": (b"|||",b"|"), b"gs_mul_addf": (b"}}}",b"}"),
                        b"dd_guest_interrupt": (b"~~",b""), b"posix_pin_cpu": (b"~",b"~")}:
            raise ValueError(resolved)
        marker = b'"env"::"dd_guest_reset" (FuncType { params: [I64, I64, I64, I64], results: [I64] }) is not supported'
        if not p.returncode or marker not in p.stderr or (products/"dd_server.elf").exists():
            raise SystemExit(f"expected full server blocker changed {p.stderr[-1000:]!r}")
        print("::warning::BLOCKED full DD after 22 SQL and both completion bindings", sorted(remaining), marker.decode())
        if strict:
            raise SystemExit(1)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--check-blocker", action="store_true")
    args = parser.parse_args()
    check(args.checkout, not args.check_blocker)
