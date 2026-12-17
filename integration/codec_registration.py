"""Stage the audited encoder selector only from a pinned private archive."""
import importlib.util
import io
import subprocess
import tarfile

import dd

CODECS = "eebb064cd85299176fb1c410e9edee93063731c3"


def install(work, checkout, tree):
    data = subprocess.check_output(["git", "-C", checkout, "archive", CODECS, "src/codecs",
                                    "integration/dd_owner.py", "integration/dd_owner.goose"])
    root = work/"provider"
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(root, filter="data")
    spec = importlib.util.spec_from_file_location("dd_owner", root/"integration/dd_owner.py")
    selector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(selector)
    if selector.ROOT != root or dd.REV != "ca6dff2f2a5a09cafd2ce8e27f53ab5fccdcbeae":
        raise ValueError("encoder consumer revision mismatch")
    selector.install(tree, full=True)
    print("DD encoder owner", CODECS, flush=True)
