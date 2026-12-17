"""Execute actual DD guest::BRIDGE dispatch and check native code teardown."""
from pathlib import Path
import re
import subprocess
import tempfile

from test_native_dd import compile_and_audit


def verify(elf, work):
    log = work / "runtime.trace"
    p = subprocess.run(["strace", "-f", "-qq", "-o", log, "-e",
                        "trace=execve,execveat,open,openat,openat2,mprotect,munmap", elf],
                       capture_output=True, timeout=20)
    assert p.returncode == 0 and p.stdout == b"native bridge ok\n" and not p.stderr, (p.returncode, p.stdout, p.stderr)
    trace = log.read_text()
    assert trace.count("execve(") == 1 and "execveat(" not in trace and ".so" not in trace
    maps = list(re.finditer(r"mprotect\((0x[0-9a-f]+), (\d+), PROT_READ\|PROT_EXEC\)\s+= 0", trace))
    assert len(maps) >= 2, "both guests must execute native text"
    for rx in maps:
        base, size = int(rx[1], 16), int(rx[2])
        freed = re.findall(r"munmap\((0x[0-9a-f]+), (\d+)\)\s+= 0", trace[rx.end():])
        assert any(int(addr,16) <= base and base+size <= int(addr,16)+int(n) for addr, n in freed)
    print("DD native bridge: two handles, repeated suspend/resume, reset, cancellation and code release")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Python assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        verify(compile_and_audit(work, bridge=True), work)
