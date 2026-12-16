"""Exercise the pinned DD executor separately from the thread-transfer probe."""
from pathlib import Path
import subprocess
import sys
import tempfile

from dd import ROOT, prepare
sys.path.insert(0, str(ROOT / "tests"))
from audit import audit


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
        def cycles(elf):
            if subprocess.check_output([elf], timeout=3) != b"permit ok\n":
                raise AssertionError("permit cycle failed")

        audit(permit, cycles)
        return 0


if __name__ == "__main__":
    sys.exit(test())
