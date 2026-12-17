"""Measure server process trees separately from VM diagnostics and syscall traces."""
import argparse
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
import time

import read_cost as io


def tree(pid):
    # DD starts in its own session. Include every process in that session.
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = path.read_text().rsplit(")",1)[1].split()
        except (FileNotFoundError,ProcessLookupError):
            continue
        if int(fields[3])==pid:
            yield int(path.parent.name)


def measure(root,files,arms,size):
    for i in range(len(arms)):
        for name,exe in arms[i:]+arms[:i]:
            samples = []
            def meter(pid):
                samples.append({p:time.clock_gettime_ns((~p << 3)|2) for p in tree(pid)})
                if len(samples)==2:
                    first,last = samples
                    assert first.keys()==last.keys()
                    peaks = []
                    for p in last:
                        peak, = [int(line.split()[1]) for line in Path(f"/proc/{p}/status").read_text().splitlines()
                                 if line.startswith("VmHWM:")]
                        peaks.append(peak)
                    print("cost",size,i,name,len(last),sum(last.values())-sum(first.values()),
                          sum(peaks),exe.stat().st_size,len(io.value(1000)),flush=True)
            status,_,_ = io.run(root,exe,name=="stock","default",size,files,33,None,31,meter=meter)
            assert status==200 and len(samples)==2


def vm(root,files,arms,size):
    for name,exe in arms[1:]:
        events = []
        status,_,_ = io.run(root,exe,False,"default",size,files,33,None,11,events=events)
        assert status==200 and len(events)==26
        for i in range(13):
            send,counts = events[2*i:2*i+2]
            assert send.startswith(b"SEND ") and counts.startswith(b"VM "),(send,counts)
            sql,cells,payload = map(int,send.split()[1:])
            assert cells==3*(size+1)
            assert (payload==sql+1)==(name=="candidate")
            units,strings,objects,props = map(int,counts.split()[1:])
            print("spans",size,i,name,sql,cells,payload,(payload+61439)//61440,units,strings,objects,props)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("stock","before","candidate"):
        parser.add_argument(name,type=Path)
    parser.add_argument("--vm",action="store_true",help="use direct-keys-cost and direct-rows-cost executables")
    args = parser.parse_args()
    if not __debug__ or sqlite3.sqlite_version!="3.46.1" or sha256(args.stock.read_bytes()).hexdigest()!=io.STOCK:
        raise SystemExit("use pinned DD and SQLite 3.46.1 with assertions")
    arms = [(name,getattr(args,name).resolve()) for name in ("stock","before","candidate")]
    for name,exe in arms:
        print("binary",name,sha256(exe.read_bytes()).hexdigest())
    for size in (10,257,997,1000):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = io.prepare(root,args.stock,"default",size)
            (vm if args.vm else measure)(root,files,arms,size)
