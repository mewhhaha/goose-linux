"""Compose real DD control writes and native public generations over a private channel."""
from contextlib import ExitStack
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

import generation
import live_dd
import test_control_owner as owner
import test_routes
from native_audit import compile_and_audit


def packet(serial, key, frame):
    return struct.pack("<cQI",b"S",serial,len(key))+key+frame


def stage(host, key, frame):
    host.channel.sendall(packet(host.serial,key,frame))
    pid = host.receive("stage")
    host.serial += 1
    assert pid > 0
    return pid


def reject(host, active, previous, key, frame):
    for message in (packet(host.serial-1,key,frame),packet(host.serial,key,frame).ljust(65537,b"x")):
        host.channel.sendall(message)
        assert host.receive("invalid") == active
    for wrong, data in ((b"mismatch",frame),(key,frame[:-1]),(key,frame+b"x"),
                        (key,frame[:9]+b"\xff"*4+frame[13:])):
        stage(host,wrong,data)
        assert host.command("R","failed") == active
        host.joined(active)
        assert live_dd.ev.read(host.port,"ok") == previous


def verify(server, control, oracle, *, transition=live_dd.exchange, workers=2, inspect=None):
    # A new supervisor can only learn the current route via a new restore
    # from the live DB. Its directory never contains a DB or a route file.
    phases = []
    with ExitStack() as stack:
        host = active = previous = None

        def publish(phase, version, key, frame):
            nonlocal host, active, previous
            phases.append(phase)
            if phase in ("start","after-cut","restart","recovered"):
                stack.close()
                root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
                host = stack.enter_context(live_dd.server(server,root))
                active = stage(host,key,frame)
                host.ready(active)
                host.activate(active)
            else:
                reject(host,active,previous,key,frame)
                pending = stage(host,key,frame)
                host.ready(pending)
                retired = {active,*live_dd.usage(active)}
                transition(host,previous,version,pending)
                active = pending
                host.joined(active)
                assert all(not Path(f"/proc/{pid}").exists() for pid in retired)
            assert live_dd.ev.read(host.port,"ok") == version
            if inspect:
                inspect(host,active,version)
            counts = live_dd.sample(host,active,workers)
            assert not list(host.path.parent.iterdir())
            print("owner frame",phase,version,len(frame),counts,flush=True)
            previous = version

        owner.verify(control,oracle,on_active=publish)
    assert phases == ["start","replace","after-cut","restart","rollback","recovered"], phases


def main(checkout, oracle, *, core):
    def select(ev, src):
        return generation.install(test_routes.build(src,native=True,committed=True),committed=True,core=core)

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        control = work/"control"
        control.mkdir()
        sql = owner.build(control,checkout)
        elf = compile_and_audit(work,event=True,event_stage=select)
        subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -B "$@"',
                        "gate",Path(__file__).resolve(),"--oracle",elf,sql,oracle.resolve(),str(1 if core else 2)],
                       cwd=control,timeout=180,check=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    if len(sys.argv) == 6 and sys.argv[1] == "--oracle" and sys.argv[5] in ("1","2"):
        verify(*map(Path,sys.argv[2:5]),workers=int(sys.argv[5]))
    elif len(sys.argv) == 3 or (len(sys.argv) == 4 and sys.argv[1] == "--core"):
        main(Path(sys.argv[-2]),Path(sys.argv[-1]),core=len(sys.argv)==4)
    else:
        raise SystemExit("REQUIRED usage: test_persistent.py [--core] ../goose-sqlite /path/to/stock/dd_server")
