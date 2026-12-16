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

REV = "2ff41ea73d826207d7927d67f47991ac834d5073"


def pool(tree, profile, affinity, native):
    # The pinned comparison runs a second linker to diagnose its old
    # startup limit. Remove only that negative control and length logging.
    path = tree / "tests/dd/slots.py"
    code = path.read_text()
    code = (code[:code.index("        # Start the unmodified scheduler")] +
            code[code.index("        proc = stack.enter_context"):])
    code = (code[:code.index("        sizes = struct.unpack")] +
            '        assert proc.stderr.read() == b""\n' +
            code[code.index("        assert os.eventfd_read(notify) == 1"):])
    path.write_text(code.replace("DD startup experiment", "shared scheduler DD startup"))
    affinity.install = build.install_runner_bindings
    import compare
    candidate = native.build(profile, "dd_pool")
    static_elf(candidate)
    compare.build_reference()
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        compare.certificates(directory)
        expected = compare.expected_worker(compare.oracle(directory, compare.FIXED))
        compare.slots(candidate, directory, compare.payload(), expected, profile)


def test(repo):
    if not __debug__:
        raise SystemExit("assertions required")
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
            compilers = [("scheduler", driver, ["--guard-pages"])]
            for case, expected in (("control", b"capacity\n"), ("marker", b""), ("probe", b"received\n")):
                if thread_probe.probe(stage, profile, compilers, case, expected):
                    raise AssertionError(f"{case} blocked with the extended linker")
                static_elf(stage / f"{case}-scheduler")
        pool(tree, profile, affinity, native)
        return 0


if __name__ == "__main__":
    sys.exit(test(sys.argv[1]))
