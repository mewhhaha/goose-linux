"""Negative full-server control with the real same-memory read owner staged."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import dd
import full_dd
import test_sql_owner as owner


def check(checkout, strict):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        tree = full_dd.sources(work)
        elf = owner.build(work, checkout, tree)
        import dd_link
        shutil.copytree(work/"sqlite", tree/"sqlite", dirs_exist_ok=True)
        shutil.copy2(work/"sqlite.goose", tree)
        shutil.copytree(dd.ROOT/"src/linux", tree/"linux")
        dd_link.bind_guest(elf.with_suffix(".unlinked.wasm"), tree/"sqlite/host.goose")
        products = work/"toolchain/linux"
        p = subprocess.run([dd.ROOT/"build.py", "--large-host", tree/"dd_server.goose"],
                           cwd=dd.ROOT, capture_output=True, timeout=300,
                           env=dict(os.environ, BUILD_OUT=str(products), GOOSEW_DAEMON="0"))
        wasm = products/"dd_server.wasm"
        if not wasm.is_file():
            raise SystemExit(p.stderr[-2000:])
        with wasm.open("rb") as module:
            remaining = dd_link.imports(module)
        expected = {n: dd_link.CATALOG_TYPES[n] for n in owner.UNBOUND}
        if remaining != expected:
            raise SystemExit(f"unexpected residual SQL imports {remaining}")
        marker = b'"env"::"dd_db_checkpoint" (FuncType { params: [I64], results: [I64] }) is not supported'
        if not p.returncode or marker not in p.stderr or (products/"dd_server.elf").exists():
            raise SystemExit(f"expected full server blocker changed {p.stderr[-1000:]!r}")
        print("::warning::BLOCKED full DD after 14 source bindings", sorted(remaining), marker.decode())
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
