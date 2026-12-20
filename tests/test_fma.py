"""Differential raw IEEE results from a static direct ELF and the stock libm."""
import ctypes
import itertools
import os
from pathlib import Path
import random
import struct
import subprocess
import tempfile
import time

from audit import ROOT, audit


def cases(width, fraction, bias):
    sign = 1 << (width-1)
    one = bias << fraction
    half = (bias-1) << fraction
    inf = sign-(1 << fraction)
    normal = 1 << fraction
    # Exact cancellation below the precision of an intermediate product,
    # halfway cases in each direction, underflow and rescued overflow.
    yield one+1, one-2, sign | one
    yield inf-1, one+normal, sign | (inf-1)
    for x in range(4):
        yield one+x, one, (bias-fraction-1) << fraction
        yield x | sign, half, 0
        yield 1, half, normal-1-x
    edge = [0, 1, 2, normal-1, normal, normal+1, half, one-1, one, one+1,
            inf-1, inf, inf+1, inf+(normal >> 1)+7]
    yield from itertools.product(edge+[v | sign for v in edge], repeat=3)
    rnd = random.Random(0xFA00+width)
    for _ in range(10000):
        yield tuple(rnd.getrandbits(width) for _ in range(3))
        # Force heavy cancellation at varied scales and random signs.
        x = rnd.randrange(normal, inf-normal)
        y = rnd.randrange(0, normal)
        yield x, one+y, sign | (x+rnd.randrange(0, normal))
        yield one+y, one-y, sign | one


def oracle(width):
    double = width == 64
    real = ctypes.c_double if double else ctypes.c_float
    bits = struct.Struct("<Q" if double else "<I")
    value = struct.Struct("<d" if double else "<f")
    lib = ctypes.CDLL("libm.so.6")
    fused = lib.fma if double else lib.fmaf
    fused.argtypes = [real]*3
    fused.restype = real
    frac, bias = (52,1023) if double else (23,127)
    inf = (2*bias+1) << frac
    quiet = inf | (1 << (frac-1))
    for xyz in cases(width,frac,bias):
        args = [value.unpack(bits.pack(v))[0] for v in xyz]
        raw = bits.unpack(value.pack(fused(*args)))[0]
        # C permits a different payload/sign. Require our specified quiet NaN.
        if raw & ((1 << (width-1))-1) > inf:
            raw = quiet
        yield xyz, raw


def verify(elf):
    libc = ctypes.CDLL("libc.so.6")
    libc.gnu_get_libc_version.restype = ctypes.c_char_p
    version = libc.gnu_get_libc_version()
    if version not in (b"2.39", b"2.41", b"2.44"):
        raise RuntimeError(f"unreviewed glibc {version!r}")
    wasm = elf.with_suffix(".wasm").read_bytes()
    assert b"\x03env\x0ags_mul_add\x00" in wasm and b"\x03env\x0bgs_mul_addf\x00" in wasm
    rows = list(zip(oracle(64),oracle(32),strict=True))
    # A multiply rounded before adding -1 returns zero for both triples.
    assert rows[0][0][1] == 0xb970000000000000 and rows[0][1][1] == 0xa8800000
    wire = b"".join(struct.pack("<QQQIII",*d[0],*s[0]) for d,s in rows)
    start = time.perf_counter()
    p = subprocess.run([elf], input=wire, capture_output=True, env={}, timeout=30)
    elapsed = time.perf_counter()-start
    assert (p.returncode,p.stderr,len(p.stdout)) == (0,b"",12*len(rows)), (p.returncode,p.stderr,len(p.stdout))
    for pair, result in zip(rows,struct.iter_unpack("<QI",p.stdout),strict=True):
        for (xyz,expected),actual in zip(pair,result,strict=True):
            if actual != expected:
                raise AssertionError(([hex(v) for v in xyz],hex(expected),hex(actual)))
    print(f"glibc {version.decode()} fma/fmaf {len(rows)} pairs in {elapsed:.3f}s including process and pipes")


def reject():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for archive in (ROOT/"build").glob("*.tar.gz"):
            (folder/archive.name).symlink_to(archive)
        src = folder/"wrong.goose"
        src.write_text('import std;\nextern fn wrong(x: i64, y: i64, z: i64) -> i64 = "gs_mul_add";\n'
                       'fn main() { assert(wrong(1,2,3) == 5); }\n')
        p = subprocess.run([ROOT/"build.py",src],cwd=ROOT,capture_output=True,timeout=180,
                           env=dict(os.environ,BUILD_OUT=tmp,GOOSEW_DAEMON="0"))
        marker = b'"env"::"gs_mul_add" (FuncType { params: [I64, I64, I64], results: [I64] }) is not supported'
        assert p.returncode and marker in p.stderr and not src.with_suffix(".elf").exists(), p.stderr[-600:]


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    audit("src/fma_probe.goose", verify)
    reject()
