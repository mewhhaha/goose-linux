"""Pinned managed HTTPS fixture registration for the strict DD gate only."""
import io
import os
import subprocess
import sys
import tarfile

import dd
sys.path.insert(0, str(dd.ROOT))
import build

HTTPS = "a8d46e9d831c6124d798c6377eb02ffaaefc8994"


def install(work, checkout, src):
    root = work/"outbound"
    data = subprocess.check_output(["git", "-C", checkout, "archive", HTTPS])
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(root, filter="data")
    # D28 imports test.py to locate goosew during staging. Resolve the
    # already verified Linux toolchain without installing a global binary.
    stage = work/"outbound-tools"
    stage.mkdir()
    build.unpack(stage)
    path = str(stage/build.GOOSE/"bin")+os.pathsep+os.environ["PATH"]
    subprocess.run([sys.executable, "-B", root/"tests/dd/register_http.py", src],
                   cwd=root, env=dict(os.environ, PATH=path), check=True, timeout=180)
    print("Managed HTTP registration", HTTPS, flush=True)
