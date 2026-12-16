"""Run goose-sqlite's own rollback and live WAL tests with this checkout as its host."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
REV = "a8ec259f4a8a2764ffc8a13e592d54fc0f3c56be"


def verify(checkout):
    snapshot = subprocess.check_output(["git", "-C", checkout, "archive", REV])
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        with tarfile.open(fileobj=io.BytesIO(snapshot)) as archive:
            archive.extractall(stage, filter="data")
        entries = {"shard_io": "shard-io", "wal_read": "wal-read"}
        for name in entries:
            shutil.copyfile(stage / f"tests/linux/{name}.goose", stage / f"{name}.goose")
        (stage / "linux").symlink_to(ROOT / "src/linux")
        for opt in ("-O0", "-O2"):
            env = dict(os.environ, GOOSE_OPT=opt, GOOSEW_DAEMON="0")
            for name in ("GOOSEW", "WTIME_AOT", "BUILD_OUT"):
                env.pop(name, None)
            subprocess.run(["./build.sh", opt], cwd=stage, env=env, check=True, timeout=180)
            for source, binary in entries.items():
                entry = stage / f"{source}.goose"
                subprocess.run(["./build.py", entry], cwd=ROOT, env=env, check=True, timeout=240)
                subprocess.run([sys.executable, "tests/audit.py", entry], cwd=ROOT, env=env,
                               check=True, timeout=300)
                shutil.copy(ROOT / f"build/{source}.elf", stage / "out" / binary)
            # The stock WAL writer uses the consumer’s pinned DD SQL transport.
            subprocess.run(["./scripts/dd.sh", opt, "fast" if opt == "-O0" else "release"],
                           cwd=stage, env=env, check=True, timeout=300)
            subprocess.run(["bash", "-ec", "source scripts/reference.sh && "
                            "/usr/bin/python3 -B tests/gate.py linux && "
                            "/usr/bin/python3 -B tests/gate.py wal-reader"],
                           cwd=stage, env=env, check=True, timeout=240)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("python3 integration/test_sqlite.py /path/to/goose-sqlite")
    verify(sys.argv[1])
