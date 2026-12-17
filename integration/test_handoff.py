"""Offline DD control handoff from the pinned stock loopback oracle."""
from contextlib import closing, contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time

from test_event import FIRST, TAIL, javascript, read, server
from test_routes import paired

STOCK = "38ab9ebcaff9c8696d4026b0a59167ed4518f2dcd498faa689808e5cb3a86179"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def api(port, token, path, command=None):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=20)) as c:
        c.request("GET" if command is None else "POST", path,
                  None if command is None else json.dumps(command).encode(),
                  {"Authorization": "Bearer "+token, "Content-Type": "application/json"})
        r = c.getresponse()
        body = r.read()
        assert r.status == 200, (path, r.status, body[:120])
        return json.loads(body)


@contextmanager
def stock(exe, root, *, public_ready=False):
    if hashlib.sha256(exe.read_bytes()).hexdigest() != STOCK:
        raise SystemExit("unexpected stock DD oracle digest")
    token = secrets.token_hex(24)
    public, private = free_port(), free_port()
    while public == private:
        private = free_port()
    data = root / "data"
    args = [exe, "--bind-public-addr", f"127.0.0.1:{public}", "--bind-private-addr",
            f"127.0.0.1:{private}", "--private-token", token, "--data-dir", data,
            "--public-base-domain", "example.com"]
    with subprocess.Popen(args, cwd=root, env={"PATH": os.environ["PATH"], "DD_SCRIPTW_NATIVE": "0"}) as p:
        try:
            for _ in range(8000 if public_ready else 160):
                assert p.poll() is None, "oracle exited"
                try:
                    if public_ready:
                        assert read(public,"healthz") == b'{"ok":true}'
                    else:
                        api(private, token, "/readyz")
                    break
                except OSError:
                    time.sleep(.001 if public_ready else .05)
            else:
                raise TimeoutError("stock DD startup")
            yield public, data / "control.db", lambda path, obj: api(private, token, path, obj)
        finally:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    p.kill()
                    raise


def snapshots(src, exe):
    source = javascript(src.parent).decode()
    with tempfile.TemporaryDirectory() as tmp, stock(exe, Path(tmp)) as (public, db, post):
        def deploy(name, value):
            obj = dict(name=name, source=source.replace("fallback", value), assets=[], server_modules=[],
                       config=dict(runtime="scriptw", public=name != "internal", bindings=[]), temporary=False)
            return post("/v1/deploy", obj)["deployment_id"]

        old = deploy("fixture", "first-version")
        deploy("internal", "hidden")
        new = deploy("fixture", "second-version")
        assert old != new
        for key, expected in [(new, b"second-version"), (old, b"first-version")]:
            if key == old:
                assert post("/v1/admin/rollback", dict(worker="fixture", deployment_id=old))["deployment_id"] == old
            assert read(public, "ok") == expected
            assert read(public, "stream") == FIRST+TAIL
            read(public, "ok", 404, host="internal.example.com")
            with tempfile.TemporaryDirectory() as isolated:
                image = Path(isolated) / "control.db"
                with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True)) as live, \
                     closing(sqlite3.connect(image)) as backup:
                    live.backup(backup)
                    assert backup.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
                    assert backup.execute("SELECT deployment_id FROM active_deployments WHERE worker_name='fixture'").fetchone() == (key,)
                    assert backup.execute("SELECT count(*) FROM deployments WHERE worker_name='fixture'").fetchone() == (2,)
                yield image, expected


def verify(elf, src, exe):
    for image, expected in snapshots(src, exe):
        isolated = image.parent
        before = image.read_bytes()
        with server(elf, b"", 3, cwd=isolated) as (port, stats):
            assert read(port, "ok") == expected
            assert read(port, "stream") == FIRST+TAIL
            read(port, "ok", 404, host="internal.example.com")
        assert image.read_bytes() == before and list(isolated.iterdir()) == [image]
        print("stock backup and direct restart agree", expected)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Python assertions required")
    if len(sys.argv) == 5 and sys.argv[1] == "--oracle":
        verify(*map(Path, sys.argv[2:]))
    elif len(sys.argv) == 3:
        paired(sys.argv[1], __file__, Path(sys.argv[2]).resolve())
    else:
        raise SystemExit("REQUIRED usage: python3 integration/test_handoff.py ../goose-sqlite /path/to/stock/dd_server")
