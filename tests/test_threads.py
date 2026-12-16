"""Require exact typed imports, packet ownership, wakeup and worker join."""
import importlib.util
import os
import re
import select
import signal
from pathlib import Path
import subprocess
import sys
import tempfile

from audit import ROOT, static_elf

sys.path.insert(0, str(ROOT))
import build


def affinity_module(result=0x7e):
    # goosew can constant-fold hardware_threads() for single-threaded
    # programs. Emit a minimal independent direct ABI fixture for this call.
    def section(tag, data):
        return bytes([tag, len(data)]) + data

    def bind(name, index):
        return b"\x05goose" + bytes([len(name)]) + name + bytes([0, index])

    return (b"\0asm\1\0\0\0" +
            section(1, bytes([3, 96, 0, 1, result, 96, 1, result, 0, 96, 0, 0])) +
            section(2, b"\2" + bind(b"hardware_threads", 0) + bind(b"print_i64", 1)) +
            section(3, b"\1\2") + section(5, b"\1\4\1") +
            section(7, b"\1\6_start\0\2") +
            section(10, b"\1\6\0\x10\0\x10\1\x0b"))


def check_linker(compiler, stage):
    wasm = stage / "cpu.wasm"
    elf = stage / "cpu.elf"
    command = [compiler, wasm, "--backend", "x64", "--guard-pages", "-o", elf]
    wasm.write_bytes(affinity_module(0x7f))
    wrong = subprocess.run(command, capture_output=True, timeout=10)
    if not wrong.returncode or b'"goose"::"hardware_threads"' not in wrong.stderr:
        raise AssertionError("unexpected i32 signature admission or diagnostic")
    wasm.write_bytes(affinity_module())
    subprocess.run(command, check=True, timeout=10)
    elf.chmod(0o700)
    static_elf(elf)
    cpus = sorted(os.sched_getaffinity(0))
    for allowed in (cpus[:1], cpus[:2], cpus):
        out = subprocess.check_output([elf], preexec_fn=lambda: os.sched_setaffinity(0, allowed), timeout=5)
        if int(out) != len(allowed):
            raise AssertionError((out, allowed))
        print("hardware_threads", int(out))


def footprint(pid):
    root = Path(f"/proc/{pid}")
    rss = next(int(line.split()[1]) for line in (root / "status").read_text().splitlines()
               if line.startswith("VmRSS:"))
    return rss, len(list((root / "fd").iterdir()))


def check_pressure(elf, stage, lost):
    # Trace only our process tree. Hold the guest at deterministic barriers
    # so parent and worker measurements cover the same allocated slots.
    log = stage / "processes"
    command = ["strace", "-f", "-qq", "--kill-on-exit", "-e", "clone,wait4,exit_group",
               "-o", log, elf, "pressure", "64", "2048"]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        def barrier(line):
            if not select.select([proc.stdout], [], [], 10)[0] or proc.stdout.readline() != line:
                raise AssertionError(f"missed {line!r} barrier")

        def release(data=b"go\n"):
            proc.stdin.write(data)
            proc.stdin.flush()

        try:
            barrier(b"parked\n")
            pairs = re.findall(r"^(\d+) +clone\(.*\) += ([1-9]\d*)$", log.read_text(), re.M)
            if len(pairs) != 1:
                raise AssertionError(log.read_text())
            parent, child = map(int, pairs[0])
            if lost:
                # Unexpected worker loss must break a parked owner's read.
                fd = os.pidfd_open(child)
                try:
                    if not os.path.samefile(f"/proc/{child}/exe", elf):
                        raise AssertionError("worker image mismatch")
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
                finally:
                    os.close(fd)
                release(b"lost\n")
                if proc.wait(timeout=3) != 1 or b"Host: host failure" not in proc.stderr.read():
                    raise AssertionError(log.read_text())
                if "WTERMSIG(s) == SIGKILL" not in log.read_text():
                    raise AssertionError("worker death not reaped")
                return
            before = [footprint(pid) for pid in (parent, child)]
            release()
            barrier(b"parked\n")
            after = [footprint(pid) for pid in (parent, child)]
            for (start, files), (end, now) in zip(before, after):
                if files != now or end-start > 8192:
                    raise AssertionError((before, after))
            print("2048 transfers of 60000 bytes, (KiB RSS, fds)", before, after)
            release()
            barrier(b"joined\n")
            if Path(f"/proc/{child}").exists() or footprint(parent)[1] != before[0][1]:
                raise AssertionError("worker or descriptor retained after join")
            release()
            if proc.wait(timeout=3) or proc.stderr.read():
                raise AssertionError(log.read_text())
        finally:
            if proc.poll() is None:
                proc.kill()


def check_queue(compiler, stage, source, goosew):
    wasm = stage / "queue.wasm"
    elf = stage / "queue.elf"
    subprocess.run([goosew, source, "--target", "wasm-direct", "--wasm-memory64",
                    "--wasm-max-pages", "65535", "--no-daemon", build.OPT, "-o", wasm], check=True)
    opts = ["--baseline"] if build.OPT == "-O0" else []
    p = subprocess.run([compiler, wasm, "--backend", "x64", "--guard-pages", *opts,
                        "-o", elf], capture_output=True, text=True, timeout=30)
    if p.returncode:
        raise RuntimeError(p.stderr)
    elf.chmod(0o700)
    static_elf(elf)
    if subprocess.check_output([elf], timeout=5) != b"received\n":
        raise AssertionError("worker failed to receive message")
    if source.name == "queue_probe.goose":
        for lost in (False, True):
            check_pressure(elf, stage, lost)
        for args in [["join"], ["get", "blocked"]]:
            failed = subprocess.run([elf, *args], timeout=3, capture_output=True)
            if failed.returncode != 1 or b"Host: host failure" not in failed.stderr:
                raise AssertionError((args, failed))
    return 0


def truncated_startup():
    # Memory64 with one 64 KiB page. The source has only one byte left
    # at 65535, but thread_spawn declares two. Reject before clone.
    def section(tag, data):
        return bytes([tag, len(data)]) + data

    types = bytes.fromhex("04 60047f7e7f7f017e 600000 60017f017e 60037f7e7f00")
    imp = b"\x01\x05goose\x0cthread_spawn\0\0"
    exports = b"\x03\x06_start\0\x01\x12goose.packet_alloc\0\x02\x0cgoose.worker\0\x03"
    start = bytes.fromhex("00 4100 42ffff03 4102 4100 1000 1a 0b")
    return (b"\0asm\1\0\0\0" + section(1, types) + section(2, imp) +
            section(3, b"\3\1\2\3") + section(5, b"\1\4\1") + section(7, exports) +
            section(10, bytes([3, len(start)]) + start + bytes.fromhex("04 0042010b 02 000b")))


def check_startup(compiler, stage, goosew):
    wasm = stage / "startup.wasm"
    elf = stage / "startup.elf"
    subprocess.run([goosew, ROOT / "src/startup_probe.goose", "--target", "wasm-direct",
                    "--wasm-memory64", "--wasm-max-pages", "65535", "--no-daemon",
                    build.OPT, "-o", wasm], check=True)
    opts = ["--baseline"] if build.OPT == "-O0" else []
    link = [compiler, wasm, "--backend", "x64", "--guard-pages", *opts, "-o", elf]
    for truncated in (False, True):
        if truncated:
            wasm.write_bytes(truncated_startup())
        subprocess.run(link, check=True, timeout=30)
        elf.chmod(0o700)
        static_elf(elf)
        for size in ([2] if truncated else [65536, 65537, 156171, 262144, 262145]):
            source = b"" if truncated else bytes(i % 251 for i in range(size-8))
            trace = stage / "startup.trace"
            run = subprocess.run(["strace", "-qq", "-o", trace, "-e", "clone,wait4", elf],
                                 input=source, capture_output=True, timeout=6)
            calls = trace.read_text()
            if truncated or size > 262144:
                if (run.returncode, run.stdout, run.stderr) != (1, b"", b"Host: host failure\n") or calls:
                    raise AssertionError((size, run.returncode, run.stderr, calls))
            elif (run.returncode or run.stdout != source or run.stderr or
                  calls.count("clone(") != 1 or "WEXITSTATUS(s) == 0" not in calls):
                raise AssertionError((size, run.returncode, len(run.stdout), run.stderr, calls))
            print("startup", "truncated" if truncated else size, "status", run.returncode)


def test():
    build.OUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build.OUT) as work:
        stage = Path(work)
        build.unpack(stage)
        tree = stage / f"wtime-{build.REV}"
        build.install_runner_bindings(tree)
        spec = importlib.util.spec_from_file_location("wtime", tree / "scripts/build.py")
        wtime = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wtime)
        goosew = stage / build.GOOSE / "bin/goosew"
        wtime.build_goose(str(goosew), "src/wtime_aot.goose", [
            "--target", "wasm-direct", "--wasm-memory64", "--wasm-max-pages",
            wtime.AOT_PAGES, build.OPT, "-o", str(stage / "wtime-aot.wasm")], runner=True)
        driver = stage / "wtime-aot.elf"
        subprocess.run([stage / "wtime-aot", stage / "wtime-aot.wasm", "--backend",
                        "x64", "-o", driver], check=True)
        driver.chmod(0o700)
        wrapper = stage / "private-link"
        wtime.write_launcher(wrapper, driver.name)
        check_linker(wrapper, stage)
        check_startup(wrapper, stage, goosew)
        return check_queue(wrapper, stage, ROOT / "src/queue_probe.goose", goosew)


if __name__ == "__main__":
    sys.exit(test())
