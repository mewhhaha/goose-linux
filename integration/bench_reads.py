"""L82. Paired L80 fixtures and separate staged JS cost attribution."""
import argparse
from hashlib import sha256
from math import ceil
import os
from pathlib import Path
from statistics import median
import sqlite3
import tempfile

import read_cost as io


def checked(path):
    digest = sha256(path.read_bytes()).hexdigest()
    print("executable", path.name, digest, flush=True)
    return digest


def measure(args):
    if sqlite3.sqlite_version != "3.46.1" or checked(args.stock) != io.STOCK:
        raise SystemExit("requires pinned stock DD and SQLite 3.46.1")
    arms = [("stock",args.stock),("before",args.before),("candidate",args.candidate)]
    if args.published:
        if checked(args.published) not in {
            "ae1be19bb8722719e8c0c1e74a9b5b03399848bb61da2755adf5f22ff000ba75",
            "7c122c25520b3233ddfc4895c51ddfcb4bfa20bb438df30694b8ab4118bf29c5",
        }:
            raise SystemExit("unrecognized L80 executable")
        arms.append(("published",args.published))
    assert checked(args.before)!=checked(args.candidate)
    print("logical CPUs",sorted(os.sched_getaffinity(0)),flush=True)
    for mode,size in (("point",1000),("default",1000),("list",100000)):
        if args.diagnostic and mode=="point":
            continue
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = io.prepare(root,args.stock,mode,size)
            if args.diagnostic:
                for name,exe in arms[1:3]:
                    events = []
                    status,_,_ = io.run(root,exe,False,mode,size,files,33,None,11,events=events)
                    assert status==200 and len(events)==13
                    rows = []
                    for line in events[2:]:
                        fields = line.split()
                        assert len(fields)==5 and fields[0]==b"READ",line
                        row = list(map(int,fields[1:]))
                        assert min(row)>=0 and row[3]>0
                        rows.append(row)
                    print("diagnostic",mode,name,"guest/RPC residual/bridge/SQL median ms",
                          *(round(median(v)/1e6,3) for v in zip(*rows)),flush=True)
                continue
            pooled = {name:[] for name,_ in arms}
            for i in range(len(arms)):
                for name,exe in arms[i:]+arms[:i]:
                    values = pooled[name]
                    status,pair,cold = io.run(root,exe,name=="stock",mode,size,files,33,None,31,durations=values)
                    assert status==200 and len(values)==31*(i+1)
                    print("cohort",i,mode,name,"first ms",cold,"warm p50/p95 ms",pair,flush=True)
            for name,exe in arms:
                times = sorted(pooled[name])
                print("series",mode,name,len(times),"p50/p95 ms, sequential req/s",
                      round(median(times),3),round(times[ceil(.95*len(times))-1],3),
                      round(1000*len(times)/sum(times),2),flush=True)
                status,counts,_ = io.run(root,exe,name=="stock",mode,size,files,33,True,4)
                assert status==200
                print("trace",mode,name,"base calls/bytes, WAL calls/bytes per request",
                      [v/4 for v in counts],flush=True)


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command",required=True)
    build = commands.add_parser("build")
    build.add_argument("variant",choices=("before","candidate","timed-before","timed"))
    for name in ("checkout","codecs","https","output"):
        build.add_argument(name,type=Path)
    run = commands.add_parser("run")
    for name in ("stock","before","candidate"):
        run.add_argument(name,type=Path)
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--published",type=Path)
    mode.add_argument("--diagnostic",action="store_true")
    args = parser.parse_args()
    if args.command=="build":
        import full_dd_native
        args.persist = args.deployment = True
        args.sockets = args.callbacks = args.exercise_js = False
        full_dd_native.check(args,full_dd_native.INDEXED,read_build=args)
    else:
        measure(args)
