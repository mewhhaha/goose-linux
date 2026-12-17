"""Required private SQLite + DD restore and public routing compatibility."""
import io
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tarfile
import tempfile

from event_loop import HERE, block, cut, replace, stage
from test_event import audit, dd, full_dd, javascript, read, server, FIRST, TAIL


def build(src, *, codecs=None, native=False, committed=False):
    worker = (src / "dd_worker.goose").read_text()
    storage = (src / "dd_storage.goose").read_text()
    wasm = (src / "dd_wasm.goose").read_text()
    if committed:
        loader = (HERE / "committed.goose").read_text()
    else:
        loader = (HERE / "active.goose").read_text()
        loader += block((HERE / "restore.goose").read_text(), "// The caller", "// Parse each")
    loader += block(storage, "struct CellRef", "fn sql_query(")
    loader += block(storage, "fn sql_decode(", "// --- Storage root")
    # DD's startup validation uses its own synchronous validation lane.
    loader += block(wasm, "fn scriptw_run(", "    if op == SCRIPTW_COLD &&")
    loader += """    if op != -2 { err.append(arg[..]); return false; }
    out.append(arg[..]);
    return true;
}
"""
    prepare = block(worker, "fn rt_prepare_worker(", "fn rt_deploy(")
    prepare = cut(prepare, "    if ascii_trim(source).len", "    var scriptw = false;")
    prepare = cut(prepare, "    } else if is_wasm {", "    let moff, mlen", "    } else { return false; }\n")
    prepare = replace(prepare, "    if realm > 0 && js_load(candidate, err_out) < 0 { return false; }", "")
    prepare = replace(prepare, "        if !scriptw_run(", """        if script_cache.modules[scriptw_id-1].size > COLD_MAX { return false; }
        if !scriptw_run(""")
    prepare = cut(prepare, "    if candidate.temporary", "    let existing")
    prepare = cut(prepare, "    let prev = g_rt.workers[existing]", "fn rt_restore_from_storage",
                  "    rt_record_restore_failure(name);\n}\n\n")
    prepare = replace(prepare, "ctrl_load_active_deployments(g_storage, res)", "ctrl_load_active_deployments(res)")
    prepare = cut(prepare, "        let now = now_unix_ms();", "        let source = sql_cell_bytes",
                  "        if temp { rt_record_restore_failure(wname); continue; }\n")
    entry = stage(src, loader+prepare, codecs=codecs, native=native)
    text = cut(entry.read_text(), "fn register(", "fn setting(")
    text = replace(text, "    if op != 0 && op != SCRIPTW_STREAM_START",
                   '    if lane == SYNC_LANE { return wrt::host_error("no startup I/O"); }\n'
                   '    if op != 0 && op != SCRIPTW_STREAM_START')
    text = replace(text, "root struct Routes {", """root struct Routes {
    dev_mode: bool = false,
    next_scriptw_id: i64 = 1,
    restore_failures: Span[>..] = [],""")
    text = replace(text, "if !load_routes() { exit(2); }", "if !load_routes() { script_shutdown(); exit(2); }")
    entry.write_text(text)
    return entry


def verify(elf, src):
    sql = (src / "dd_storage.goose").read_text()

    def query(prefix):
        return next(s for s in re.findall('"([^"\\n]*)"', sql) if s.startswith(prefix))

    source = javascript(src.parent)
    insert = query("INSERT INTO deployments (")
    activate = query("INSERT INTO active_deployments (")
    lookup = query("SELECT a.worker_name, d.deployment_id,")
    db = sqlite3.connect(":memory:")
    for table in ["deployments", "active_deployments"]:
        db.execute(query("CREATE TABLE IF NOT EXISTS "+table+" ("))
    for i, (name, key, public) in enumerate([("fixture", "old", True), ("fixture", "new", True),
                                            ("internal", "secret", False), ("other", "third", True)]):
        config = json.dumps(dict(runtime="scriptw", public=public, bindings=[]), separators=(",", ":"))
        db.execute(insert, (key, name, source.decode().replace("fallback", key), config, "[]", "[]", None, i, 0, None))
    for name, key in [("internal", "secret"), ("other", "third")]:
        db.execute(activate, (name, key, 1))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "control.db"

        def backup(key):
            db.execute(activate, ("fixture", key, 4))
            db.commit()
            target = sqlite3.connect(path)
            db.backup(target)
            target.close()
            return {r[0]: r[1] for r in db.execute(lookup)}

        for key in ("old", "new"):
            expected = backup(key)
            assert expected == {"fixture": key, "internal": "secret", "other": "third"}
            before = path.read_bytes()
            with server(elf, b"", 5, cwd=tmp) as (port, stats):
                assert read(port, "ok", host="FIXTURE.example.com:80") == expected["fixture"].encode()
                assert read(port, "ok", host="other.example.com") == expected["other"].encode()
                read(port, "ok", 404, host="internal.example.com")
                read(port, "ok", 404, host="stale.example.com")
                assert read(port, "stream") == FIRST+TAIL
            assert before == path.read_bytes() and list(Path(tmp).iterdir()) == [path]

        def rejected():
            p = subprocess.run([elf, "--allow-files", ".", "--", "1", "12000"], cwd=tmp,
                               capture_output=True, timeout=20)
            assert p.returncode == 2 and not p.stdout, (p.returncode, p.stdout[:80], p.stderr[:160])

        for key in ("secret", "missing"):
            assert backup(key)["fixture"] is None
            rejected()
        backup("old")
        journal = path.with_name("control.db-journal")
        journal.touch()
        rejected()
        journal.unlink()
        db.execute("UPDATE deployments SET source = 'export default {' WHERE deployment_id='old'")
        backup("old")
        rejected()
    db.close()


def install_sqlite(src, checkout):
    data = subprocess.check_output(["git", "-C", checkout, "archive", dd.SQLITE_PIN, "sqlite.goose",
                                    "sqlite/record.goose", "sqlite/create.goose", "scripts/reference.sh"])
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(src, filter="data")


def paired(checkout, script, *extra):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        src = full_dd.sources(work)
        dd.install_tcp(src)
        install_sqlite(src, checkout)

        def check(elf):
            subprocess.run(["bash", "-ec", 'source scripts/reference.sh && /usr/bin/python3 -B "$@"',
                            "gate", Path(script).resolve(), "--oracle", elf, src, *extra], cwd=src, check=True, timeout=180)

        audit(build(src), check, large_host=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("requires Python assertions")
    if len(sys.argv) == 4 and sys.argv[1] == "--oracle":
        verify(Path(sys.argv[2]), Path(sys.argv[3]))
    elif len(sys.argv) == 2:
        paired(sys.argv[1], __file__)
    else:
        raise SystemExit("REQUIRED usage: python3 integration/test_routes.py /path/to/private/goose-sqlite")
