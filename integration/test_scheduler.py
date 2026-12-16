"""Exercise DD executor permits, typed lane transfers and shutdown."""
from pathlib import Path
import re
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


def lanes(src):
    """Keep DD's type keys, record ownership, branch routing and join loop."""
    storage = (src / "scriptw/storage.goose").read_text()
    host = (src / "scriptw/host.goose").read_text()
    token = storage[storage.index("struct StorageToken {"):storage.index("struct StorageRow {")]
    queues = host[host.index("const SCRIPTW_COLD"):host.index("extern fn dd_guest_interrupt")]
    state = host[host.index("var script_owners:"):host.index("var script_keys:")]
    state += host[host.index("var script_keys:"):].splitlines()[0] + "\n"
    close = host[host.index("    for lane in 9 {", host.index("fn script_shutdown()")):]
    entry = (ROOT / "integration/lanes.goose").read_text()
    entry = entry.replace("// DD_TYPES", token + queues + state)
    entry = entry.replace("    // DD_JOIN\n}", close.rstrip())
    path = src / "lanes.goose"
    path.write_text(entry)
    return path


def check_lanes(elf):
    # Independent process evidence. Track each child even if wait4 reaps
    # it before the worker handle is consumed by DD's shutdown loop.
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "parent"
        run = subprocess.run(["strace", "-qq", "-e", "clone,wait4,eventfd2,close,poll",
                              "-o", log, elf], timeout=15, capture_output=True, check=True)
        if run.stdout != b"288 replies, 32 expired, 3 joins\n" or run.stderr:
            raise AssertionError(run)
        trace = log.read_text()
        children = re.findall(r"^clone\(.*\) += (\d+)$", trace, re.M)
        reaped = re.findall(r"^wait4\(.*WEXITSTATUS\(s\) == 0.*\) += ([1-9]\d*)$", trace, re.M)
        event = re.search(r"^eventfd2\(.*\) += (\d+)$", trace, re.M)
        if len(children) != 3 or sorted(children) != sorted(reaped) or not event:
            raise AssertionError(trace[-1500:])
        if not re.search(rf"^close\({event[1]}\) += 0$", trace, re.M) or "poll(" not in trace:
            raise AssertionError("missing eventfd poll or close")
        print(run.stdout.decode().strip())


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
        audit(lanes(src), check_lanes)
        return 0


if __name__ == "__main__":
    sys.exit(test())
