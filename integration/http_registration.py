"""Pinned managed HTTPS fixture registration for the strict DD gate only."""
import io
import os
import subprocess
import sys
import tarfile

import dd
sys.path.insert(0, str(dd.ROOT))
import build

HTTPS = "bd0a340167ffc76c9d51b53e12c6bd4bc18a96f8"


def staging_env(work):
    path = str(work/"outbound-tools"/build.GOOSE/"bin")+os.pathsep+os.environ["PATH"]
    return dict(os.environ, PATH=path)


def install(work, checkout, src, exercise):
    root = work/"outbound"
    data = subprocess.check_output(["git", "-C", checkout, "archive", HTTPS])
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(root, filter="data")
    # D28 imports test.py to locate goosew during staging. Resolve the
    # already verified Linux toolchain without installing a global binary.
    stage = work/"outbound-tools"
    stage.mkdir()
    build.unpack(stage)
    entry = "full_js.py" if exercise else "register_evp.py"
    subprocess.run([sys.executable, "-B", root/"tests/dd"/entry, src],
                   cwd=root, env=staging_env(work), check=True, timeout=180)
    print("Managed HTTP and WebCrypto registration", HTTPS, entry, flush=True)


def wire_store(work, src):
    root = work/"outbound"
    subprocess.run([sys.executable,"-B",root/"tests/dd/register_store.py",src],
                   cwd=root,env=staging_env(work),check=True,timeout=30)


def exercise_js(work, server, *, persist, deployment=False):
    root = work/"outbound"
    # D33 builds its own admission supervisor with its separately
    # pinned tools. The server above still uses the Linux toolchain.
    subprocess.run(["sh",root/"scripts/toolchain.sh"],cwd=root,check=True,timeout=180)
    stage = root/"build/tools"
    path = os.pathsep.join((str(stage/"goose-to-wasm-v2026.6-5-linux-x64/bin"),str(stage),os.environ["PATH"]))
    profile = "fast" if build.OPT == "-O0" else "release"
    if persist:
        deployment_case(root,deployment)
        # D39 calls live_registered.stock in-process. Give that reader
        # the same verified SQLite oracle as the Scriptw recovery checks.
        subprocess.run(["bash","-ec",'source scripts/reference.sh && /usr/bin/python3 -uB "$@"',
                        "deployed",root/"tests/dd/deployed.py",profile,server,dd.ROOT/"integration"],
                       cwd=work,env=dict(os.environ,PATH=path,GOOSEW_DAEMON="0"),check=True,timeout=180)
        if deployment:
            return
    subprocess.run([sys.executable,"-uB",root/"tests/dd/js_fetch.py","--profile",profile,
                    "--registered",server],cwd=root,env=dict(os.environ,PATH=path,GOOSEW_DAEMON="0"),
                   check=True,timeout=200)


def deployment_case(root, ordinary):
    """Update only the disposable D39 client for the SQLite overflow contract."""
    from event_loop import replace, cut
    path = root/"tests/dd/deployed.py"
    code = cut(path.read_text(),"    # This pinned SQL provider", "    assert second != first",r'''    oversized = deployment("second")
    oversized["source"] += "\n//"+"x"*4096
    assert len(oversized["source"].encode()) == 5610
    server.reject(deploy,oversized)
    second = server.post(deploy,oversized)
''')
    code = replace(code, 'second:deployment("second")["source"]', 'second:oversized["source"]')
    code = replace(code, '    command = dict(worker="fixture",deployment_id=first)', '''    # An above-limit request must preserve the active version and warm key.
    rejected = dict(oversized,source=oversized["source"]+"x"*(12289-5610))
    assert len(rejected["source"].encode()) == 12289
    server.reject(deploy,rejected,503)
    server.check("version","second")
    server.check("read",oracle["second"][0])
    command = dict(worker="fixture",deployment_id=first)''')
    if ordinary:
        # Keep admission and the real deployed JS key checks. This path
        # runs no outbound requests, revocations or in-flight TLS tests.
        code = cut(code, '        server.proxy(root,oracle[version][1])', '    deploy = ',
                   '        print("PASS active version and fresh JS key",version,flush=True)\n\n')
        code = cut(code,'    server.proxy(root,None,address=', '    server.reject(deploy,deployment("second"))','')
        start = code.index('    with live.ev.request(server.public,"proxy") as pending:')
        code = code[:start]+'''    assert server.post(rollback,command) == first
    verify("first")
    host.drain()
    live.stock(host.grant,first,history)
    assert host.activate(policy)
    server = host.running
    verify("first")
    host.drain()
    live.stock(host.grant,first,history)
    print("PASS authenticated deployment 5610, restart, 12289 rejected, rollback, restart and stock integrity",flush=True)


'''+code[code.index('if __name__ == "__main__":'):]
    path.write_text(code)
