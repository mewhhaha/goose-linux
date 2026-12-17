"""Exercise DD completion ownership with deterministic publication barriers."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from dd import ROOT, install_tcp, unpack_dd

sys.path.insert(0, str(ROOT/"tests"))
from audit import audit


def verify(elf):
    log = elf.with_suffix(".events")
    run = subprocess.run(["strace", "-ff", "-qq", "-e", "eventfd2,write,wait4,close",
                          "-o", log, elf], capture_output=True, timeout=15, env={})
    trace = "\n".join(p.read_text() for p in log.parent.glob(log.name+".*"))
    if (run.returncode, run.stdout, run.stderr) != (0, b"96 results, 8 cancellations, 32 reopens\n", b""):
        raise AssertionError((run, trace[-1200:]))
    writes = re.findall(r'write\(\d+, "\\1(?:\\0){7}", 8\)\s+= -1 EAGAIN', trace)
    if len(writes) != 32:
        raise AssertionError([line for line in trace.splitlines() if "EAGAIN" in line][:4])
    print(run.stdout.decode().strip(), len(writes), "saturated writes")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        src = unpack_dd(Path(work))/"src"
        install_tcp(src)
        entry = src/"completion_probe.goose"
        entry.write_bytes((ROOT/"integration"/entry.name).read_bytes())
        audit(entry, verify)
