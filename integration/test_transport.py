"""The loopback DD Scriptw worker gate. Run with assertions enabled."""
from pathlib import Path
import sys
import tempfile

from dd import prepare, ROOT
import scriptw
import transport
from transport_check import connect, lifecycle, request, serve, exchange

sys.path.insert(0, str(ROOT / "tests"))
from audit import audit


def check(elf):
    lifecycle(elf, "identity", lambda wire, mode: wire, transport.expected)
    with serve(elf, 4, 500) as (port, stats):
        for invalid in (b"bad request\r\n\r\n", request(b"abc", "identity"),
                        b"POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 49153\r\n\r\n"):
            with connect(port) as s:
                s.sendall(invalid)
                assert s.recv(1) == b""
        data = bytes(range(256))
        assert exchange(port, request(data, "identity"), "identity") == transport.expected(data)
    assert stats["rejected"] == 3 and not stats["expired"], stats


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    with tempfile.TemporaryDirectory() as work:
        src = prepare(Path(work)) / "src"
        audit(transport.stage(src, scriptw.interpreted), check)
