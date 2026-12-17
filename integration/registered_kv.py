"""Pinned stock writer for the registered DD guest. Never loaded into the ELF."""
from contextlib import closing
import json
from pathlib import Path
import re
import select
import sqlite3
import subprocess
import sys
import tempfile

import test_event as ev


def run(stage, src):
    ddl = (src/"dd_storage.goose").read_text()
    with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(Path(tmp)/"shard.db", isolation_level=None)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        db.execute("PRAGMA wal_autocheckpoint=0")
        for table in ("state_floor","worker_kv","memory_state","memory_meta","memory_commands","memory_outbox"):
            create, = re.findall('"('+"CREATE TABLE IF NOT EXISTS "+table+' [^"]+)"', ddl)
            db.execute(create)
        db.execute("INSERT INTO state_floor VALUES(1,100)")
        db.execute("INSERT INTO memory_meta VALUES('fixture','M','entity2',42,1)")
        db.execute("INSERT INTO memory_state VALUES('fixture','M','entity2','item',?,'text',0,42)", (b"record",))
        db.execute("INSERT INTO memory_state VALUES('fixture','M','entity2','count',?,'json',0,42)", (b"42",))
        db.executemany("INSERT INTO worker_kv VALUES(?,?,?,?,'text',0,1)",
                       [("fixture","KV","hello",b"before"), ("other","KV","hello",b"wrong-worker"),
                        ("fixture","other","hello",b"wrong-binding"), ("fixture","KV","other",b"wrong-key")])
        with ev.adopt_orphans(), subprocess.Popen([stage/"probe.elf","--allow-files",".","--"], cwd=tmp, env={},
                start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                bufsize=0) as proc:
            try:
                if not select.select([proc.stdout], [], [], 30)[0]:
                    raise TimeoutError("missing atomic update")
                payload = proc.stdout.readline(4096)
                if not payload.endswith(b"\n"):
                    raise AssertionError((payload,proc.communicate(timeout=5)))
                proposed = json.loads(payload)
                mutation, = proposed["ops"]
                assert json.loads(mutation.pop("v")) == {"$dd":1,"o":[],"r":43}
                assert proposed == {"ops":[{"op":"put","k":"count","e":"v1"}],
                                    "actions":[],"outbox":[],"idem_key":"","idem_result":""}
                for line in (b"before\n",b"expired\n",b"suspended\n"):
                    if not select.select([proc.stdout], [], [], 30)[0]:
                        raise TimeoutError("missing guest suspension")
                    actual = proc.stdout.readline()
                    if actual != line:
                        raise AssertionError((actual, line, proc.communicate(timeout=5)))
                update = db.execute("UPDATE worker_kv SET value=?, version=2 WHERE worker='fixture' AND binding='KV' AND key='hello'", (b"after-commit",))
                assert update.rowcount == 1
                out, err = proc.communicate(input=b"commit\n",timeout=15)
            finally:
                joined = ev.drain_group(proc)
        if (src/"codecs").is_dir():
            import zlib
            prefix = b"after-commit\n"
            assert out.startswith(prefix), (out[:100], err[:200])
            decoder = zlib.decompressobj(31)
            wire = out[len(prefix):]
            for expected in (b"registered"*8192, b""):
                size, data = wire.split(b"\r\n",1)
                n = int(size,16)
                assert n > 0 and data[n:n+2] == b"\r\n"
                assert decoder.decompress(data[:n]) == expected
                assert decoder.eof == (expected == b"") and not decoder.unused_data
                wire = data[n+2:]
            assert wire.startswith(b"0\r\n\r\n")
            out = prefix+wire[5:]
            print("DD encoder owner, fragmented input, incremental gzip and validated trailer")
        assert (joined, proc.returncode, out, err) == (0, 0, b"after-commit\nregistered core 32 replies\n", b""), (joined, proc.returncode, out, err)
        assert db.execute("SELECT max_version FROM memory_meta").fetchall() == [(42,)]
        assert db.execute("SELECT item_key,version,value FROM memory_state ORDER BY item_key").fetchall() == [("count",42,b"42"),("item",42,b"record")]
        assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0,0,0)
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    print("registered core 32 replies, batched KV resume, Memory atomic proposal 43 cancelled, read back 42, no remaining children")


if __name__ == "__main__":
    if len(sys.argv) != 3 or not __debug__:
        raise SystemExit("requires audited probe and staged server")
    run(*map(Path,sys.argv[1:]))
