"""Build the current DD worker fixture under tracing and exercise it over TCP."""
import http.client
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile

from dd import ROOT
from native_audit import check_compiler, static_elf


def exercise(elf):
    server = subprocess.Popen([elf], stdout=subprocess.PIPE, start_new_session=True)
    try:
        if not select.select([server.stdout], [], [], 30)[0]:
            raise TimeoutError("DD listener startup")
        host, port = server.stdout.readline().decode().strip().split(":")
        assert host == "127.0.0.1" and 0 < int(port) < 65536
        for method, path, body, status in (
            ("GET", "/first", b"", 200),
            ("POST", "/second", b"alpha\x00beta", 201),
            ("GET", "/unbound", b"", 502),
            ("GET", "/after", b"", 200),
        ):
            conn = http.client.HTTPConnection(host, int(port), timeout=10)
            try:
                conn.request(method, path, body)
                reply = conn.getresponse()
                content = reply.read()
                assert reply.status == status, (path, reply.status, content)
                if status < 400:
                    assert reply.getheader("x-calls") == "1"
                    assert content == f"{method} {path} ".encode() + body, content
            finally:
                conn.close()
        server.terminate()
        assert server.wait(timeout=10) == 0
    finally:
        try:
            os.killpg(server.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        server.wait()
        server.stdout.close()


def run(work, source, wtime, goosew, bootstrap, opt):
    trace = work/"compile.trace"
    subprocess.run(["strace", "-qq", "-f", "-e", "trace=execve,execveat,open,openat,openat2",
                    "-s", "1024", "-o", trace, sys.executable, "-B", ROOT/"integration/artifact_guest.py",
                    work, source, wtime, goosew, bootstrap, opt],
                   env=dict(os.environ, GOOSEW_DAEMON="0"), timeout=300, check=True)
    tools = check_compiler(trace)
    wasm, elf = work/"worker.wasm", work/"worker.elf"
    with wasm.open("rb") as f:
        assert f.read(8) == b"\0asm\1\0\0\0"
    static_elf(elf)
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        item = directory/"artifact"
        item.touch()
        for mode, file_mode, expected in ((0o700, 0o600, b"private"), (0o750, 0o600, b""), (0o700, 0o644, b"")):
            directory.chmod(mode)
            item.chmod(file_mode)
            result = subprocess.check_output([elf, "--allow-files", ".", "--", "--check-cache"], cwd=tmp, timeout=10)
            assert result == expected, (mode, file_mode, result)
    exercise(elf)
    print("DD static Scriptw worker", opt, wasm.stat().st_size, "Wasm bytes",
          elf.stat().st_size, "ELF bytes", sorted(tools), flush=True)


if __name__ == "__main__":
    if not __debug__:
        sys.exit("enable assertions")
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp), *map(Path, sys.argv[1:5]), os.getenv("GOOSE_OPT", "-O2"))
