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
from test_threads import build, check_linker, check_queue

REV = "a0aca4fe26524274a259fbf1b4eef3539caa39ef"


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
        # Attach only to the transient native linker source after extraction.
        folder = tree / "tests/dd"
        module = folder / "native.py"
        marker = "    spec = importlib.util.spec_from_file_location("
        code = module.read_text()
        if code.count(marker) != 1:
            raise ValueError("HTTPS linker staging changed")
        module.write_text(code.replace(marker, "    install_bindings(stage)\n" + marker))
        sys.path.insert(0, str(folder))
        import native
        if native.REV != build.REV:
            raise ValueError("wtime source mismatch")
        native.install_bindings = build.install_runner_bindings
        with tempfile.TemporaryDirectory(dir=tree) as tmp:
            stage = Path(tmp)
            compiler = native.linker(stage, build.OPT)
            check_linker(compiler, stage)
            return check_queue(compiler, stage, folder / "thread_probe.goose", native.GOOSEW)


if __name__ == "__main__":
    sys.exit(test(sys.argv[1]))
