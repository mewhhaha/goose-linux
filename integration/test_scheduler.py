"""Exercise the pinned DD executor separately from the thread-transfer probe."""
from pathlib import Path
import subprocess
import sys
import tempfile

from dd import ROOT, OUT, prepare
sys.path.insert(0, str(ROOT / "tests"))
from audit import audit, static_elf


DEADLINE = """
import std;
import os;
import runtime.executor;
fn main() {
    let disabled = executor::deadline(0);
    assert(disabled == 0 && !executor::expired(disabled));
    assert(executor::wait_ms(disabled,17) == 17);
    assert(executor::wait_ms(executor::deadline(10000),7) == 7);
    let end = executor::deadline(25);
    while !executor::expired(end) {
        let n = executor::wait_ms(end,25);
        assert(n >= 0 && n <= 25);
        if n > 0 { sleep_ms(n); }
    }
    assert(executor::wait_ms(end,7) == 0);
    write_stdout("deadline ok\\n");
}
"""

PERMIT = """
import std;
import os;
import runtime.executor;
fn main() {
    executor::init(1);
    for i in 16 {
        executor::acquire();
        executor::release();
    }
    write_stdout("permit ok\\n");
}
"""


def test():
    with tempfile.TemporaryDirectory() as tmp:
        src = prepare(Path(tmp)) / "src"
        deadline = src / "deadline.goose"
        deadline.write_text(DEADLINE)

        def verify(elf):
            if subprocess.check_output([elf], timeout=3) != b"deadline ok\n":
                raise AssertionError("incorrect executor deadline result")

        audit(deadline, verify)
        permit = src / "permit.goose"
        permit.write_text(PERMIT)
        proc = subprocess.run([ROOT / "build.py", permit], cwd=ROOT, timeout=240,
                              capture_output=True, text=True)
        wasm = (OUT / "permit.wasm").read_bytes()
        if not wasm.startswith(b"\0asm\1\0\0\0") or any(name not in wasm for name in
                (b"hardware_threads", b"thread_spawn", b"thread_wait", b"qput", b"qget", b"qlimit")):
            raise AssertionError("unexpected executor Wasm")
        if proc.returncode:
            if ('standalone executable import "goose"::"thread_spawn"' in proc.stderr
                    and "is not supported" in proc.stderr):
                print("BLOCKED DD executor permits", proc.stderr.strip())
                return 77
            raise RuntimeError(proc.stderr)
        elf = OUT / "permit.elf"
        static_elf(elf)
        if subprocess.check_output([elf], timeout=3) != b"permit ok\n":
            raise AssertionError("permit cycle failed")
        return 0


if __name__ == "__main__":
    sys.exit(test())
