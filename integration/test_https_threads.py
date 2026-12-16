"""Use the HTTPS checkout's exact compiler, queue probe and linker factory."""
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_threads import build, static_elf

REV = "9170a8417d3c09fe2e5ea575591e332bc954f185"


def test(repo):
    data = subprocess.check_output(["git", "-C", repo, "archive", REV])
    with tempfile.TemporaryDirectory() as work:
        tree = Path(work)
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            archive.extractall(tree, filter="data")
        subprocess.run(["sh", "scripts/toolchain.sh"], cwd=tree, check=True)
        tools = tree / "build/tools"
        os.environ["PATH"] = os.pathsep.join(map(str, [
            tools / "goose-to-wasm-v2026.6-5-linux-x64/bin", tools, os.environ["PATH"]]))
        subprocess.run([sys.executable, tree / "tests/check-tools.py"], check=True)
        # Use the consumer's own linker hook and unmodified probe logic.
        # Only the explicitly extended build is the candidate here.
        sys.path.insert(0, str(tree / "tests/dd"))
        import affinity
        import native
        import thread_probe
        if native.REV != build.REV:
            raise ValueError("wtime source mismatch")
        profile = "fast" if build.OPT == "-O0" else "release"
        with tempfile.TemporaryDirectory(dir=tree) as tmp:
            stage = Path(tmp)
            driver = native.linker(stage, build.OPT, bindings=build.install_runner_bindings)
            affinity.check(driver, stage, profile)
            compilers = [("affinity", driver, ["--guard-pages"])]
            for case, expected in (("control", b"capacity\n"), ("marker", b""), ("probe", b"received\n")):
                if thread_probe.probe(stage, profile, compilers, case, expected):
                    raise AssertionError(f"{case} blocked with the extended linker")
                static_elf(stage / f"{case}-affinity")
        return 0


if __name__ == "__main__":
    sys.exit(test(sys.argv[1]))
