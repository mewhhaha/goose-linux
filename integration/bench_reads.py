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
    if args.scope:
        if not args.batched_sqlite:
            raise SystemExit("--scope requires --batched-sqlite")
        arms.append(("scoped",args.candidate))
    print("frames per shard",args.frames)
    print("logical CPUs",sorted(os.sched_getaffinity(0)),flush=True)
    cases = (("point",1000),("default",1000),("list",100000))
    if args.nearby:
        cases = tuple(("default",size) for size in (10,257,997,1000))
    for mode,size in cases:
        print("fixture",mode,size,flush=True)
        if (args.diagnostic and mode=="point") or (args.scope and mode!="list"):
            continue
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = io.prepare(root,args.stock,mode,size)
            if args.diagnostic:
                for name,exe in arms[1:3]:
                    events = []
                    status,_,_ = io.run(root,exe,False,mode,size,files,args.frames,None,11,events=events)
                    assert status==200
                    counts = []
                    if args.verify_keys and mode=="default" and name=="candidate":
                        counts = [line.split() for line in events if line.startswith(b"KEYS ")]
                        assert counts == [[b"KEYS",b"3002",b"2997"]]*13,counts[:2]
                        print("verified 2997 of 3002 member names reused on each of 13 snapshots")
                    sends = [line.split() for line in events if line.startswith(b"SEND ")]
                    reads = [line.split() for line in events if line.startswith(b"READ ")]
                    assert len(events)==len(sends)+len(reads)+len(counts) and len(reads)==13,events[:3]
                    rows = []
                    for fields in reads[2:]:
                        assert len(fields)==9,fields
                        row = list(map(int,fields[1:]))
                        assert min(row)>=0 and row[3]>0
                        if mode=="default":
                            assert min(row[4:7])>0 and row[7]==4,row
                        else:
                            assert not any(row[4:]),row
                        rows.append(row[:7])
                    print("diagnostic",mode,name,"guest/RPC residual/bridge/SQL/widen/parse/fragment tail median ms",
                          *(round(median(v)/1e6,3) for v in zip(*rows)),flush=True)
                    if mode=="default":
                        assert len(sends)==13 and all(len(f)==4 and int(f[3])==212025 for f in sends),sends[:2]
                        timings = [list(map(int,f[1:3])) for f in sends[2:]]
                        assert min(map(min,timings))>0
                        print("host",name,"JSON encoding / fragment dispatch median ms",
                              *(round(median(v)/1e6,3) for v in zip(*timings)),flush=True)
                    else:
                        assert not sends
                continue
            pooled = {name:[] for name,_ in arms}
            for i in range(len(arms)):
                for name,exe in arms[i:]+arms[:i]:
                    values = pooled[name]
                    status,pair,cold = io.run(root,exe,name=="stock",mode,size,files,args.frames,None,31,scoped=name=="scoped",durations=values)
                    assert status==200 and len(values)==31*(i+1)
                    print("cohort",i,mode,name,"first ms",cold,"warm p50/p95 ms",pair,flush=True)
            for name,exe in arms:
                times = sorted(pooled[name])
                print("series",mode,name,len(times),"p50/p95 ms, sequential req/s",
                      round(median(times),3),round(times[ceil(.95*len(times))-1],3),
                      round(1000*len(times)/sum(times),2),flush=True)
                maps = []
                status,counts,_ = io.run(root,exe,name=="stock",mode,size,files,args.frames,True,4,scoped=name=="scoped",wal_maps=maps)
                assert status==200
                if args.batched_sqlite and name!="stock":
                    statements = 42 if mode=="list" else 1
                    scans = 32 if name=="scoped" else statements
                    assert counts[1]==4*4096*dict(point=7,default=61,list=224)[mode],counts
                    assert maps==([131072]*(4*scans) if name!="before" and args.frames==33 else []),maps
                    assert counts[3]+sum(maps)==4*(statements*32+scans*args.frames*4120),counts
                print("WAL maps",mode,name,"calls/request, logical bytes/request",len(maps)/4,sum(maps)/4,flush=True)
                print("trace",mode,name,"base calls/bytes, WAL calls/bytes per request",
                      [v/4 for v in counts],flush=True)


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command",required=True)
    build = commands.add_parser("build")
    build.add_argument("variant",choices=("before","candidate","timed-before","timed","direct","direct-timed","direct-keys","direct-rows","direct-rows-map","direct-rows-map-phases","direct-rows-phases","direct-rows-cost","direct-keys-cost","direct-keys-timed","direct-keys-counted"))
    build.add_argument("--batched-sqlite",action="store_true",help="use the pinned experimental pager only in this benchmark")
    for name in ("checkout","codecs","https","output"):
        build.add_argument(name,type=Path)
    run = commands.add_parser("run")
    for name in ("stock","before","candidate"):
        run.add_argument(name,type=Path)
    run.add_argument("--frames",type=int,choices=(1,33),default=33)
    run.add_argument("--scope",action="store_true",help="add the same batched ELF with --test-scoped-list, list only")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--nearby",action="store_true",help="exercise JS snapshots across compact and larger storage trees")
    mode.add_argument("--published",type=Path)
    mode.add_argument("--diagnostic",action="store_true")
    mode.add_argument("--batched-sqlite",action="store_true",help="verify the new WAL transfer shape against the previous pager")
    run.add_argument("--verify-keys",action="store_true",help="require a direct-keys-counted diagnostic candidate")
    args = parser.parse_args()
    if args.command=="run" and args.verify_keys and not args.diagnostic:
        parser.error("--verify-keys requires --diagnostic")
    if args.command=="build":
        import full_dd_native
        args.persist = args.deployment = True
        args.sockets = args.callbacks = args.exercise_js = False
        pin = full_dd_native.PROFILE_SQLITE if args.batched_sqlite else full_dd_native.INDEXED
        print("read provider",pin,flush=True)
        full_dd_native.check(args,pin,read_build=args)
    else:
        measure(args)
