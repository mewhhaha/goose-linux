"""DD restart from a pinned Goose SQLite snapshot reader, against stock SQLite."""
import io
import json
import re
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from dd import OUT, ROOT, prepare
from test_dd import controlled, package, public, request_for, ack

PIN = "dbe93e56f897e47c2c8084ce982a833032fb070b"
BIN = OUT / "dd_restore.elf"


def stage(checkout, dest):
    data = subprocess.check_output(["git", "-C", checkout, "archive", PIN,
                                    "sqlite.goose", "sqlite", "scripts/reference.sh"])
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(dest, filter="data")
    dd = prepare(dest)
    src = dd / "src"
    for name in ["sqlite.goose", "sqlite/record.goose", "sqlite/create.goose"]:
        shutil.copyfile(dest / name, src / name)
    shutil.copyfile(ROOT / "integration/restore.goose", src / "restore.goose")
    main = (src / "dd_host.goose").read_text()
    i, j = main.index("    if !live.control {"), main.index("    let stop = linux::shutdown_fd();")
    entry = src / "dd_restore.goose"
    entry.write_text("import restore;\n" + main[:i] +
                     "    if !live.control || !restore(live) { exit(2); }\n" + main[j:])
    subprocess.run([ROOT / "build.py", src / "dd_package.goose", entry], cwd=ROOT, check=True, timeout=240)
    subprocess.run([sys.executable, "tests/audit.py", entry], cwd=ROOT, check=True, timeout=300)
    from test_native_dd import compile_and_audit
    compile_and_audit(dest, restart=True)
    subprocess.run(["bash", "-ec", 'source scripts/reference.sh && /usr/bin/python3 -B "$1" --oracle "$2"',
                    "gate", Path(__file__).resolve(), dd], cwd=dest, timeout=180, check=True)


class Restart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        helpers = runpy.run_path(DD / "tests/e2e.py")
        cls.guests = {k: helpers[f"build_pure_wasm_{k}_worker"]() for k in ["fetch", "handle"]}
        cls.guests["second"] = cls.guests["fetch"].replace(b"wasm-fetch-ok", b"fetch-updated")
        sql = (DD / "src/dd_storage.goose").read_text()

        def query(start):
            return next(s for s in re.findall('"([^"\n]*)"', sql) if s.startswith(start))

        cls.schema = [query("CREATE TABLE IF NOT EXISTS "+table+" (")
                      for table in ["deployments", "active_deployments"]]
        cls.insert = query("INSERT INTO deployments (")
        cls.activate = query("INSERT INTO active_deployments (")
        cls.lookup = query("SELECT a.worker_name, d.deployment_id,")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "control.db"
        stock = sqlite3.connect(":memory:")
        for ddl in self.schema:
            stock.execute(ddl)
        for i, (name, guest) in enumerate(self.guests.items()):
            body = json.loads(package(guest, temporary=False))
            self.assertFalse(body.get("temporary"))
            stock.execute(self.insert, (name, "example", body["source"], json.dumps(body["config"]),
                                       json.dumps(body.get("assets", [])), json.dumps(body["server_modules"]),
                                       None, i, 0, None))
        stock.execute(self.activate, ("example", "fetch", 1))
        stock.commit()
        dest = sqlite3.connect(self.db)
        stock.backup(dest)
        dest.close()
        stock.close()

    def change(self, sql, args=()):
        c = sqlite3.connect(self.db)
        try:
            with c:
                c.execute(sql, args)
                return c.execute(self.lookup).fetchall()
        finally:
            c.close()

    def test_restart(self):
        self.exercise(BIN, "handle", (200, None, b"wasm-handle-ok"))

    def test_native_restart(self):
        native = DD.parent / "native.elf"
        self.exercise(native, "second", (201, "yes", b"fetch-updated"))
        self.change(self.activate, ("example", "handle", 9))
        self.reject(native)

    def exercise(self, binary, alternate, result):
        first = ("fetch", (201, "yes", b"wasm-fetch-ok"))
        for i, (key, expected) in enumerate([first, (alternate, result), first]):
            rows = self.change(self.activate, ("example", key, i+2))
            self.assertEqual([r[:2] for r in rows], [("example", key)])
            before = self.db.read_bytes()
            with controlled(binary, self.root) as (p, port, ctrl):
                self.assertNotIn(str(self.db), [str(f.readlink()) for f in Path(f"/proc/{p.pid}/fd").iterdir()])
                self.assertEqual(public(port), expected)
                self.assertEqual(public(port, host="other.fixture.test")[0], 404)
                ctrl.sendall(request_for(package(self.guests["handle"], temporary=False)))
                self.assertFalse(ack(ctrl, 400)["ok"])
                self.assertEqual(public(port), expected)
            self.assertEqual(self.db.read_bytes(), before)
            self.assertEqual(list(self.root.iterdir()), [self.db])

    def reject(self, binary=BIN):
        before = self.db.read_bytes()
        run = subprocess.run([binary, "--allow-files", ".", "--", "--control"], cwd=self.root,
                             input=b"", capture_output=True, timeout=5)
        self.assertEqual((run.returncode, run.stdout), (2, b""), run.stderr)
        self.assertEqual(self.db.read_bytes(), before)

    def test_invalid(self):
        base = self.db.read_bytes()
        for sql in ["DELETE FROM active_deployments", "DELETE FROM deployments WHERE deployment_id='fetch'",
                    "UPDATE deployments SET worker_name='other'", "UPDATE deployments SET temporary=1",
                    "UPDATE deployments SET config_json='{}'", "UPDATE deployments SET config_json='{},{}'",
                    "UPDATE deployments SET server_modules_json='[]'", "UPDATE deployments SET asset_headers='x'",
                    "INSERT INTO active_deployments VALUES ('extra','handle',1)", "PRAGMA journal_mode=WAL"]:
            with self.subTest(sql=sql):
                self.db.write_bytes(base)
                self.change(sql)
                self.reject()
        self.db.write_bytes(base)
        for suffix in ["-wal", "-shm", "-journal"]:
            path = self.root / ("control.db"+suffix)
            path.touch()
            self.reject()
            path.unlink()
        self.db.write_bytes(base[:-1])
        self.reject()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--oracle":
        DD = Path(sys.argv[2])
        unittest.main(argv=sys.argv[:1], verbosity=2)
    elif len(sys.argv) == 2:
        with tempfile.TemporaryDirectory() as work:
            stage(sys.argv[1], Path(work))
    else:
        raise SystemExit("python3 integration/test_restart.py /path/to/goose-sqlite")
