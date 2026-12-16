"""Live stock WAL-index visibility, lock conflicts and mapping lifetime."""
import contextlib
import errno
import fcntl
import mmap
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

from audit import ROOT, static_elf
from test_file import probe
from test_locks import SOURCE, run

ELF = ROOT / "build/shm_probe.elf"


def build_shared():
    subprocess.run(["./build.py", "src/shm_probe.goose"], cwd=ROOT, check=True, timeout=240)
    static_elf(ELF)


class Shared(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.path = self.root / "db-shm"

    def subject(self):
        return self.stack.enter_context(probe(self.root, binary=ELF))

    def test_mapping(self):
        self.path.write_bytes(bytes(32768))
        g = self.subject()
        g.check("attach", -errno.EBADF)
        g.check("open")
        g.check("edit", -errno.EINVAL)
        g.check("invalid", -errno.EINVAL)
        g.check("attach")
        g.check("attach", -errno.EBUSY)
        g.check("unaligned", -errno.EINVAL)
        g.check("past", -errno.EINVAL)
        g.check("publish", -errno.EACCES)
        g.check("detach")
        g.check("close")
        with self.path.open("r+b") as f:
            f.truncate(65536)
            with mmap.mmap(f.fileno(), 65536) as mirror:
                g.check("readonly")
                g.check("edit", -errno.EACCES)
                g.check("close")
                g.check("open")
                g.check("edit")
                g.check("stale", -errno.EBADF)
                g.check("pin")
                # Keep the descriptor until explicit unlock. The region has
                # independent lifetime and remains accessible after close.
                with self.assertRaises(OSError) as conflict:
                    fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 128)
                self.assertIn(conflict.exception.errno, (errno.EAGAIN, errno.EACCES))
                g.check("unpin")
                g.check("close")
                self.path.rename(self.root / "old")
                self.path.write_bytes(bytes(65536))
                struct.pack_into("=II", mirror, 65528, 333, 0xffffffff)
                g.check("last", 0xffffffff)
                g.check("publish")
                self.assertEqual(struct.unpack_from("=II", mirror, 65528), (333, 0xfedcba98))
                self.assertEqual(self.path.read_bytes(), bytes(65536))
                g.check("detach")
                fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 128)
                fcntl.lockf(f, fcntl.LOCK_UN, 1, 128)
                g.check("last", -errno.EBADF)
                g.check("detach", -errno.EBADF)
                self.assertNotIn(str(self.root / "old"), Path(f"/proc/{g.proc.pid}/maps").read_text())

    def test_growth(self):
        original = bytes(range(256))*128
        self.path.write_bytes(original)
        g = self.subject()
        g.check("open")
        g.check("attach")
        g.check("empty")
        g.check("badread", -errno.EINVAL)
        g.check("badwrite", -errno.EACCES)
        g.check("second", -errno.EINVAL)
        g.check("grow")
        g.check("second")
        g.check("patch")
        g.check("overflow", -errno.EINVAL)
        g.check("page")
        self.assertEqual(g.read(32768), bytes(32763)+b"delta")
        g.check("header")
        self.assertEqual(g.read(96), original[:96])
        g.check("dropsecond")
        g.check("page", -errno.EBADF)
        g.check("header")
        self.assertEqual(g.read(96), original[:96])
        g.check("detach")
        g.check("header", -errno.EBADF)
        g.check("close")
        self.assertEqual(self.path.read_bytes(), original+bytes(32763)+b"delta")

    def test_stock_wal(self):
        db = self.stack.enter_context(contextlib.closing(
            sqlite3.connect(self.root/"db", isolation_level=None, timeout=0)))
        sql = db.execute
        self.assertEqual(sql("select sqlite_source_id()").fetchone()[0], SOURCE)
        self.assertEqual(sql("pragma journal_mode=wal").fetchone()[0], "wal")
        sql("pragma wal_autocheckpoint=0")
        sql("create table events(id integer primary key)")
        g = self.subject()
        g.check("open")
        g.check("pin")
        g.check("attach")

        def frames():
            snapshot = self.path.read_bytes()[:96]
            g.check("header")
            self.assertEqual(g.read(96), snapshot)
            self.assertEqual(snapshot[:48], snapshot[48:])
            n = struct.unpack_from("=I", snapshot, 16)[0]
            g.check("mx", n)
            g.check("mirror", n)
            return n

        before = frames()
        self.assertGreater(before, 0)
        sql("begin immediate")
        self.assertIn(g.result("writer"), [(0, -errno.EAGAIN), (0, -errno.EACCES)])
        sql("insert into events default values")
        self.assertEqual(frames(), before)
        sql("commit")
        self.assertGreater(frames(), before)
        g.check("writer")
        with self.assertRaises(sqlite3.OperationalError) as busy:
            sql("begin immediate")
        self.assertEqual(busy.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
        g.check("unlock")
        sql("insert into events default values")
        g.check("checkpoint")
        self.assertEqual(sql("pragma wal_checkpoint(truncate)").fetchone()[0], 1)
        g.check("unlock")
        self.assertEqual(sql("pragma wal_checkpoint(truncate)").fetchone(), (0, 0, 0))
        self.assertEqual(frames(), 0)
        sql("insert into events default values")
        self.assertGreater(frames(), 0)
        g.check("detach")
        g.check("unpin")
        g.check("close")
        self.assertEqual(sql("select count(*) from events").fetchone()[0], 3)
        self.assertEqual(sql("pragma integrity_check").fetchone()[0], "ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--oracle"]:
        import sqlite3
        unittest.main(argv=sys.argv[:1], verbosity=2)
    else:
        run(__file__, build_shared)
