"""Replay the pinned SQLite DD workload with ordinary and marked binaries."""
from pathlib import Path
from hashlib import sha256
import subprocess
import sys

EXPECTED = (2250784, 5726965,
            "8f01d49ac738c85f66e061c80daea8e4a0ac9c7ad16270f6bcfa19fb4acc282b",
            "7ae936e04fb205f2c0448d2eb13af5b574112e7ded9a9cc6018ecb730e8cc11f")
SQL = "81159ec5abd7eab3f79a14798b11caaec3784d59"
LABELS = """
main restore lookup prepare artifact read compile js validate codegen serialize seal sealed
compiled install verified loaded image_bytes wasm_bytes published persist executor submit
spawn send received unpack executed restored banner
""".split()
COLD = LABELS[LABELS.index("compile"):LABELS.index("install")]+["persist"]
NO_WORKER = LABELS[LABELS.index("prepare"):LABELS.index("restored")]
marks = {}


def header(stream):
    # Keep DD's own stderr banner and all original assertions.
    while True:
        line = stream.readline()
        if not line.startswith(b"L90 "):
            return line
        _,name,ns = line.decode().split()
        assert name in LABELS and name not in marks and int(ns)>=0
        marks[name] = int(ns)


def phases(case,ready):
    skip = [] if case=="first" else COLD if case=="reopen" else NO_WORKER
    assert list(marks)==[key for key in LABELS if key not in skip], (case,marks)
    t = marks
    # Cross-process timestamps have different origins. Only subtract
    # compiler marks from each other, then subtract durations from wall.
    row = dict(init=t["restore"]-t["main"], catalog=t.get("prepare",t["restored"])-t["lookup"],
               listeners=t["banner"]-t["restored"])
    if not skip:
        row.update(scriptw=t["validate"]-t["js"], validate=t["codegen"]-t["validate"],
                   codegen=t["serialize"]-t["codegen"], serialize=t["seal"]-t["serialize"],
                   seal=t["sealed"]-t["seal"],
                   compile_other=t["compiled"]-t["compile"]-(t["sealed"]-t["js"]),
                   persist=t["executor"]-t["persist"])
    if case in ("first","reopen"):
        row.update(parse=t["artifact"]-t["prepare"], key=t["read"]-t["artifact"],
                   read=t.get("compile",t["install"])-t["read"],
                   verify=t["verified"]-t["install"], load=t["loaded"]-t["verified"],
                   publish=t["published"]-t["loaded"], submit=t["spawn"]-t["submit"],
                   spawn=t["send"]-t["spawn"], reply=t["received"]-t["send"],
                   teardown=t["unpack"]-t["received"], result=t["executed"]-t["unpack"])
        assert min(t["wasm_bytes"],t["image_bytes"])>0
    if ready is not None:
        row["other"] = ready-sum(row.values())
    assert min(row.values())>=0, (case,row)
    return row


def bind(work):
    repo = work/"goose-sqlite"
    assert subprocess.check_output(["git","-C",repo,"rev-parse","HEAD"],text=True).strip()==SQL
    assert not subprocess.check_output(["git","-C",repo,"status","--porcelain"])
    sys.path.insert(0,str(repo/"tests"))
    import dd_integrated as d
    import dd_integrated_report as ref
    from dd_provider_arm import clean
    for name in ("native","dd"):
        clean(work/name)
    assert d.sqlite3.sqlite_version=="3.46.1"
    for name in ("native","timed-native"):
        guest, = (work/name/"out").glob("wtime-*/dd-guest.so")
        assert d.digest(guest)==ref.GUEST
        lib, = [Path(line.split()[2]) for line in subprocess.check_output(
            ["ldd",work/name/"out/dd_server"],text=True).splitlines() if "libsqlite3.so.0 =>" in line]
        assert d.digest(lib)==ref.LIB
    for profile in ("release","fast"):
        assert d.digest(work/profile)==ref.OWNERS[profile][0]
        for name in (profile,"timed-"+profile):
            log=(work/(name+".log")).read_text()
            assert "SQL owner "+d.MANIFEST["sqlite"] in log and "registered 22" in log
            assert "Standalone DD "+("-O0" if profile=="fast" else "-O2") in log
    return d


def evidence(root,version):
    if version not in (9,18):
        return
    file, = [p for p in root.glob("scriptw-*/**/*") if p.is_file()] + [
        p for p in root.glob("scriptw-*") if p.is_file()]
    blob = file.read_bytes()
    assert file.name.endswith(blob[:32].hex()) and sha256(blob[:-32]).digest()==blob[-32:]
    split = 44+int.from_bytes(blob[32:36],"little")
    wasm, image = blob[44:split], blob[split:-32]
    assert wasm.startswith(b"\0asm") and image
    return len(wasm),len(image),sha256(wasm).hexdigest(),sha256(image).hexdigest()


def collector(d, artifacts=None):
    # Consume clock records in memory. Audit launches also compare artifact bodies.
    source = Path(d.__file__)
    assert d.digest(source)=="818b950d7ce8362cf989dfad5582fc9a06654e2b39435dd234748e8d52227ad3"
    old = "banner=proc.stderr.readline()"
    text = source.read_text()
    assert text.count(old)==1
    scope = {"__name__":"startup_probe","take":header}
    exec(compile(text.replace(old,"banner=take(proc.stderr)"),str(source),"exec"),scope)
    if artifacts is not None:
        def checked(root,version):
            d.verify(root,version)
            result = evidence(root,version)
            if result:
                assert result==artifacts.setdefault(version,result)
        scope["verify"] = checked
    return scope["cases"]


def run(work,profile):
    d = bind(work)
    timed = collector(d)
    paths = {}
    bodies = {}
    for mode,prefix in [("wall",""),("probe","timed-")]:
        paths[mode] = dict(native=work/(prefix+"native")/"out/dd_server",manifest=work/(prefix+profile))
        for arm,exe in paths[mode].items():
            print("sha256",profile,mode,arm,d.digest(exe),flush=True)
            artifacts = {}
            for case,events in collector(d,artifacts)(exe,arm,False,True):
                if prefix:
                    phases(case,None)
                    marks.clear()
                if events:
                    fresh = case=="first"
                    first = (3,8) if fresh else (2,3)
                    if arm=="manifest":
                        first=(first[0],first[1]+(3 if fresh else 1))
                    assert events == [first]+[(1,1)]*(d.N-1), events
                    print("sync",profile,mode,arm,case,*[n for e in events for n in e],flush=True)
            assert EXPECTED==artifacts[9]==artifacts[18]==bodies.setdefault(arm,artifacts[9])
            print("artifact",profile,mode,arm,*artifacts[9],flush=True)
    for trial,order in d.schedule(24):
        # Project the original schedule onto the two primary arms. Keep
        # compiler and host builds out of the measurement window.
        for mode in (("wall","probe") if trial%2==0 else ("probe","wall")):
            for arm in order:
                if arm=="current": continue
                sizes = None
                for case,values in (timed if mode=="probe" else d.cases)(paths[mode][arm],arm,False):
                    assert len(values)==(11 if case in ("first","reopen") else 3)
                    assert min(values)>0 and values[1]>=values[0]+values[2]
                    print("wall",profile,trial,mode,arm,case,*values,flush=True)
                    if mode=="probe":
                        info=phases(case,values[0])
                        if case in ("first","reopen"):
                            pair=marks["wasm_bytes"],marks["image_bytes"]
                            if case=="first": sizes=pair
                            assert sizes==pair==bodies[arm][:2]
                            print("bytes",profile,trial,arm,case,*pair)
                        print("phase",profile,trial,arm,case,*(f"{k}={v}" for k,v in info.items()),flush=True)
                        marks.clear()
    print("PASS",profile)


if __name__=="__main__":
    if not __debug__ or len(sys.argv)!=3 or sys.argv[2] not in ("fast","release"):
        raise SystemExit("python3 -B startup.py WORKDIR release|fast")
    run(Path(sys.argv[1]).resolve(),sys.argv[2])
