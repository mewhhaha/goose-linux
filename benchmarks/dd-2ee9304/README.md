# L90 · Paired DD startup attribution

Use this gate to locate work on the **launch to private readiness** path.
It does not change the runtime, consumer, provider choices or readiness
definition. Keep the unmarked results as the baseline for future changes.
A durable improvement must retain both compiler and parent integrity
checks, the independent native guest, identical output, sync behavior and
the first usable public response. Never credit work deferred past readiness.

## Inputs and boundaries

* [DD 2ee9304](https://github.com/mewhhaha/dd/tree/2ee9304f0a3d877faef578594060a46b8b577e1a)
  builds its optimized native reference once for both profiles and its
  ordinary standalone server at `-O2` and `-O0`. Use the
  [checked-in manifest](https://github.com/mewhhaha/dd/blob/2ee9304f0a3d877faef578594060a46b8b577e1a/experiments/standalone/providers.json)
  unchanged, including Linux `5eeba50` and SQLite `0ab9799`.
  The separate marked builds contain monotonic clock reads and short
  stderr records inserted **before** computing the normal build ID.
  Every launch uses its own build's artifacts. No cross-build cache hits.
* [SQLite 81159ec](https://github.com/mewhhaha/goose-sqlite/blob/81159ec5abd7eab3f79a14798b11caaec3784d59/DD_INTEGRATED.md)
  supplies the workload and stock checks. Its optional SQLite substitution
  is excluded. Use its pinned driver unmodified for ordinary times. A
  checked in-memory copy consumes diagnostic lines before validating the
  usual stderr banner. A separate strace pass checks all syncs and the
  persisted artifacts. The client, readiness checks, seed, storage recovery,
  endpoint results and graceful exit assertions are the same throughout.
* Project the handoff's two 12-trial blocks onto native and manifest in
  their original relative order. Alternate ordinary-first and probe-first.
  Each arm gets its own private temporary directory per trial. **Empty**
  creates control and cache, **existing** reopens them, both use health.
  Offline stock SQLite then seeds worker w. **First** restores with no
  compiled artifact or shard, **reopen** repeats with the cached artifact
  and the nine prior commits. Filesystem cache is available. Each worker
  start requires private `/readyz` including completed restoration, then
  nine serial HTTP POSTs with distinct six-byte values. Reopen stock copies
  of DB and WAL without SHM and check integrity, every expected table,
  exact KV row, revision and floor up through version 18.
* In the sync pass require 3 then 2 shard WAL syncs on the first write of
  each worker case, then one per later write. Including other files the
  respective first-write counts are 8 and 3 for native, 11 and 4 for
  standalone. Independently rehash the stored artifact and check the
  request key, Wasm and native image against fixed digests on both
  launches. The build-specific outer headers and trailers may differ.
  The canonical payload is 2,250,784 Wasm bytes and 5,726,965 image bytes.
* The unmarked standalone ELFs must match the original archived SHA-256
  digests exactly. The native build can include local paths. The linked
  SQLite library and native guest library must match the archived hashes.
  Both standalone profiles require the original registered 22 bindings and
  DD's audited direct goosew memory64 → wtime-aot bootstrap → trusted static
  linker path. GCC and the C libraries belong only to the native oracle.

## How to reproduce

Use the [Debian 13 prerequisites, library checksums and paths](https://github.com/mewhhaha/goose-sqlite/blob/81159ec5abd7eab3f79a14798b11caaec3784d59/benchmarks/dd-2ee9304/README.md).
Set DD to a trusted local git source and GOOSE_SQLITE, GOOSE_LINUX,
GOOSE_HTTPS and GOOSE_CODECS to full local repositories containing the
pins. Set GOOSEW to the absolute path of v2026.6-2. DD checks the pinned
Scriptw and wtime archives and uses v0.17.4 to bootstrap the linker.
Run from this directory with a private executable temporary filesystem.
The recorded replay used a shared AMD EPYC 9V74 Linux x86-64 machine,
five visible CPUs with a four-CPU quota, no explicit affinity, GCC 14.2,
Python 3.13 and SQLite 3.46.1. Finish builds before timing.

```bash
set -euo pipefail
umask 077
probe=$PWD
export GOOSE_CODECS GOOSE_LINUX GOOSE_HTTPS GOOSEW
export CC=gcc GOOSEW_DAEMON=0 PATH="/usr/bin:$PATH"
unset DD_FAST DD_BUILD_NATIVE_GUEST WTIME_AOT
echo "ff1c2c8854fac062aad1005911e7b74198b1ce471d68cd40823cda22379fad75  $GOOSEW" | sha256sum -c -
w=$(mktemp -d)
cd "$w"
git clone -q --no-checkout "$GOOSE_SQLITE" goose-sqlite
git -C goose-sqlite checkout -q --detach 81159ec5abd7eab3f79a14798b11caaec3784d59
export GOOSE_SQLITE="$w/goose-sqlite"
for dir in native dd; do
  git clone -q --no-hardlinks --no-checkout "$DD" "$dir"
  git -C "$dir" checkout -q --detach 2ee9304f0a3d877faef578594060a46b8b577e1a
done
python3 -B "$probe/instrument.py" native timed-native native
python3 -B "$probe/instrument.py" dd timed-dd standalone
for prefix in '' timed-; do
  (cd "${prefix}native" && ./build.sh server) >"${prefix}native.log" 2>&1
  for profile in release fast; do
    opt=-O2
    if [[ "$profile" == fast ]]; then opt=-O0; fi
    (cd "${prefix}dd" && GOOSE_OPT=$opt ./build.sh server-goose) >"${prefix}$profile.log" 2>&1
    cp "${prefix}dd/out/dd_server_goose" "${prefix}$profile"
  done
done
mkdir results
for profile in release fast; do
  python3 -B "$probe/startup.py" "$w" "$profile" >"results/$profile.dat"
done
python3 -B "$probe/report.py" "$GOOSE_SQLITE" "$w/results"
```

To recheck the archived logs alone, point `GOOSE_SQLITE` at a clean
checkout of the **handoff** commit and run
`python3 -B report.py "$GOOSE_SQLITE" .` in this directory. No provider
switch or alternate measurement is needed.

## Reading the records

* `sha256` identifies each binary. `sync` pairs shard and total counts.
  `artifact` records the two component lengths and digests. `bytes` checks
  both component lengths on every marked run.
* `wall` rows name profile, trial, binary type, arm and case, then launch
  to ready, launch to first complete public reply and the individual HTTP
  durations in ns. `phase` rows partition marked launch to ready in ns.
  Startup begins before process creation and ends on a successful readiness
  response. The diagnostic clocks cover wall time, including waits and
  marker overhead. Neither strace nor CPU sampling runs in timed cohorts.
* `init` includes startup options, runtime, storage and SQL owner startup.
  `catalog` includes the active lookup and deployment extraction. `parse`
  includes worker preparation before requesting the artifact, `key` includes
  request hashing and cache lookup setup. `read` covers the disk hit through
  entry to install, or the miss up to compiler launch.
* `compiler` sums Scriptw JS compilation, engine decode/validation and module
  construction, and the cold guest open that generates native code.
  `serialize` includes image extraction and close. `seal` covers the child
  SHA-256 and append. `compile_other` is the remaining compiler window,
  including startup, input, result transfer and join. It cannot be billed
  entirely to transport. Clocks are differenced only within a process.
  The parent compiler window is **inclusive** of all these components.
  Reopen must omit every compiler mark.
* `verify` covers the parent's artifact header and complete digest check,
  `load` the body bounds and OPEN_IMAGE call, `publish` the template cache
  publication, and `persist` the cold atomic write through prepare return.
  `executor` sums synchronous submit, spawn, send through reply (including
  guest startup and validation), teardown and unpack. It excludes later
  public requests. `listeners` includes expiry, fetch and listener setup.
  `other` closes the measured interval including process bootstrap, small
  gaps and the readiness HTTP exchange. Per-sample sums close exactly.
* Report p50 and nearest-rank p95 per arm. Compute paired differences
  (standalone minus native) within each trial before taking the median.
  The two bias lines compare ordinary and marked binaries within an arm.
  Percentiles are independent and cannot be added. Use unmarked times for
  the service comparison and marked times for attribution only.
