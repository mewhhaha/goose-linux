"""Cross-check a live direct-AOT process against host filesystem operations."""
import contextlib
import errno
import os
from pathlib import Path
import select
import subprocess
import tempfile
import unittest

from audit import ROOT, static_elf

PROBE = ROOT / "build/file_probe.elf"
OFFSET = 2**32 + 5
PAYLOAD = bytes((17*i+1) % 256 for i in range(8203))


def build():
    subprocess.run(["./build.py", "src/file_probe.goose"], cwd=ROOT, check=True, timeout=240)
    static_elf(PROBE)


class Probe:
    def __init__(self, proc):
        self.proc = proc

    def read(self, n):
        data = bytearray()
        while len(data) < n:
            out = self.proc.stdout
            if not select.select([out], [], [], 3)[0]:
                raise TimeoutError("probe stalled")
            part = os.read(out.fileno(), n-len(data))
            if not part:
                raise EOFError("unexpected probe exit")
            data.extend(part)
        return data

    def result(self, cmd=None):
        if cmd:
            self.proc.stdin.write(cmd.encode()+b"\n")
            self.proc.stdin.flush()
        line = bytearray()
        while not line.endswith(b"\n"):
            line.extend(self.read(1))
        return tuple(map(int, line.split()))

    def check(self, cmd, rc=0, n=0):
        actual = self.result(cmd)
        if actual != (n, rc):
            raise AssertionError((cmd, actual, (n, rc)))


@contextlib.contextmanager
def probe(directory, *prefix, binary=PROBE):
    with subprocess.Popen([*prefix, binary, "--allow-files", ".", "--"], cwd=directory,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            subject = Probe(proc)
            subject.check(None)
            yield subject
        finally:
            proc.stdin.close()
            if proc.wait(timeout=5) != 0:
                raise RuntimeError(f"probe exited {proc.returncode}")


class File(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build()

    def test_readonly(self):
        with tempfile.TemporaryDirectory() as d, probe(d) as p:
            path = Path(d) / "db"
            p.check("readonly", -errno.ENOENT)
            path.write_bytes(b"snapshot")
            p.check("readonly")
            p.check("write", -errno.EBADF)
            p.check("truncate", -errno.EINVAL)
            p.check("shared")
            p.check("close")
            self.assertEqual(path.read_bytes(), b"snapshot")

    def test_grants(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(subprocess.check_output([PROBE], cwd=d, timeout=5), b"0 -13\n")
            with probe(d) as p:
                p.check("escape", -errno.EINVAL)
                p.check("open", -errno.ENOENT)
                path = Path(d) / "db"
                path.symlink_to("other")
                p.check("open", -errno.ELOOP)
                p.check("create", -errno.EEXIST)
                path.unlink()
                os.mkfifo(path)
                p.check("open", -errno.EINVAL)
                p.check("sync", -errno.EBADF)
                p.check("close", -errno.EBADF)

    def test_inode_and_eof(self):
        with tempfile.TemporaryDirectory() as d, probe(d) as p:
            path = Path(d) / "db"
            p.check("create")
            p.check("open", -errno.EINVAL)
            p.check("bounds", -errno.EINVAL)
            p.check("write", n=len(PAYLOAD))
            p.check("sync")
            p.check("dirsync")
            st = path.stat()
            self.assertEqual(p.result("stat"), (st.st_dev, st.st_ino, OFFSET+len(PAYLOAD), st.st_blksize, 0))
            with path.open("rb") as f:
                self.assertEqual(os.pread(f.fileno(), len(PAYLOAD)+1, OFFSET), PAYLOAD)
            pinned = path.rename(Path(d) / "old")
            path.write_bytes(b"new")
            other = os.urandom(7313)
            with pinned.open("r+b") as f:
                f.truncate(OFFSET + len(other))
                self.assertEqual(os.pwrite(f.fileno(), other, OFFSET), len(other))
            p.check("read", n=len(other))
            self.assertEqual(p.read(len(other)), other)
            p.check("truncate")
            self.assertEqual(pinned.stat().st_size, 19)
            self.assertEqual(path.read_bytes(), b"new")
            p.check("read")
            p.check("close")
            p.check("create", -errno.EEXIST)
            p.check("open")
            p.check("unlink")
            self.assertFalse(path.exists())
            self.assertEqual(p.result("stat")[2:], (3, st.st_blksize, 0))
            p.check("close")
            p.check("dirsync")

    def test_partial_io(self):
        with tempfile.TemporaryDirectory() as d:
            for error in ("ENOSPC", "EINTR"):
                with probe(d, "strace", "-qq", "-o", "trace",
                           "-e", f"inject=pwrite64:error={error}:when=2",
                           "-e", "inject=fsync:error=EIO:when=1+",
                           "-e", "inject=pread64:error=EINTR:when=2") as p:
                    p.check("create")
                    p.check("write", -getattr(errno, error), 4096)
                    p.check("read", -errno.EINTR, 4096)
                    self.assertEqual(p.read(4096), PAYLOAD[:4096])
                    p.check("sync", -errno.EIO)
                    p.check("dirsync", -errno.EIO)
                    p.check("close")
                    p.check("unlink")
                trace = (Path(d) / "trace").read_text()
                self.assertEqual(trace.count("(INJECTED)"), 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
