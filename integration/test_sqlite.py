"""Run goose-sqlite's own rollback tests with this checkout as its host."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
REV = "db99a57f6a85a4c09ee28b3a8d74b2ee736f8bce"


def verify(checkout):
    snapshot = subprocess.check_output(["git", "-C", checkout, "archive", REV])
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        with tarfile.open(fileobj=io.BytesIO(snapshot)) as archive:
            archive.extractall(stage, filter="data")
        entry = stage / "shard_io.goose"
        shutil.copyfile(stage / "tests/linux/shard_io.goose", entry)
        (stage / "linux").symlink_to(ROOT / "src/linux")
        for opt in ("-O0", "-O2"):
            env = dict(os.environ, GOOSE_OPT=opt, GOOSEW_DAEMON="0")
            for name in ("GOOSEW", "WTIME_AOT", "BUILD_OUT"):
                env.pop(name, None)
            subprocess.run(["./build.sh", opt], cwd=stage, env=env, check=True, timeout=180)
            subprocess.run(["./build.py", entry], cwd=ROOT, env=env, check=True, timeout=240)
            subprocess.run([sys.executable, "tests/audit.py", entry], cwd=ROOT, env=env,
                           check=True, timeout=300)
            shutil.copy(ROOT / "build/shard_io.elf", stage / "out/shard-io")
            subprocess.run(["bash", "-ec", "source scripts/reference.sh && "
                            "/usr/bin/python3 -B tests/gate.py linux"],
                           cwd=stage, env=env, check=True, timeout=180)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("python3 integration/test_sqlite.py /path/to/goose-sqlite")
    verify(sys.argv[1])
