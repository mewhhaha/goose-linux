"""Connect the pinned independent Memory oracle to two real delivery leases."""
import io
import os
import subprocess
import sys
import tarfile

import dd
from event_loop import replace

sys.path.insert(0,str(dd.ROOT))
import build


def prepare(work, checkout, pin):
    data = subprocess.check_output(["git","-C",checkout,"archive",pin,
        "scripts/dd_stock.sh", "tests/dd_mutations.py", "tests/dd_callbacks.py", "tests/dd_oracle.py",
        "tests/wal_append.py", "tests/dd/transport.goose", "tests/dd/consumer.goose",
        "tests/dd/state_trace.goose"])
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(work, filter="data")
    # The independent consumer uses the same verified direct compiler.
    # It runs stock SQL via the oracle process outside the candidate.
    oracle = work/"oracle"
    oracle.mkdir()
    server = dd.unpack_dd(oracle)
    tools = work/"toolchain"
    runtime = tools/"wtime"
    runtime.mkdir()
    build.unpack(runtime)
    (tools/build.GOOSE).symlink_to(runtime/build.GOOSE)
    subprocess.run(["bash","-ec",'source scripts/dd_stock.sh && build_stock_consumer "$1" out "$2"',
                    "stock",server,build.OPT],cwd=work,timeout=90,check=True,
                   env=dict(os.environ,GOOSEW_DAEMON="0"))

    # Leave SQL, comparisons, cut points and recovery checks intact.
    # Acknowledge the first reset before releasing the live transaction.
    # The second is delivered after dequeue, even for explicit rejection.
    path = work/"tests/dd_mutations.py"
    code = replace(path.read_text(), "with ev.adopt_orphans(),", "with ExitStack() as leases, ev.adopt_orphans(),")
    code = replace(code, "        try:\n            db.execute(\"BEGIN\")", '''        try:
            if mode == "cancel":
                assert select.select([p.stdout],[],[],15)[0]
                port = int(p.stdout.readline())
                first = request(leases,port,"group/0")
                late = request(leases,port,"group/2")
            db.execute("BEGIN")''')
    code = replace(code,"                assert len(children(p))==4",'''                assert len(children(p))==4
                if mode=="cancel" and barrier=="writing":
                    drop(p,first,0)''')
    code = replace(code,'                    out,err = p.communicate(input=b"abort\\n",timeout=10)',
                   '''                    p.stdin.write(b"abort\\n")
                    expect(p,b"queued")
                    drop(p,late,2)
                    out,err = p.communicate(timeout=10)''')
    code = replace(code, "            else:\n                out,err = p.communicate(timeout=10)",'''            else:
                if mode=="cancel":
                    expect(p,b"queued")
                    drop(p,late,2)
                out,err = p.communicate(timeout=10)''')
    path.write_text("""from contextlib import ExitStack
import select
from test_shard_sockets import request, drop
""" + code)
