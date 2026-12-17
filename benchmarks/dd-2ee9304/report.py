"""Check recorded startup schedules and print p50/p95 and paired phase deltas."""
from pathlib import Path
from startup import EXPECTED, SQL
from statistics import median
from math import ceil
import subprocess
import sys



def stats(samples):
    p = sorted(samples)
    return f"{median(p)/1e6:.2f}/{p[ceil(.95*len(p))-1]/1e6:.2f}"


def report(path,profile,driver):
    rows = iter(path.read_text().splitlines())

    def take(*header):
        fields=next(rows).split()
        assert fields[:len(header)]==list(map(str,header)), (header,fields[:len(header)])
        return fields[len(header):]

    def ns(*header):
        return list(map(int,take(*header)))

    from dd_integrated_report import OWNERS
    arms=("native","manifest")
    for mode in ("wall","probe"):
        for arm in arms:
            digest,=take("sha256",profile,mode,arm)
            assert len(bytes.fromhex(digest))==32
            if mode=="wall" and arm=="manifest": assert digest==OWNERS[profile][0]
            for case in ("first","reopen"):
                first = [3,8] if case=="first" else [2,3]
                if arm=="manifest":
                    first[1]+=3 if case=="first" else 1
                assert ns("sync",profile,mode,arm,case)==first+[1,1]*8
            body=take("artifact",profile,mode,arm)
            assert body==list(map(str,EXPECTED))
    print(profile,"verified guest and image",*EXPECTED[:2])
    times={}
    phases={}
    for trial,order in driver.schedule(24):
        for mode in (("wall","probe") if trial%2==0 else ("probe","wall")):
            for arm in order:
                if arm=="current": continue
                for case in driver.CASES:
                    t=ns("wall",profile,trial,mode,arm,case)
                    writes=case in ("first","reopen")
                    assert len(t)==(11 if writes else 3) and min(t)>0 and t[1]>=t[0]+t[2]
                    times[trial,mode,arm,case]=t
                    if mode=="probe":
                        if writes:
                            assert ns("bytes",profile,trial,arm,case)==list(EXPECTED[:2])
                        parts=take("phase",profile,trial,arm,case)
                        p={k:int(v) for k,v in (part.split("=") for part in parts)}
                        required={"init","catalog","listeners","other"}
                        if writes:
                            required.update("parse key read verify load publish submit spawn reply teardown result".split())
                        if case=="first":
                            required.update("scriptw validate codegen serialize seal compile_other persist".split())
                        assert set(p)==required
                        assert len(p)==len(parts) and sum(p.values())==t[0] and min(p.values())>=0
                        if writes:
                            p["executor"]=sum(p[k] for k in ("submit","spawn","reply","teardown","result"))
                        if case=="first":
                            p["compiler"]=sum(p[k] for k in ("scriptw","validate","codegen"))
                            p["child_window"]=sum(p[k] for k in ("compiler","serialize","seal","compile_other"))
                            p["checksums"]=p["verify"]+p["seal"]
                        phases[trial,arm,case]=p
    assert not take("PASS",profile) and next(rows,None) is None

    def show(key,pair):
        x,y=pair
        delta=[b-a for a,b in zip(x,y,strict=True)]
        print(f"{key:17s} {stats(x):>18s} {stats(y):>18s} {median(delta)/1e6:9.3f}",
              *[f"{median(delta[i:i+12])/1e6:9.3f}" for i in (0,12)])

    for case in driver.CASES:
        print(case,"native p50/p95, standalone p50/p95, paired median delta all / first 12 / last 12 (ms)")
        for mode in ("wall","probe"):
            for i,key in enumerate(("ready","through","first")):
                show(mode+"_"+key,[[times[j,mode,arm,case][i] for j in range(24)] for arm in arms])
        if case in ("first","reopen"):
            for arm in arms:
                show(arm+"_probe_bias",[[times[j,mode,arm,case][0] for j in range(24)] for mode in ("wall","probe")])
            for key in phases[0,"native",case]:
                show(key,[[phases[j,arm,case][key] for j in range(24)] for arm in arms])


if __name__=="__main__":
    # Read the pinned schedule and ordinary ELF checksums from the handoff.
    if not __debug__: raise SystemExit("enable assertions")
    assert subprocess.check_output(["git","-C",sys.argv[1],"rev-parse","HEAD"],text=True).strip()==SQL
    assert not subprocess.check_output(["git","-C",sys.argv[1],"status","--porcelain"])
    sys.path.insert(0,str(Path(sys.argv[1])/"tests"))
    import dd_integrated as driver
    for name in ("release","fast"):
        report(Path(sys.argv[2])/(name+".dat"),name,driver)
