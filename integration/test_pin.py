"""Use DD's actual executor pin call and inspect the calling worker's task mask."""
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile

from dd import ROOT, unpack_dd
from test_dd import children

sys.path.insert(0, str(ROOT/"tests"))
from audit import audit

PROBE = """
struct Ready { lane: i64 }
struct Done { stop: i64 }
    // PIN_WORKER
    assert(qput(Ready { core }));
    let _ = qget<Done>();
}

fn main() {
    let ordinal = arg_count()-1;
    assert(posix_pin_cpu(-1) == -1 && posix_pin_cpu(1024) == -1);
    let worker = thread_spawn(script_core,ordinal,1);
    let ready = qget<Ready>();
    assert(ready.lane == ordinal);
    write_stdout("ready\\n");
    var line: u8[>..] = [];
    assert(read_line(line));
    assert(qput(Done { 0 }));
    thread_wait(worker);
}
"""


def verify(elf):
    cpus = sorted(os.sched_getaffinity(0))
    restricted = sorted({cpus[0],cpus[-1]})
    for index in range(len(restricted)+1):
        with subprocess.Popen([elf]+["slot"]*index,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,env={},start_new_session=True,
                              preexec_fn=lambda: os.sched_setaffinity(0,restricted)) as p:
            try:
                assert select.select([p.stdout],[],[],5)[0] and p.stdout.readline() == b"ready\n"
                worker, = children(p)
                assert os.sched_getaffinity(p.pid) == set(restricted)
                expected = {restricted[index]} if index < len(restricted) else set(restricted)
                assert os.sched_getaffinity(int(worker)) == expected
                assert p.communicate(b"done\n",timeout=5) == (b"",b"") and p.returncode == 0
                print("ordinal",index,"worker mask",expected,"parent",restricted)
            finally:
                if p.poll() is None:
                    os.killpg(p.pid,9)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        src = unpack_dd(Path(tmp))/"src"
        host = (src/"scriptw/host.goose").read_text()
        start = host.index("extern fn posix_pin_cpu(")
        entry = host[start:host.index("    var pool =",start)]
        if entry.count("let _ = posix_pin_cpu(core);") != 1:
            raise ValueError("DD executor affinity contract changed")
        source = src/"pin.goose"
        source.write_text("import std;\nimport os;\n"+PROBE.replace("    // PIN_WORKER",entry))
        audit(source, verify)
