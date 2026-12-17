"""Live activation and rollback on one inherited native DD listener."""
from pathlib import Path
import subprocess
import sys
import tempfile

import generation
import live_dd
import test_routes
from native_audit import compile_and_audit


def verify(elf, oracle):
    live_dd.exercise(elf,oracle)
    live_dd.cancel(elf,oracle)
    live_dd.compare(elf,oracle)


def main(checkout, oracle):
    def stage(ev, src):
        test_routes.install_sqlite(src,checkout)
        return generation.install(test_routes.build(src,native=True))

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        elf = compile_and_audit(work,event=True,event_stage=stage)
        subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -B "$@"',
                        "gate",Path(__file__).resolve(),"--oracle",elf,oracle],
                       cwd=work/"fixture/server",timeout=240,check=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    if len(sys.argv) == 4 and sys.argv[1] == "--oracle":
        verify(*map(Path,sys.argv[2:]))
    elif len(sys.argv) == 3:
        main(*[Path(p).resolve() for p in sys.argv[1:]])
    else:
        raise SystemExit("REQUIRED usage: python3 integration/test_generation.py ../goose-sqlite /path/to/stock/dd_server")
