#!/usr/bin/env python3
"""Rotated benchmark of goose-linux host primitives vs native C stock."""
import argparse
import os
from pathlib import Path
import statistics
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def parse_rows(text):
    rows = {}
    for line in text.strip().splitlines():
        name, ns, check = line.split("\t")
        rows[name] = (int(ns), int(check))
    return rows


def run_bench(trials=5, opt="-O2", build_only=False):
    out_dir = ROOT / "build"
    out_dir.mkdir(exist_ok=True)
    stock = out_dir / "stock_host"
    subprocess.run(
        ["gcc", "-O2", "-march=native", str(ROOT / "tests/stock_host.c"), "-lm", "-pthread", "-o", str(stock)],
        check=True,
    )
    env = dict(os.environ, GOOSE_OPT=opt, GOOSEW_DAEMON="0")
    subprocess.run(
        ["python3", "-B", str(ROOT / "build.py"), str(ROOT / "src/bench_probe.goose")],
        cwd=ROOT, env=env, check=True,
    )
    goose = out_dir / "bench_probe.elf"
    if build_only:
        return
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        data = bytes((i * 31 + 7) & 255 for i in range(4096)) * 2048  # 8 MiB
        (d / "bench.dat").write_bytes(data)
        (d / "bench.shm").write_bytes(bytes(32768))

        def run_arm(arm):
            # Re-seed files identically for each arm
            (d / "bench.dat").write_bytes(data)
            (d / "bench.shm").write_bytes(bytes(32768))
            cmd = [str(stock)] if arm == "stock" else [str(goose), "--allow-files", ".", "--"]
            p = subprocess.run(cmd, cwd=d, capture_output=True, text=True, check=True, timeout=120)
            return parse_rows(p.stdout)

        # Warmup
        _ = run_arm("stock")
        _ = run_arm("goose")

        samples = {"stock": {}, "goose": {}}
        checks = {}
        for t in range(trials):
            order = ("stock", "goose") if t % 2 == 0 else ("goose", "stock")
            for arm in order:
                rows = run_arm(arm)
                for k, (ns, chk) in rows.items():
                    samples[arm].setdefault(k, []).append(ns)
                    if k in checks and checks[k] != chk:
                        raise AssertionError(f"checksum mismatch for {k} ({arm}): {chk} != {checks[k]}")
                    checks[k] = chk

        print(f"=== goose-linux ({opt}) vs Stock C (-O2 -march=native), {trials} rotated trials ===")
        print(f"{'Benchmark':<18} {'Stock p50 ms':>13} {'Goose p50 ms':>13} {'Goose p95 ms':>13} {'Ratio (G/S)':>12} {'Verdict':>9}")
        wins = 0
        total = 0
        for k in samples["stock"]:
            s_ms = [v / 1e6 for v in samples["stock"][k]]
            g_ms = [v / 1e6 for v in samples["goose"][k]]
            sp50 = statistics.median(s_ms)
            gp50 = statistics.median(g_ms)
            gp95 = sorted(g_ms)[min(len(g_ms) - 1, int(len(g_ms) * 0.95))]
            ratio = gp50 / sp50 if sp50 > 0 else float("inf")
            verdict = "WIN" if gp50 <= sp50 * 1.02 else "SLOWER"
            if verdict == "WIN":
                wins += 1
            total += 1
            print(f"{k:<18} {sp50:13.3f} {gp50:13.3f} {gp95:13.3f} {ratio:11.2f}x {verdict:>9}")
        print(f"Summary: {wins}/{total} within/beating stock")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=5)
    ap.add_argument("--opt", default="-O2")
    ap.add_argument("--build-only", action="store_true")
    args = ap.parse_args()
    run_bench(args.trials, args.opt, args.build_only)
