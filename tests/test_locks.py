"""Compare private x64 OFD calls with the same stock SQLite as goose-sqlite."""
import contextlib
import errno
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_file import ROOT, build, probe

LIB = "https://deb.debian.org/debian/pool/main/s/sqlite3/libsqlite3-0_3.46.1-7+deb13u2_amd64.deb"
SHA = "0a459adaffd901109f7811ab65f58e7a957b4907d05539cf3d1184efdcde0468"
SOURCE = "2024-08-13 09:16:08 c9c2ab54ba1f5f46360f1b4f35d849cd3f080e6fc2b6c60e91b16c63f69aalt1"


def run(script=__file__, compile_probe=build):
    compile_probe()
    archive = ROOT / "build" / SHA
    with tempfile.TemporaryDirectory() as stage:
        if not archive.exists():
            tmp = Path(stage) / "sqlite.deb"
            subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", tmp, LIB], check=True)
            if hashlib.sha256(tmp.read_bytes()).hexdigest() != SHA:
                raise SystemExit("bad SQLite oracle")
            archive.write_bytes(tmp.read_bytes())
        if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA:
            raise SystemExit("bad cached oracle")
        subprocess.run(["dpkg-deb", "-x", archive, stage], check=True)
        lib = str(Path(stage) / "usr/lib/x86_64-linux-gnu")
        env = dict(os.environ, LD_LIBRARY_PATH=lib, PYTHONNOUSERSITE="1")
        subprocess.run(["/usr/bin/python3", script, "--oracle"], env=env, check=True, timeout=60)


class Locks(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        path = stack.enter_context(tempfile.TemporaryDirectory())
        self.db = stack.enter_context(contextlib.closing(
            sqlite3.connect(Path(path)/"db", isolation_level=None, timeout=0)))
        self.sql = self.db.execute
        self.assertEqual(self.sql("select sqlite_source_id()").fetchone()[0], SOURCE)
        self.assertEqual(self.sql("pragma journal_mode=delete").fetchone()[0], "delete")
        self.sql("create table kv (k text primary key, v integer)")
        self.sql("insert into kv values ('x', 1)")
        self.g = stack.enter_context(probe(path))
        self.g.check("open")

    def busy(self, statement):
        with self.assertRaises(sqlite3.OperationalError) as failure:
            self.sql(statement)
        self.assertEqual(failure.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)

    def test_stock_writer(self):
        self.g.check("reserved")
        self.sql("begin immediate")
        self.g.check("reserved", 1)
        self.g.check("reserve", -errno.EAGAIN)
        self.g.check("shared")
        self.sql("update kv set v=2")
        self.busy("commit")
        self.g.check("unlock")
        self.sql("commit")
        self.g.check("reserved")
        self.sql("begin exclusive")
        self.g.check("shared", -errno.EAGAIN)
        self.sql("rollback")
        self.g.check("shared")
        self.assertEqual(self.sql("pragma integrity_check").fetchone(), ("ok",))

    def test_goose_writer(self):
        self.g.check("badlock", -errno.EINVAL)
        self.g.check("slot_unlock")
        self.g.check("shared")
        self.g.check("reserve")
        self.g.check("reserved")  # query excludes the calling open description
        self.g.check("sibling", -errno.EAGAIN)
        self.busy("begin immediate")  # sibling close did not drop our lock
        self.sql("begin")
        self.assertEqual(self.sql("select v from kv").fetchall(), [(1,)])
        self.g.check("pending")
        self.g.check("exclusive", -errno.EAGAIN)
        self.sql("rollback")
        self.busy("select * from kv")
        self.g.check("exclusive")
        self.g.check("unlock")
        self.sql("begin immediate")
        self.sql("rollback")
        self.g.check("reserve")
        self.g.check("close")
        self.g.check("reserved", -errno.EBADF)
        self.sql("begin exclusive")
        self.sql("rollback")


if __name__ == "__main__":
    if sys.argv[1:] == ["--oracle"]:
        import sqlite3
        unittest.main(argv=[sys.argv[0]], verbosity=2)
    else:
        run()
