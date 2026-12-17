"""Ordinary signed DD deployments through the pinned provider's public test APIs."""
from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile

import live_registered as live


def run(profile, binary, provider):
    sys.path.insert(0,str(provider/"tests/dd"))
    import deployed as dd
    from native import build
    dd.live = live
    writer = build(profile,"admission")
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        dd.certificates(root)
        key, public = dd.issuer(root,"sign.key")
        first, second = (dd.deployment(v) for v in ("first","second"))
        second["source"] += "\n//"+"x"*4096
        rejected = dict(second,source=second["source"]+"x"*(12289-5610))
        assert [len(x["source"].encode()) for x in (second,rejected)] == [5610,12289]
        releases = [dd.release(x) for x in (first,second,rejected)]
        policy = dd.signed(key,public,(root/"ca.pem").read_bytes(),10,[dd.row(7,"fixture",releases)])
        services = dd.provision(stack,root,policy)

        def launch(*args, **kw):
            return dd.Server(*args,**kw,budget=4000)

        host = dd.Supervisor(stack,root,writer,binary,services,controller=launch)
        oracle = {v:dd.reference(v)[0] for v in ("first","second")}
        assert oracle["first"] != oracle["second"]

        def verify(version):
            server.check("version",version)
            server.check("read","empty")
            server.check("init","imported")
            server.check("read",oracle[version])
            print("PASS active version and fresh JS key",version,flush=True)

        def boot():
            assert host.activate(policy)
            return host.running

        deploy, rollback = "/v1/deploy","/v1/admin/rollback"
        server = boot()
        server.reject(deploy,first)
        old = server.post(deploy,first)
        verify("first")
        server.reject(deploy,second)
        new = server.post(deploy,second)
        assert old != new
        verify("second")
        history = {old:first["source"],new:second["source"]}
        host.drain()
        live.stock(host.grant,new,history)
        server = boot()
        verify("second")
        server.reject(deploy,rejected,503)
        server.reject(deploy,dict(first,source=first["source"]+" "),400)
        server.check("version","second")
        server.check("read",oracle["second"])
        command = dict(worker="fixture",deployment_id=old)
        server.reject(rollback,command)
        server.reject(rollback,dict(command,worker="other"),404)
        assert server.post(rollback,command) == old
        verify("first")
        host.drain()
        live.stock(host.grant,old,history)
        server = boot()
        verify("first")
        host.drain()
        live.stock(host.grant,old,history)
        print("PASS authenticated deployment 5610, restart, 12289 rejected, rollback, restart and stock integrity")


if __name__ == "__main__":
    if len(sys.argv) != 4 or not __debug__:
        raise SystemExit("requires profile, disposable registered server and pinned HTTPS archive")
    run(sys.argv[1],Path(sys.argv[2]).resolve(),Path(sys.argv[3]).resolve())
