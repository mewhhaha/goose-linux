"""L44. Sticky interruption before and during a DD socket wait."""
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time

from dd import ROOT, install_tcp, unpack_dd

sys.path.insert(0, str(ROOT/"tests"))
from audit import audit


def verify(elf):
    for sig in (signal.SIGINT, signal.SIGTERM):
        with subprocess.Popen([elf], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, start_new_session=True, env={}) as p:
            try:
                assert select.select([p.stdout], [], [], 5)[0] and p.stdout.readline() == b"ready\n"
                proc = Path("/proc")/str(p.pid)
                event, = [fd for fd in (proc/"fd").iterdir() if os.readlink(fd) == "anon_inode:[signalfd]"]
                info = dict(line.split(":", 1) for line in (proc/"fdinfo"/event.name).read_text().splitlines())
                flags = os.O_CLOEXEC | os.O_NONBLOCK
                assert int(info["flags"], 8) & flags == flags and int(info["sigmask"], 16) == 0x4002
                p.send_signal(signal.SIGPIPE)
                p.send_signal(sig)
                output = p.communicate(b"release\n", timeout=4)
                assert output == (b"", b"") and p.returncode == 37, (output, p.returncode)
                print(sig.name, "pending before wait and sticky on second wait")
            finally:
                if p.poll() is None:
                    p.kill()



def native(work):
    import test_event as ev
    from native_audit import compile_and_audit
    from worker_usage import usage

    def stage(module, src):
        return module.event_loop.stage(src, module.LOADER, native=True, shutdown=True)

    elf = compile_and_audit(work, event=True, event_stage=stage)
    for sig in (signal.SIGINT, signal.SIGTERM):
        leaders = []
        with tempfile.TemporaryFile() as log:
            with ev.server(elf, ev.javascript(work), 1, stderr=log, leaders=leaders) as (port, stats):
                pid, = leaders
                assert ev.read(port, "ok") == b"fallback"
                until = time.monotonic()+4
                while b"quiescent\n" not in os.pread(log.fileno(), 4096, 0):
                    assert time.monotonic() < until, "missing idle acknowledgement"
                    time.sleep(.005)
                assert len(usage(pid)) == 2
                os.kill(pid, signal.SIGPIPE)
                # Confirm the leader entered SYS_poll with completion,
                # listener and shutdown watches, and a blocking timeout.
                syscall = Path(f"/proc/{pid}/syscall")
                while True:
                    args = syscall.read_text().split()
                    if args[:1] == ["7"] and int(args[2], 0) >= 3 and int(args[3], 0) > 0:
                        break
                    assert time.monotonic() < until, ("not in blocking poll", args)
                    time.sleep(.001)
                start = time.monotonic()
                os.kill(pid, sig)
            elapsed = time.monotonic()-start
            lines = os.pread(log.fileno(), 4096, 0).splitlines()
            assert lines.count(b"opened") == lines.count(b"closed") == 1, lines
            assert elapsed < 4 and stats[0].served == 1
            print(sig.name, "idle DD poll, native close and two joins in ms", round(elapsed*1000, 2))

if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        src = unpack_dd(Path(tmp))/"src"
        install_tcp(src)
        entry = src/"shutdown_probe.goose"
        entry.write_bytes((ROOT/"integration"/entry.name).read_bytes())
        audit(entry, verify)
    with tempfile.TemporaryDirectory() as tmp:
        native(Path(tmp))
