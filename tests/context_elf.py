"""Linux x64. Exercise the actual standalone grant parser and optional DD hook."""
import argparse
from collections import Counter
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from audit import ROOT, static_elf

sys.path.insert(0, str(ROOT))
import build

PROBE = """
import std;
import os;
DECL
fn main() {
    var value: u8[>..] = [];
    assert(env("GL_LAST",value) && value[..] == "visible");
    value.clear();
    assert(!env("GL_HIDDEN",value));
    var data: u8[>..] = [];
    for i in 2 {
        data.clear();
        assert(read_file("payload",data) && data.len == 131073);
        assert(data[0] == 65 && data[131072] == 90);
        COMPARE
    }
    print("ok");
}
"""
COMPARE = """
        assert(file_equal(data,0) == 1);
        data[65536] = 0;
        assert(file_equal(data,0) == 0);
        data[65536] = 65;
        assert(file_equal(data[..131072],0) == 0);
"""


def exercise(stage, tree, stock, https):
    goosew = str(stage / build.GOOSE / "bin/goosew")
    bootstrap = str(stage / "wtime-aot")
    if not stock:
        build.install_runner_bindings(tree)
    if https:
        os.environ["PATH"] = str(Path(goosew).parent) + os.pathsep + os.environ["PATH"]
        sys.path.insert(0, str(https / "tests/dd"))
        import native
        if native.REV != build.REV:
            raise ValueError("unexpected HTTPS wtime pin")
        # HTTPS runs after the installer. Validate the actual added instructions,
        # including its clock hook in x64_host, before compiling the result.
        files = [tree / f"src/aot/x64_{part}.goose" for part in ("process", "host")]
        original = [Counter(path.read_text().splitlines()) for path in files]
        native.install_file_equal(tree)
        legacy = "GL_HTTPS_SCRATCH" not in files[0].read_text()
        for path, before in zip(files, original):
            added = Counter(path.read_text().splitlines()) - before
            build.check_context_uses("https", "\n".join(added), legacy_https=legacy)
    spec = importlib.util.spec_from_file_location("wt", tree / "scripts/build.py")
    wt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wt)
    cache = stage / "cache"
    cache.mkdir()
    if hasattr(wt, "linux_linker"):
        linker, _ = wt.linux_linker(goosew, bootstrap, wt.tool_digest(bootstrap),
                                    cache, build.OPT, stage)
        compiler = linker()
    else:
        # The older native_build pin inlines these steps in link_linux_host.
        compiler = stage / "old-linker"
        module = compiler.with_suffix(".wasm")
        wt.build_goose(goosew, "src/wtime_aot.goose", [
            "--target", "wasm-direct", "--wasm-memory64", "--wasm-max-pages", wt.AOT_PAGES,
            "--cache-dir", str(cache), build.OPT, "-o", str(module)], runner=True)
        driver = stage / "wtime-aot.elf"
        subprocess.run([bootstrap, module, "--backend", "x64", "-o", driver], check=True)
        driver.chmod(0o700)
        wt.write_launcher(compiler, driver.name)

    def link(source):
        wasm, exe = stage / "probe.wasm", stage / "probe.elf"
        subprocess.run([goosew, source, "--target", "wasm-direct", "--wasm-memory64",
                        "--wasm-fixed-regions", "--wasm-max-pages", "65536", "--no-daemon",
                        build.OPT, "-o", wasm], check=True, timeout=90)
        flags = ["--baseline"] if build.OPT == "-O0" else []
        subprocess.run([compiler, wasm, "--backend", "x64", "--guard-pages", *flags,
                        "-o", exe], check=True, timeout=90)
        exe.chmod(0o700)
        static_elf(exe)
        return exe

    source = stage / "context_probe.goose"
    decl = 'extern fn file_equal(data: const u8[:], fd: i64) -> i64 = "dd_file_equal";'
    source.write_text(PROBE.replace("DECL", decl if https else "")
                      .replace("COMPARE", COMPARE if https else ""))
    exe = link(source)
    payload = stage / "payload"
    payload.write_bytes(b"A"*131072 + b"Z")
    limit = 64 if stock else 56

    def grants(n):
        keys = [f"GL_{i}" for i in range(n-1)] + ["GL_LAST"]
        return [item for key in keys for item in ("--allow-env", key)]

    for n in (limit-1, limit, limit+1):
        with payload.open("rb") as stream:
            result = subprocess.run([exe, "--allow-files", ".", *grants(n), "--"], cwd=stage,
                                    env={"GL_LAST": "visible", "GL_HIDDEN": "hidden"},
                                    stdin=stream, capture_output=True, timeout=10)
        expected = (0, b"ok\n", b"") if n <= limit else (2, b"", b"")
        if (result.returncode, result.stdout, result.stderr) != expected:
            raise AssertionError((n, result, expected))
        print(build.OPT, "stock" if stock else "private", "HTTPS" if https else "plain",
              "grants", n, "exit", result.returncode, flush=True)
    if not stock:
        worker = link(ROOT / "src/startup_probe.goose")
        data = bytes(range(251)) * 600
        # Exercise the scheduler in the same process as the final ENV_KEYS
        # store. A 57th pointer would land in gl_runtime's mapping word.
        for n in (0, limit, limit + 1):
            argv = [worker, *grants(n), "--"] if n else [worker]
            result = subprocess.run(argv, input=data, capture_output=True, timeout=10)
            expected = (0, data, b"") if n <= limit else (2, b"", b"")
            if (result.returncode, result.stdout, result.stderr) != expected:
                raise AssertionError((n, result.returncode, len(result.stdout), result.stderr))
            print(build.OPT, "worker grants", n, "exit", result.returncode,
                  "bytes", len(result.stdout), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wtime", type=Path, help="copy an explicit checkout instead of the pin")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--stock", action="store_true")
    group.add_argument("--https", type=Path, help="trusted goose-https checkout")
    args = parser.parse_args()
    build.OUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build.OUT) as tmp:
        stage = Path(tmp)
        build.unpack(stage)
        tree = stage / f"wtime-{build.REV}"
        if args.wtime:
            tree = stage / "candidate"
            for d in ("src", "scripts"):
                shutil.copytree(args.wtime / d, tree / d)
        exercise(stage, tree, args.stock, args.https.resolve() if args.https else None)


if __name__ == "__main__":
    main()
