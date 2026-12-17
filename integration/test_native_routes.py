"""Native Scriptw on restored DD routes, using a stock control database."""
from pathlib import Path
import sys
import tempfile

import test_routes
from native_audit import compile_and_audit


def main(checkout):
    def stage(ev, src):
        test_routes.install_sqlite(src, checkout)
        return test_routes.build(src, native=True)

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        elf = compile_and_audit(work, event=True, event_stage=stage)
        test_routes.verify(elf, work/"fixture/server")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("REQUIRED usage: python3 integration/test_native_routes.py /path/to/private/goose-sqlite")
    main(sys.argv[1])
