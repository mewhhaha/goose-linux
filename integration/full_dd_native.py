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
import test_event as ev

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


def run_probe(stage):
    elf = stage/"probe.elf"
    native_audit.static_elf(elf)
    with ev.adopt_orphans(), subprocess.Popen([elf], cwd=stage, env={}, start_new_session=True,
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        try:
            out, err = p.communicate(timeout=30)
        finally:
            joined = ev.drain_group(p)
    if joined or p.returncode or err or out != b"registered core 32 replies\n":
        raise AssertionError((joined, p.returncode, out, err))
    print(out.decode().strip(), "no remaining children")


def check(checkout, strict):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        tree = full_dd.sources(work)
        elf = owner.build(work, checkout, tree)
        owner.register(work, tree, elf)
        dd.bind_server_platform(tree)
        trace = work/"compile.trace"
        start = time.monotonic()
        p = subprocess.run(["strace", "-qq", "-f", "-e", "trace=execve,execveat,open,openat,openat2",
                            "-s", "1024", "-o", trace, sys.executable, dd.ROOT/"integration/full_guest.py", work, tree],
                           cwd=dd.ROOT, capture_output=True, timeout=400, env=dict(os.environ, GOOSEW_DAEMON="0"))
        stage = work/"guest"
        lines = [line for line in p.stderr.decode().splitlines() if line.startswith("unbound ")]
        expected = [f"unbound env.{name} FuncType {{ params: [{', '.join(['I64']*n)}], results: [{ret}] }}"
                    for name, (n, ret) in MISSING.items()]
        if p.returncode != 4 or (stage/"native.elf").exists() or sorted(lines) != sorted(expected):
            raise SystemExit(f"full server blocker changed, require review {p.returncode} {p.stderr[-2400:]!r}")
        tools = native_audit.check_compiler(trace)
        imports(stage/"native.wasm", MISSING)
        imports(stage/"ready.wasm", {})
        print(f"registered cold builds {time.monotonic()-start:.3f}s", sorted(tools))
        run_probe(stage)
        print("::warning::BLOCKED full native DD after SQL, completion and guest registration", ", ".join(MISSING))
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
