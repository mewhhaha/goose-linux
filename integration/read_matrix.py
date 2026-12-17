"""Summarize completed bench_reads and snapshot_cost runs without pooling workloads."""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
import sys

import read_cost

ARMS = ("stock","before","candidate")
ALL = (("point",1000),("default",1000),("list",100000))
NEAR = tuple(("default",n) for n in (10,257,997,1000))


def collect(profiles, directory, replay=False):
    print("profile suite frames type entries arm sha256 first0_ms first1_ms first2_ms "
          "p50_ms p95_ms req_s base_bytes wal_bytes map_span_bytes cpu_ns_93 hwm_sum_max_kib".replace(" ","\t"))
    for profile, paths in profiles:
        def output(script, tag, args):
            log = directory/f"{profile}-{tag}.log"
            if not replay:
                with log.open("x") as f:
                    subprocess.run([sys.executable,"-B",Path(__file__).with_name(script+".py"),
                                    *args], stdout=f, check=True)
            return [s.split() for s in log.read_text().splitlines() if s]

        hashes = [sha256(p.read_bytes()).hexdigest() for p in paths]
        assert hashes[0] == read_cost.STOCK and len(set(hashes))==3
        costs = output("snapshot_cost","cost",paths)
        assert [x[2] for x in costs if x[0]=="binary"] == hashes
        for tag,frames,cases in [("single",1,ALL),("pinned",33,ALL),("near",33,NEAR)]:
            flags = ["--nearby"] if tag=="near" else ["--frames",str(frames)]
            lines = output("bench_reads",tag,["run",*paths,*flags])
            assert [x[2] for x in lines if x[0]=="executable"]==hashes
            assert ["frames","per","shard",str(frames)] in lines
            starts = [i for i,x in enumerate(lines) if x[0]=="fixture"]
            assert [(lines[i][1],int(lines[i][2])) for i in starts]==list(cases)
            for index,(case,n) in enumerate(cases):
                group = lines[starts[index]:(starts+[len(lines)])[index+1]]
                for arm,digest in zip(ARMS,hashes,strict=True):
                    samples = [x for x in group if x[0]=="cohort" and x[2:4]==[case,arm]]
                    assert [x[1] for x in samples]==["0","1","2"]
                    first = [float(x[6]) for x in samples]
                    series, = [x for x in group if x[:4]==["series",case,arm,"93"]]
                    wall = list(map(float,series[-3:]))
                    assert min(first+wall)>0 and wall[0]<=wall[1]
                    trace, = [x for x in group if x[:3]==["trace",case,arm]]
                    mapped, = [x for x in group if x[:4]==["WAL","maps",case,arm]]
                    sizes = [int(float(x.rstrip(",]"))) for x in [trace[-3],trace[-1],mapped[-1]]]
                    elapsed,peak = "-", "-"
                    if case=="default" and frames==33 and tag!="pinned":
                        rows = [x for x in costs if x[:2]==["cost",str(n)] and x[3]==arm]
                        assert [x[2] for x in rows]==["0","1","2"]
                        elapsed = sum(int(x[5]) for x in rows)
                        peak = max(int(x[6]) for x in rows)
                    print(profile,tag,frames,case,n,arm,digest,*first,*wall,*sizes,elapsed,peak,sep="\t")


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out",type=Path)
    parser.add_argument("stock",type=Path)
    parser.add_argument("fast",type=Path,nargs=2,metavar="ELF")
    parser.add_argument("release",type=Path,nargs=2,metavar="ELF")
    parser.add_argument("--replay",action="store_true",help="parse existing logs in out")
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True)
    collect([("fast",[args.stock,*args.fast]),("release",[args.stock,*args.release])],args.out,args.replay)
