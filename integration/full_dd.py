"""Materialize the actual DD server tree and check the full direct link gate."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from dd import OUT, ROOT, unpack_dd
from sql_abi import check as check_sql

SCRIPTW = "cb962733e4f40def15579b6a2e6d3d95ac45300f"
DIGEST = "836c4efae609a4bff5a58fbf4290801073ee5f4162d8fee6ea07c93d68f19892"


def sources(work):
    dd = unpack_dd(work)
    path = OUT / (DIGEST+".tar.gz")
    if not path.exists():
        tmp = work / "compiler.tar.gz"
        subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", tmp,
                        f"https://codeload.github.com/mewhhaha/scriptw/tar.gz/{SCRIPTW}"], check=True)
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != DIGEST:
            raise SystemExit("unverified Scriptw compiler")
        shutil.move(tmp, path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != DIGEST:
        raise SystemExit("bad Scriptw compiler archive")
    subprocess.run([sys.executable, "scripts/prepare-scriptw.py", path, SCRIPTW], check=True, cwd=dd)
    # build.py resolves the entry path. Dereference the relative links
    # together to preserve module resolution against the patched compiler.
    tree = work / "server"
    shutil.copytree(dd / f"out/scriptw-{SCRIPTW}", tree)
    return tree


def check(strict):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        tree = sources(work)
        products = work / "products"
        products.mkdir()
        for path in OUT.glob("*.tar.gz"):
            (products / path.name).symlink_to(path)
        p = subprocess.run([ROOT / "build.py", "--large-host", tree / "dd_server.goose"], cwd=ROOT,
                           capture_output=True, timeout=300,
                           env=dict(os.environ, BUILD_OUT=str(products), GOOSEW_DAEMON="0"))
        marker = b'"env"::"sql_open" (FuncType { params: [I64, I64], results: [I64] }) is not supported'
        wasm = products / "dd_server.wasm"
        if wasm.is_file():
            check_sql(wasm, tree)
        if p.returncode == 0:
            if not strict:
                raise SystemExit("link blocker changed. Replace the negative control with a full server gate")
            print("linked full server. Runtime conformance still required")
            return
        if (not wasm.exists() or wasm.read_bytes()[:8] != b"\0asm\1\0\0\0" or
                (products / "dd_server.elf").exists() or marker not in p.stderr):
            raise SystemExit(p.stderr[-2000:])
        print("::warning::BLOCKED full DD server", wasm.stat().st_size, "Wasm bytes", marker.decode())
        if strict:
            raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-blocker", action="store_true")
    check(not parser.parse_args().check_blocker)
