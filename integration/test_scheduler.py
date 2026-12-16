"""Exercise DD executor permits, typed lane transfers and shutdown."""
from pathlib import Path
import os
import re
import select
import signal
import subprocess
import sys
import tempfile

from dd import ROOT, prepare
from scriptw import stage
sys.path.insert(0, str(ROOT / "tests"))
from audit import audit
from test_dd import children
from test_threads import footprint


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
    entry = stage(src, (ROOT / "integration/lanes.goose").read_text())
    # Observe the interrupt callback separately from queue expiry.
    marker = 'if kind == wrt::HOST_INTERRUPT {\n        if executor::expired(io.deadline) {'
    if entry.count(marker) != 1:
        raise AssertionError("DD interrupt callback changed")
    entry = entry.replace(marker, marker + '\n            write_stdout("interrupted\\n");')
    path = src / "lanes.goose"
    path.write_text(entry)
    return path


EXPECTED = (b"interrupted\nResourceLimit: Scriptw deadline exceeded\nTrap: unreachable\n"
            b"288 replies, 32 expired, 2 recoveries, 3 joins\n")


def supervise(elf, lost):
    # Only the owner may manage permits. Its supervisor replaces the
    # complete failed pool, so no orphan or stale permit can cross runs.
    with subprocess.Popen([elf, "supervised"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        try:
            samples = []
            for _ in range(2):
                if not select.select([p.stdout], [], [], 15)[0] or p.stdout.readline() != b"settled\n":
                    raise AssertionError("guest barrier timeout")
                pids = sorted(map(int, children(p)))
                if len(pids) != 3:
                    raise AssertionError(pids)
                if lost:
                    pid = pids[0]
                    fd = os.pidfd_open(pid)
                    try:
                        if not os.path.samefile(f"/proc/{pid}/exe", elf):
                            raise AssertionError("unexpected guest owner")
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                    finally:
                        os.close(fd)
                    out, err = p.communicate(b"lost\n", timeout=5)
                    if (p.returncode, out, err) != (1, b"", b"Host: host failure\n"):
                        raise AssertionError((p.returncode, out, err))
                    break
                samples.append({pid: footprint(pid) for pid in [p.pid, *pids]})
                p.stdin.write(b"continue\n")
                p.stdin.flush()
            else:
                before, after = samples
                for pid, (rss, files) in before.items():
                    end, count = after[pid]
                    if files != count or end-rss > 16384 or end > 131072:
                        raise AssertionError(samples)
                out, err = p.communicate(timeout=10)
                if p.returncode or out != EXPECTED or err:
                    raise AssertionError((p.returncode, out, err))
                print("resident KiB and descriptors", samples)
            if any(Path(f"/proc/{pid}").exists() for pid in pids):
                raise AssertionError("worker survived teardown")
        finally:
            if p.poll() is None:
                p.kill()


def check_lanes(elf):
    supervise(elf, lost=True)
    supervise(elf, lost=False)
    # Independent process evidence. Track each child even if wait4 reaps
    # it before the worker handle is consumed by DD's shutdown loop.
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "parent"
        run = subprocess.run(["strace", "-qq", "-e", "clone,wait4,eventfd2,close,poll",
                              "-o", log, elf], timeout=15, capture_output=True, check=True)
        if run.stdout != EXPECTED or run.stderr:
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
