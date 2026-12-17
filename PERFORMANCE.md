# Runtime performance gate

The target is to beat the equivalent native stock DD path on **each** operation.
Today we can do that on selected reads. End-to-end results include the scheduler,
storage, VM, RPC, HTTP and client. They do not measure Linux syscalls in isolation.
See [L87](SPEC.md#l87--direct-snapshot-rows-in-a-disposable-dd-vm) for the staged
VM contract and [L88 data](L88.tsv) for all controls.

## Acceptance

* Preserve exact replies, limits, fallback behavior, persistence and existing
  conformance gates first. Use the same signed fixtures, pinned reader, CPU set
  and independent stock binary for the prior and trial paths. No C objects in
  the candidate. Keep experiments isolated from the default launcher.
* Rotate stock, prior and trial through first, middle and last. Report all three
  first requests after readiness separately. They do not include server startup.
  Keep fast and release, WAL sizes, fixtures and tracing runs separate. Report
  throughput, median and nearest-rank p95 for 93 warmed responses per arm.
* Before claiming a win, repeat the full matrix in at least two fresh runs.
  Require higher throughput and lower p50 **and** p95 against stock in each
  run. A change must also beat its prior on the affected operation without
  a material CPU, tail, memory or neighboring workload regression. A tie,
  inconsistent direction, or missing arm is no win. Review cold latency and
  CPU separately. Never summarize unlike operations as one speedup.
* Next, measure conversion and allocation at the actual VM boundary, including
  short and multilingual strings. Long term, preserve the same consumer
  contract when the VM or scheduler changes. Only use isolated syscall
  controls for attributable host changes, never to claim an end-to-end win.

## Reproduce L88

Use Linux x86-64, Python with tar extraction filters, strace, the sibling
histories from L87 and the independently built L78 stock DD binary
(`38ab9ebcaff9c8696d4026b0a59167ed4518f2dcd498faa689808e5cb3a86179`).
The executable digests are recorded per row. Both Goose arms use DD
`ca6dff2`, codecs `eda743b`, HTTPS `5e8e856` and the experimental SQLite
`0b59d9e` with the full pins in the integration builders. L87 at `c33cb59`
is the prior. The trial reserves a single dense range on a fully validated
snapshot before populating it. Apply the [trial](docs/experiments/L88.diff)
only in a disposable copy. No changes to DD or Scriptw are required.

```bash
set -eu
out=$(mktemp -d)
deps=("$PWD/../goose-sqlite" "$PWD/../goose-codecs" "$PWD/../goose-https")
export GOOSEW_DAEMON=0
for arm in before trial; do
  if [ "$arm" = trial ]; then git apply docs/experiments/L88.diff; fi
  for level in 0 2; do
    export GOOSE_OPT="-O$level"
    python3 -B integration/bench_reads.py build direct-rows "${deps[@]}" \
      "$out/$arm$level" --batched-sqlite
    python3 -B integration/test_rows.py
  done
done
git -C "${deps[0]}" show 80d881be842827508e49fe9587f4e00c6d9c0988:scripts/reference.sh >"$out/reference.sh"
source "$out/reference.sh"
for level in 0 2; do
  /usr/bin/python3 -B integration/memory_contract.py "$STOCK_DD" "$out/trial$level"
done
taskset -c 2,3 /usr/bin/python3 -B integration/read_matrix.py "$out/logs" \
  "$STOCK_DD" "$out/before0" "$out/trial0" "$out/before2" "$out/trial2" >"$out/matrix.tsv"
```

The collector checks the three identities, rotations, workload sizes and
sample counts. Use `--replay` with completed logs to check the report again.
The first capture ran the underlying scripts in release then fast order,
33 frames, neighboring sizes, one frame and cost, before replaying their
logs. It used the retained L87 binaries, fresh trial builds and an AMD EPYC
9V74 shared host. CPU contention varied. CPU and maximum summed process
high-water marks come from a separate 33-frame run of the same snapshot
fixture. The latter double-count shared pages. A mapping span is virtual
address space, not disk traffic. Stock's zero traced bytes mean no matched
syscall in this counter, not free I/O.

## L88 decision

Keep L87. The full-server experiment passed the stock snapshot checks in
both builds, including Unicode, JSON overrides and getters. Here are warmed
1,000-field snapshot times in milliseconds, p50 / p95.

| Profile | WAL frames per shard | Native stock DD | L87 | Dense trial |
|---|---:|---:|---:|---:|
| Fast | 1 | 5.519 / 7.791 | 8.439 / 11.923 | 9.204 / 16.137 |
| Fast | 33 | 4.444 / 6.546 | 7.418 / 10.453 | 7.549 / 10.116 |
| Release | 1 | 4.319 / 7.687 | 6.270 / 7.656 | 6.595 / 9.753 |
| Release | 33 | 5.053 / 7.388 | 9.351 / 15.089 | 7.749 / 10.577 |

On a second 33-frame release sample the trial p95 rose from L87's 9.879
to 10.082 ms. Total CPU over 93 requests fell from 807 to 669 ms in
release but rose from 936 to 956 ms in fast. Stock used 435 and 577 ms
respectively. This does not justify coupling the adapter to array internals.
Both Goose builds led stock on warm point and one-frame late-list medians
in this run. Stock retained the 33-frame list median and snapshot lead.
See the data for first requests, neighboring 10/257/997-field snapshots
and conflicting tail results. This trial does not qualify a release provider.

## L89 — Materialize the read view once

**Opt-in VM experiment only.** [Full DD requests](L89.tsv) retain the
L88 stock DD binary, one/33-frame fixtures, prior L87 direct rows and
all dependency pins. The trial runs inside disposable DD sources. The
ordinary launcher and SQL provider are unchanged. Both profiles passed
the stock Memory contract and explicit Map/iterator customization tests.
The 33-frame 1,000-field neighboring fixture gave these results on the
shared EPYC host. Each cell is warm p50 / p95 in ms and requests/s.

| Trial | Profile | Stock | Rows | Direct Map |
|---|---|---|---|---|
| A | Fast | 5.154 / 9.342 · 178 | 9.683 / 14.948 · 102 | 7.373 / 10.241 · 132 |
| B | Fast | 5.951 / 15.875 · 121 | 9.709 / 13.267 · 101 | 8.105 / 12.140 · 118 |
| A | Release | 4.254 / 5.308 · 229 | 6.529 / 9.247 · 146 | 5.454 / 6.942 · 177 |
| B | Release | 4.516 / 6.400 · 215 | 8.490 / 12.950 · 112 | 5.787 / 8.553 · 163 |

The same 997-field release path improved from 6.941 and 6.863 ms p50 to
5.121 and 5.254. At 257 fields release p95 **regressed** from 3.608
and 4.026 ms to 6.034 and 8.621. Ten fields showed mixed direction.
In the separate main 33-frame series the 1,000-field release p95 went
from 12.871 to 9.174 ms in A and 12.500 to 13.651 in B. Keep these
losses visible. The candidate fails the overall adoption criterion.
Stock retains its snapshot median advantage.

Process CPU per 1,000-field read fell from 6.819 to 6.626 ms and
8.602 to 6.115 ms in release. Fast went from 7.436 to 8.475 and
8.209 to 7.323. Compare process HWM only within this matrix. It
overcounts shared pages. Concurrent builds on other logical CPUs and
shared VM scheduling affect these results. The release median and
allocation data justify further staged work. Qualify the 257-field tail
and isolate GC and table growth next, before proposing consumer changes.

### What changed

The original synchronous read converts every validated SQL result to
an object with a version and an array of k/v/e objects. JS then loops
over the array and copies k/v into a new Map. The trial validates the
same complete message on both sides, then uses the VM's own map_put
in row order with the same UTF-8/UTF-16 conversion and string ownership.
It reads the encoding span and version during validation but creates
no JS values for those fields on the read path. No reply memory escapes.
The mutation path still uses the original L87 representation with its
decimal version. No reader lock is added.

The private map1 request and reply tag 1 apply only to the staged
read view. Ordinary JSON text remains the fallback when the SQL shape
does not qualify or the original JSON.parse, Map constructor, Map.set,
array iterator or iterator next descriptors are no longer intact.
No guest accessor is speculatively invoked. The checks do not constitute
general JS engine qualification. See [the adapter](integration/snapshot_map.py)
and [the observable behavior test](integration/map_contract.py).

[VM measurements](L89-phases.tsv) use separate executables with clocks.
Each size runs rows/Map then Map/rows on the same generated database,
with two warmups and 21 measured replies per arm per round. Times below
are medians in microseconds over the 42 warm observations for release,
1,000 fields.

| Phase | Rows | Direct Map |
|---|---:|---:|
| Validate complete reply | 37.85 | 31.73 |
| Resize UTF-16 storage | 739.16 | 549.42 |
| Widen or convert bytes | 1104.80 | 784.16 |
| Finalize/intern strings | 889.07 | 550.48 |
| Remaining VM materialization | 845.77 | 635.85 |

The last measurement includes field traversal, VM objects, properties
or Map insertion and diagnostic bookkeeping. The rows measurement ends
before the subsequent JS Map loop. The full request includes it. Resize
can use existing capacity. Object/string counts are arena length deltas,
so zero can indicate reuse. Rows append 32/773/2,993/3,002 properties
at 10/257/997/1,000 fields. Direct Map appends **zero** in every sample
and grows the object arena by at most one slot. Text conversions fall
from 3n+1 calls to 2n. The clocks themselves are significant. The TSV
includes elapsed time for 100 empty pairs per request. No overhead was
subtracted. Use the uninstrumented matrix for speed claims.

### Reproduce

Use the L88 environment, full sibling histories, stock DD, CPU set 0,1
for requests and CPU 4 for diagnostics. **Do not apply L88.diff**.
Trial A ran the individual underlying commands in release then fast
order and replayed the logs. Trial B ran the collector directly.

```bash
set -eu
out=$(mktemp -d)
deps=("$PWD/../goose-sqlite" "$PWD/../goose-codecs" "$PWD/../goose-https")
export GOOSEW_DAEMON=0
for i in 0 2; do
  export GOOSE_OPT="-O$i"
  for arm in direct-rows direct-rows-map direct-rows-phases direct-rows-map-phases; do
    python3 -B integration/bench_reads.py build "$arm" "${deps[@]}" \
      "$out/$arm-$i" --batched-sqlite
  done
  python3 -B integration/test_rows.py
done
git -C "${deps[0]}" show 80d881be842827508e49fe9587f4e00c6d9c0988:scripts/reference.sh >"$out/reference.sh"
source "$out/reference.sh"
for i in 0 2; do
  for test in memory_contract map_contract; do
    /usr/bin/python3 -B "integration/$test.py" "$STOCK_DD" "$out/direct-rows-map-$i"
  done
  taskset -c 4 /usr/bin/python3 -B integration/vm_phases.py "$STOCK_DD" \
    "$out/direct-rows-phases-$i" "$out/direct-rows-map-phases-$i" >"$out/phases-$i.tsv"
done
for trial in a b; do
  taskset -c 0,1 /usr/bin/python3 -B integration/read_matrix.py "$out/logs-$trial" \
    "$STOCK_DD" "$out/direct-rows-0" "$out/direct-rows-map-0" \
    "$out/direct-rows-2" "$out/direct-rows-map-2" >"$out/results-$trial.tsv"
done
```

## L90 — Integrated DD startup

**Keep both artifact integrity passes.** On DD
[`2ee9304`](https://github.com/mewhhaha/dd/tree/2ee9304f0a3d877faef578594060a46b8b577e1a)
the largest measured release difference is the time spent producing and
checking SHA-256 over 7,977,793 bytes. The cold compiler child seals the
artifact. Its parent independently verifies it before loading. Reopen
performs only the parent check. The two binaries create **identical**
Wasm and native image bodies. The standalone provider selections,
runtime and DD source revisions are unchanged.

[Protocol, checks and reproduction](benchmarks/dd-2ee9304/README.md)
· [Release records](benchmarks/dd-2ee9304/release.dat)
· [Fast records](benchmarks/dd-2ee9304/fast.dat).
These are new local trials following the
[SQLite handoff](https://github.com/mewhhaha/goose-sqlite/blob/81159ec5abd7eab3f79a14798b11caaec3784d59/DD_INTEGRATED.md).
Both ordinary standalone binaries matched its recorded ELF hashes.
Native DD is the same optimized build alongside both direct AOT profiles.
There is no alternate SQLite arm. Each row uses 24 paired trials.

### Ordinary binaries

Times in **p50 / p95 ms** from launch to successful private readiness,
then from launch through the first acknowledged public KV write. A fresh
worker has an offline-seeded catalog and no compiled artifact or shard.
Reopen uses the same directory after nine writes. No page cache flush.

| Profile | Worker | Native ready | Standalone ready | Native through reply | Standalone through reply |
|---|---|---:|---:|---:|---:|
| Release | Fresh | 421.68 / 678.84 | 686.70 / 886.64 | 435.72 / 704.96 | 738.26 / 917.68 |
| Release | Reopen | 43.74 / 55.68 | 175.40 / 188.86 | 55.32 / 77.25 | 200.61 / 218.64 |
| Fast | Fresh | 429.46 / 591.10 | 1254.55 / 1404.98 | 446.46 / 609.02 | 1283.12 / 1450.93 |
| Fast | Reopen | 44.40 / 60.72 | 410.44 / 491.71 | 57.77 / 72.09 | 438.11 / 521.87 |

### Clocked binaries

Cells are **median paired differences in ms**, standalone minus native.
Compiler work includes Scriptw, wtime decode and validation, and opening
the native guest from Wasm. The inclusive compiler window also includes
sealing, image extraction, input, return transfer and waiting for exit.
Sealing is counted only once when computing readiness. No compiler marks
occurred on reopen. The full executor interval includes synchronous
validation, reply and cleanup. Smaller values favor standalone.

| Phase | Release fresh | Release reopen | Fast fresh | Fast reopen |
|---|---:|---:|---:|---:|
| Launch to ready, inclusive | 225.19 | 130.40 | 886.10 | 368.86 |
| Runtime and storage initialization | 8.02 | 6.34 | 7.72 | 6.80 |
| Active deployment lookup and extraction | 0.13 | 0.13 | 0.13 | 0.13 |
| Cache miss or disk read | -0.02 | 15.70 | -0.02 | 15.19 |
| Compiler window, inclusive | 111.66 | — | 484.80 | — |
| Scriptw compilation | 17.39 | — | 12.48 | — |
| Wasm engine validation and setup | -24.41 | — | -7.12 | — |
| Generate native guest | 9.82 | — | 115.71 | — |
| Combined compiler work | 4.78 | — | 129.79 | — |
| Extract and serialize image | 2.33 | — | 2.84 | — |
| Child artifact checksum | 110.99 | — | 342.17 | — |
| Remaining compiler window | -6.56 | — | -6.17 | — |
| Parent integrity check | 109.86 | 110.42 | 348.63 | 347.58 |
| Combined cold checksum stages | 219.83 | — | 691.01 | — |
| Load native image | -3.29 | -3.84 | -2.51 | -3.06 |
| Publish template | -0.01 | 0.00 | 0.04 | 0.00 |
| Persist artifact | 1.76 | — | 4.65 | — |
| Synchronous executor, inclusive | 6.38 | 5.41 | 7.98 | 7.61 |
| Spawn within executor | 1.18 | 0.97 | 1.31 | 1.03 |
| Send through reply within executor | 2.11 | 2.07 | 3.90 | 3.66 |

In release, the cold compiler window was 356.03 ms native and 481.12 ms
standalone at p50. Actual compiler work was 319.81 and 329.96 ms. The
paired excess across **both** checksum stages was 219.83 ms, with
216.08 and 229.63 ms in the two 12-trial blocks. On reopen
the parent check alone took 4.73 versus 115.77 ms, a paired excess of
110.42 ms. The corresponding block differences were 110.54 and 110.42 ms.
The active catalog lookup and extraction differed by less than 0.2 ms
at the release paired median.

Fast showed two large costs. The combined checksum excess was 691.01 ms
on a fresh worker and verification alone added 347.58 ms on reopen.
The cold compiler phases added 129.79 ms, with 115.71 ms in native guest
generation. The same phase differed by only 9.82 ms at release. The
fast ordinary paired startup gap was 810.13 ms fresh and 366.60 ms on
reopen. Both profiles still lose to native DD on these worker cases.

Use the marked results for attribution only. Clock writes, altered code
layout, scheduling and shared-host variability affect the measurements.
The release cold ready gap was 290.56 ms in ordinary pairs and 225.19 ms
in marked pairs. Reopen gave 130.72 and 130.40 ms. The marked standalone
release reopen p95 rose to 290.08 ms. Do not subtract marked components
from the ordinary results or treat their sum as a guaranteed speedup.

### Ownership and next gate

DD's [standalone compiler](https://github.com/mewhhaha/dd/blob/2ee9304f0a3d877faef578594060a46b8b577e1a/experiments/standalone/compiler.goose)
and [install staging](https://github.com/mewhhaha/dd/blob/2ee9304f0a3d877faef578594060a46b8b577e1a/experiments/standalone/stage.py)
use [DD's own sha256_bytes](https://github.com/mewhhaha/dd/blob/2ee9304f0a3d877faef578594060a46b8b577e1a/src/dd_crypto.goose)
which copies and pads a full message. Native DD uses
[EVP SHA-256](https://github.com/mewhhaha/dd/blob/2ee9304f0a3d877faef578594060a46b8b577e1a/host/native/crypto.c).
The timing includes all hashing and comparison work and does not isolate
the cost of the allocation alone. The next decision belongs to DD and
its reviewed digest provider. Compare an existing bounded, incremental
SHA-256 implementation on this exact input and the full launch gate.
Preserve both complete checks, private-file validation, atomic writes,
readiness, compiler isolation and the public result.

The release reopen read phase also cost 15.70 ms extra at paired median.
It spans private-file checks, resizing, reading and closing. Separately
measure allocation and the positional syscall before assigning the
difference to Linux. Loading the validated native image was already faster
at paired median. No Linux runtime fix is justified by this attribution.
