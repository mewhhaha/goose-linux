# goose-linux

Goose applications use this host layer to open sockets, poll for work, run
workers and access local files on Linux x86-64. The goal is to run real
services such as DD without shipping libc or a separate Wasm runtime.
The required build path is **goosew → direct memory64 Wasm → wtime-aot →
static ELF**. The build tools themselves use glibc.

The DD integration runs in disposable checkouts with process workers.
It still needs an idle point for worker replacement. A worker lost while
owning a shared queue can stop the scheduler. See the [host contract](SPEC.md)
and [request lifetime limits](SPEC.md#l81--overlapping-js-fetches-and-request-cancellation)
before considering production use.

## Benchmarks against stock DD

### L87 · Building VM objects from snapshot rows

A **disposable DD experiment** reduced CPU per 1,000-field JS read by
31% in release and 20% in fast on two logical CPUs. DD passed validated
rows to the VM and skipped an intermediate JSON string. With 33 retained
WAL frames, p95 improved over L86 in all eight comparisons. Stock DD
still had lower p95 in every comparison. Small snapshots sometimes
regressed. The ordinary launcher is unchanged.

![CPU milliseconds per 1,000-field JS snapshot, staged rows / L86 / stock DD. -O0 · pair 9.628 / 11.991 / 5.165. -O0 · single 9.413 / 16.62 / 6.073. -O2 · pair 8.467 / 12.234 / 8.375. -O2 · single 7.4 / 12.124 / 4.957.](docs/benchmarks/js-rows.svg)

Each cell lists **rows / L86 / stock DD**. These are composed server
measurements. CPU covers 93 warm responses on CPUs 2 and 3. Peak is the
highest sum of per-process RSS high-water marks, counting shared pages
multiple times. Each HTTP body was 151 bytes.

| Build | Total CPU (ms) | Peak sum (KiB) | ELF (bytes) |
|---|---:|---:|---:|
| Fast | 895.36 / 1115.18 / 480.33 | 109528 / 124328 / 36956 | 35012409 / 35003641 / 22797976 |
| Release | 787.47 / 1137.76 / 778.87 | 109680 / 124176 / 37124 | 79978585 / 79953353 / 22797976 |

See [reproduction and latency](SPEC.md#l87-reproduction), [request and I/O data](L87.tsv),
[CPU and memory](L87-cost.tsv) and [VM storage counters](L87-spans.tsv).
This used the same experimental SQLite pin as L86 on a shared machine.

### L86 · Repeated property names

The staged JS guest reused **2,997 of 3,002 property names** while
building a full 1,000-field snapshot. It validated every name and value.
Median release parse time across four diagnostic runs fell from 2.154
to 1.746 ms. Fast rose from 2.219 to 2.529 ms.

**Whole requests still trail stock DD.** On the same 33-frame workload,
release handled 73.5 requests/s versus 75.9 with L84 and 170.6 with
stock. Fast handled 75.8 versus 66.9 and 154.1 respectively. Rates
combine equal request counts. Each profile improved p95 over L84 in
two of four runs. This stays opt-in.

<details>
<summary>See all four paired runs in each profile</summary>

![Whole-request p95 for repeated key matching versus stock DD, in milliseconds. -O0 · Run A 20.433 versus 8.521. -O0 · Run B 19.596 versus 8.472. -O0 · Run C 20.213 versus 28.328. -O0 · Run D 22.849 versus 8.091. -O2 · Run A 25.115 versus 8.727. -O2 · Run B 18.945 versus 7.956. -O2 · Run C 16.953 versus 7.46. -O2 · Run D 20.631 versus 10.447.](docs/benchmarks/js-keys.svg)

The [three-way table](SPEC.md#l86-decision) shows 93 checked warm
responses per server per run. See the [request and I/O results](L86.tsv)
and separate [instrumented timings](L86-snapshot.tsv). Use
`b823d55ff4f6f82741f12b6efd775768b9b48082` with the
[direct build commands](SPEC.md#reproduce-l86).

</details>

### L84 · Default JS snapshot decoding

**The staged parser reduced p95 in all four 33-frame comparisons below.
Stock DD still served these requests faster.** This is a whole DD
request over loopback. The guest parses the complete Memory snapshot
even though the response returns one field. The experiment changes
the JS guest in disposable builds only. DD would need to adopt and
qualify the change.

Each cell shows **staged / previous / stock DD**. A and B each cover
93 checked warm requests per server, alternating the last two keys,
with a stock reader holding 33 WAL frames per shard. A also tested
10, 257 and 997 fields separately. Both Goose arms use the same
SQLite revision. Lower latency and higher request rates are better.

| Build | Run | p50 (ms) | p95 (ms) | Sequential req/s |
|---|---|---:|---:|---:|
| `-O0` | A | 10.801 / 10.885 / 3.828 | 16.141 / 17.385 / 6.539 | 85.19 / 80.35 / 235.09 |
| `-O0` | B | 10.658 / 13.101 / 4.152 | 17.484 / 23.848 / 6.64 | 85.04 / 71.72 / 225.49 |
| `-O2` | A | 11.967 / 12.81 / 4.554 | 17.76 / 23.74 / 6.084 | 80.78 / 69.35 / 210.74 |
| `-O2` | B | 11.694 / 13.396 / 4.511 | 15.571 / 19.501 / 5.672 | 85.49 / 71.99 / 218.57 |

![Default JS snapshot p95, staged Goose versus stock DD. -O0 · Run A 16.141 versus 6.539 ms. -O0 · Run B 17.484 versus 6.64 ms. -O2 · Run A 17.76 versus 6.084 ms. -O2 · Run B 15.571 versus 5.672 ms.](docs/benchmarks/js-direct.svg)

Use Linux `5585da9c391631fe643a1dbf9477ea322d603903` with the
[paired commands and exact provider pins](SPEC.md#l84--staged-js-string-decoding).
The [full results](L84.tsv) include one-frame trials, point and list
reads, small fixtures and separately traced I/O. The [instrumented
timings](L84-snapshot.tsv) separate guest decoding, SQL and delivery.
These timings overlap and come from separate builds. [Sharing decoded
substrings](SPEC.md#l85--shared-substring-trial-rejected) lost to L84 on
release p95 in both [follow-up runs](L85.tsv). The staged decoder keeps
its own storage.

### L83 · Original storage comparison

**Scriptw point reads beat stock DD in both profiles.** Default JS
snapshots still trail stock. Batching write-ahead log (WAL) reads cut
release KV list median latency from 39.964 to 12.340 ms in run A.
Stock took 9.459 ms. This SQLite revision is opt-in for benchmarking.
The release qualification gate still uses the previous provider.

These are **whole DD requests** over loopback, including guest execution,
storage and scheduling. Each server used a copy of the same stock-created
database with a stock reader pinning **33 WAL frames per shard**. Each
pair shows **Goose / stock DD** over 93 checked warm requests. Lower
latency is better. Sequential rate excludes validation between requests.
Each chart starts at zero and uses its own scale.

| Request | Build | Run | p50 (ms) | p95 (ms) | Sequential req/s |
|---|---|---|---:|---:|---:|
| Scriptw point | `-O0` | A | 1.395 / 9.752 | 4.963 / 79.961 | 618.27 / 60.85 |
| Scriptw point | `-O0` | B | 1.415 / 7.816 | 1.85 / 10.823 | 716.16 / 84.03 |
| Scriptw point | `-O2` | A | 1.68 / 7.497 | 3.667 / 12.652 | 546.58 / 85.71 |
| Scriptw point | `-O2` | B | 1.523 / 9.889 | 2.119 / 39.857 | 612.26 / 60.96 |
| JS snapshot | `-O0` | A | 14.199 / 6.065 | 26.262 / 8.265 | 60.65 / 169.59 |
| JS snapshot | `-O0` | B | 13.455 / 5.177 | 20.049 / 10.08 | 71.55 / 141.17 |
| JS snapshot | `-O2` | A | 10.154 / 4.554 | 16.38 / 8.294 | 87.27 / 199.46 |
| JS snapshot | `-O2` | B | 15.06 / 5.994 | 24.402 / 21.915 | 62.21 / 101.4 |
| JS KV list | `-O0` | A | 17.982 / 9.479 | 25.769 / 15.125 | 51.61 / 95.12 |
| JS KV list | `-O0` | B | 15.835 / 14.224 | 53.327 / 29.643 | 44.87 / 59.57 |
| JS KV list | `-O2` | A | 12.34 / 9.459 | 14.933 / 14.699 | 78.09 / 90.64 |
| JS KV list | `-O2` | B | 13.487 / 11.89 | 37.017 / 17.429 | 56.88 / 80.15 |

### Reading a Memory field

Both fixtures alternate the last two keys of a 1,000-field entity and
return one value. Scriptw uses a point lookup. Default JS loads a snapshot
for the callback. Stock DD ran with `DD_SCRIPTW_NATIVE=0`, so guest
execution also differs on the Scriptw path. The [snapshot profile](SPEC.md#snapshot-breakdown)
separates SQL, JSON formatting, transfer and guest decoding.

![Scriptw · Memory point read p95, Goose versus stock DD. -O0 · Run A 4.963 versus 79.961 ms. -O0 · Run B 1.85 versus 10.823 ms. -O2 · Run A 3.667 versus 12.652 ms. -O2 · Run B 2.119 versus 39.857 ms.](docs/benchmarks/scriptw-point.svg)

![Default JS · Memory snapshot p95, Goose versus stock DD. -O0 · Run A 26.262 versus 8.265 ms. -O0 · Run B 20.049 versus 10.08 ms. -O2 · Run A 16.38 versus 8.294 ms. -O2 · Run B 24.402 versus 21.915 ms.](docs/benchmarks/js-snapshot.svg)

### Listing 10 keys after a late cursor

The JS request scans after `k090000` among 100,000 keys across 32 shards.
The new provider replaced most WAL reads with read-only mappings.
Per warm list, 206,640 bytes through read calls plus 5,505,024 mapped
bytes cover the same logical WAL span as the previous 5,711,664 bytes.
Base reads stayed at 917,504 bytes. Stock issued no measured reads or
WAL mappings during that window. These counts do not measure disk traffic.

![Default JS · Late-cursor KV list p95, Goose versus stock DD. -O0 · Run A 25.769 versus 15.125 ms. -O0 · Run B 53.327 versus 29.643 ms. -O2 · Run A 14.933 versus 14.699 ms. -O2 · Run B 37.017 versus 17.429 ms.](docs/benchmarks/kv-list.svg)

### Reproducing the comparison

Use Linux `8b303b8d107ab70a48c33077b1e41e5df15b1a66` and the
[paired commands and exact provider pins](SPEC.md#l83--batched-wal-reads-and-snapshot-cost-attribution).
The [L83 results](L83.tsv) include the previous provider, executable
hashes and I/O counts. Separate one-frame and scoped-list trials stay
outside these charts. See also the [L82 text comparison](L82.tsv)
and the [original L80 data](L80.tsv).

Both runs shared the machine with other work. Run A overlapped builds on
the selected CPU pairs, including the unusually slow fast-profile stock
point p95. Run B used CPUs 0,1 for fast and 2,4 for release. Each stock
comparison ran alongside its candidate. The flags apply only to Goose.

## Run

Use Linux x86-64, Python 3.12+, curl, a shell and coreutils. Tests also need strace. The prebuilt
**build tools** need glibc (2.38 for goosew, 2.39 for the wtime bootstrap).
Tested on Debian 13 with glibc 2.41. Allow executable temporary files and
enough virtual address space for wtime's sparse memory reservations.

```sh
./build.py
./build/loopback.elf
```

The example prints its actual address, such as `127.0.0.1:39147`. In another
terminal, substitute that port within 30 seconds.

```sh
python3 -c 'import socket, sys
with socket.create_connection(("127.0.0.1", int(sys.argv[1]))) as s:
    s.sendall(b"ping\n")
    print(s.makefile("rb").read())' 39147
```

Expect `b'pong\n'` and EOF. The server handles one five-byte request and exits.
Each read or write waits up to five seconds for readiness. This is a framing
example with per-wait timeouts, not an HTTP server or a total request deadline.

```sh
python3 tests/test_linux.py
# Optional inspection with binutils and strace
readelf -lW build/loopback.elf
strace -e trace=network,poll,close ./build/loopback.elf
```

The suite builds both Goose programs, checks Wasm and ELF headers (including
absence of PT_INTERP and PT_DYNAMIC), runs the host checks and connects an
independent TCP client for split, malformed and incomplete requests. The static
headers establish the absence of a dynamic dependency. The no-libc claim also
relies on the actual build path and wtime's direct syscall implementation.

## Use from another program

Place [src/linux](src/linux) beside your entry point, or symlink that directory.
Import `linux.fd` and whichever of `linux.tcp`, `linux.poll`, `linux.wakeup` you need.
Run `./build.py /path/to/your_app.goose` for `build/your_app.wasm` and
`build/your_app.elf`. Output names use the source basename. See
[src/loopback.goose](src/loopback.goose) and [src/check.goose](src/check.goose).

* `linux::listen(ip, port, backlog)` takes four raw IPv4 octets. Use
  `linux::LOOPBACK` and port 0 for an ephemeral listener, then `local_port`.
  `accept` returns a new descriptor. For an outbound connection, call
  `start_connect`, wait for WRITE or failure and check `socket_error` once.
* Each successful open returns an owned nonblocking, close-on-exec Linux fd.
  Close it once. Errors are negative Linux errno values, including AGAIN and
  INTR. Read/write borrow the given bytes only for the call and can be short.
  Zero on a nonempty read means EOF. Writes use MSG_NOSIGNAL.
* `watch(set, fd, READ | WRITE)` returns a zero-based slot in a PollSet.
  `wait(set, timeout_ms)` returns a ready count, zero on timeout, or a negative
  error. Use -1 for infinite waits. After a successful wait, `ready(set, slot)`
  gives a mask including ERR, HUP and NVAL. Drain readable bytes even on HUP.
  `reset` clears the set. `wait_one` returns the mask directly.
* [L39](SPEC.md#l39--dd-worker-completions) shares DD’s completion descriptor across forked producers. Initialize with `completion::descriptor()`, publish before `completion::signal()`, drain before scanning queues and call `completion::shutdown()` after joins.
* `wakeup()` creates an eventfd. Use `notify` and `drain` for coalesced wakeups.
  The caller owns the queue, synchronization and descriptor lifetime. A raw fd
  can be reused. Keep generation IDs in the application for deferred work.

## Build boundary

The first build downloads three SHA-256-pinned archives into ignored `build/`.
Later builds recheck and unpack them locally. [build.py](build.py) invokes
goosew v2026.6-2 with `--target wasm-direct --wasm-memory64` and uses
wtime-aot v0.14.0 to bootstrap the [pinned rewrite's link_linux_host](https://github.com/mewhhaha/wtime/blob/5349e35a9270489c0b3c622598d2223ea6611d55/scripts/build.py).
That helper builds a temporary x64 linker containing
[runner.goose](https://github.com/mewhhaha/wtime/blob/5349e35a9270489c0b3c622598d2223ea6611d55/src/aot/support/runner.goose).
It resolves wt_socket, wt_recv, wt_send, wt_ctl and wt_reactor, translates
checked guest slices and emits Linux syscalls. The release compiler alone
does not supply these private imports. The pinned source is a build dependency.
See [wtime's MIT notice](WTIME-LICENSE-MIT) for the embedded support.

**Only build code you trust.** These imports grant process-level descriptor and
network access. They are internal to wtime and can change. This is not a WASI
sandbox. No other OS, architecture or Wasm runtime is supported here.

The [DD host boundary](https://github.com/mewhhaha/dd/blob/ca6dff2f2a5a09cafd2ce8e27f53ab5fccdcbeae/docs/architecture.md#4-platform-and-host-boundaries)
informs this split. The layer does not implement DD's full POSIX adapter,
complete process and worker orchestration, DNS, IPv6, TLS or dynamic loading.
DD and wtime require no source changes to run the example.

## DD guest host

Run `python3 integration/test_dd.py` for the opt-in [DD integration](SPEC.md#l6-opt-in-dd-interpreter-integration)
and its build audit. Then run `./build/dd_host.elf < trusted-worker.wasm`.
Use the printed port with `curl --data-binary hello http://127.0.0.1:PORT/invoke`.
The body is the DD invocation envelope. Stop the host with Ctrl-C.
This local harness uses DD's direct worker interpreter without its full
deployment or storage services.

## Stable local files

Import `linux.file` and `linux.fd`. Use a private directory and pass
`--allow-files . --` when starting the executable there. See
[the test client](src/file_probe.goose) and [L8](SPEC.md#l8-stable-pager-io).
Use one `Directory {}` with `directory(".", dir)` and one `File {}` per
`open_file(dir, name, file, create)`. The last argument selects exclusive
creation. By default open an existing regular file for read/write. Never
copy owners. Pass by reference and close each once.

`read_at(file, offset, dst)` and `write_at(file, offset, src)` return
`(count, rc)`. Handle partial progress even on failure. A short successful
read means EOF. Use `stat(file, info)`, `truncate(file, size)`, `sync(file)`,
`unlink(dir, name)` and `sync(dir)`. Status is zero or negative Linux errno.

Import `linux.lock` for nonblocking `lock_shared`, `lock_exclusive`,
`unlock` and `lock_conflict`. Each takes `(file, start, size)`. Test acquisition
errors with `lock_busy(rc)`. A query returns 1 for a conflicting owner, 0
for none, or negative errno. It excludes your own handle. Use separate
opens per connection and read [L9](SPEC.md#l9-byte-range-locks) before
forking. Run `python3 tests/test_locks.py` for the independent SQLite check.

For the [temporary deployment workflow](SPEC.md#l10-temporary-dd-package-replacement-and-public-routing),
run `python3 integration/test_dd.py DD.test_package_deploy_and_serve DD.test_reject_replacement`.
The tests build the staged DD package-deploy and host commands, provide the
private control socket, issue real HTTP requests and reap the guest processes.
No service or credentials are required.

Run `python3 tests/test_native.py` for the [trusted native Store check](SPEC.md#l11-native-guest-images-and-interruption).
It generates its own images. Do not run untrusted precompiled input.

With a [pinned private SQLite checkout](SPEC.md#l12-private-sqlite-consumer-gate)
run `python3 integration/test_sqlite.py /path/to/goose-sqlite` for both
direct profiles of the SQLite consumer's own rollback, recovery and live WAL reader suites.

See [L13](SPEC.md#l13-processor-affinity-and-the-typed-queue-boundary)
for the CPU affinity binding and bounded typed queues. For DD interpreted guest execution and pool recovery, see [L19](SPEC.md#l19-dd-scriptw-typed-queues-and-cooperative-shutdown). Run
`python3 tests/test_threads.py` and `python3 integration/test_scheduler.py`.
The trusted x64 adapter starts process workers with separate Wasm memories.
Join explicitly after a stop message. Serialized queue packets are capped at 64 KiB. The separate one-time worker startup capture allows 256 KiB.
Check descriptor inheritance and other L13 limits before adopting it.

For the opt-in DD restart gate, see [L14](SPEC.md#l14-dd-restart-from-an-immutable-control-database).
Run `python3 integration/test_restart.py /path/to/goose-sqlite` in each
profile. It runs the interpreter and the [native driver](SPEC.md#l18-native-dd-restart-from-sqlite)
against disposable SQLite backups and loopback requests. A persistent
deployment can be read on restart. The adapter cannot persist a new one.

For the [shared file mapping and barrier API](SPEC.md#l15-shared-wal-index-host-primitives)
run `python3 tests/test_shared.py`. The probe reads a live stock SQLite
WAL index and checks writer and checkpoint exclusion. The SQLite pager
owns the transaction and recovery protocols.

[Native DD fetch](SPEC.md#l16-native-dd-fetch-through-the-staged-guest-driver)
is an opt-in closed-worker integration. Run `python3 integration/test_native_dd.py`
with each profile. The private build links DD's guest driver into the
standalone host. It accepts import-free dd_fetch fixtures only. Do not
expose its control channel or run untrusted code.

Run [the DD network gate](SPEC.md#l22-bounded-tcp-delivery-from-dd-scriptw-process-workers)
to test two interpreter workers under TCP backpressure, resets, deadlines
and generation reuse in a temporary source tree.

Run `python3 integration/test_event.py` for the staged DD public poll loop
and streaming JS guest (L24). The separate `python3 integration/full_dd.py`
gate fails while the complete server still needs unsupported imports.

With read-only access to the pinned private goose-sqlite revision,
`python3 integration/test_routes.py ../goose-sqlite` tests DD's actual
restore, public routing and streaming over immutable SQLite backups (L25).

For a control database produced by stock DD, see the [offline handoff
test](integration/test_handoff.py) and L26 in SPEC.md. This checks both
activation and rollback using the stock oracle in a temporary directory.

The [SQL ABI handoff](SQL_ABI.md) covers DD statement and observer
ownership. Run `python3 integration/test_snapshot.py` to test isolated
Scriptw resets after growth and `python3 integration/test_native_bridge.py`
for the separate native suspend/resume conformance probe.

The [restored DD profile](https://github.com/mewhhaha/goose-codecs/blob/ea65e037697773eb1730848e1bfd762e7d336f43/SPEC.md#c33-attributing-restored-dd-response-cost)
compares the L28 snapshot change on the original DD poll loop, including
time in guest execution, queues, encoding and poll. It needs read-only
access to the pinned private sibling checkouts and the stock DD oracle.

Run `python3 integration/test_native_event.py` for a real compiler-generated
Scriptw guest on the DD poll loop, including stale resume, deadline and
mixed-load checks. See L31 in SPEC.md for the opt-in scope and measurements.

[Live replacement and rollback](SPEC.md#l38--live-replacement-and-rollback-on-one-dd-listener)
use a single inherited listener with a native process per DD generation.
The private test requires a separate stock control oracle.

[The control database gate](SPEC.md#l40--dd-control-database-publication-and-recovery-gate)
verifies Goose publication, rollback, interrupted checkpoint recovery
and stock DD restart on existing and fresh control catalogs. The full executable gate
remains separate in [SQL_ABI.md](SQL_ABI.md).

[Committed native routes](SPEC.md#l43--committed-dd-routes-in-the-native-event-loop)
connect the direct Goose control owner to DD's public event loop through
a bounded private channel, including interruption, restart and rollback.
The full DD executable gate remains separate.

[Native guest isolation](SPEC.md#l46--native-guest-ownership-dirty-tails-and-request-isolation)
covers reset, snapshot restore and dirty regrowth in the staged event
loop. Full DD worker ownership remains an open integration gate.

[Shared core](SPEC.md#l47--multiplexed-native-turns-on-the-dd-core-inbox)
tests two DD lanes on one native executor. Pass `--core` before the L43
paths to include first deployment, recovery and rollback.

## Registered native DD

[L59–64](SPEC.md#l64--authenticated-overflow-deployment)
require private histories for SQLite, codecs and HTTPS. Run on Linux
x86-64 with Node 24.22.3 (OpenSSL 3.5.9) for the independent D39 oracle.

```sh
export GOOSEW_DAEMON=0 GOOSE_OPT=-O2
set -- ../goose-sqlite ../goose-codecs --https ../goose-https
python3 integration/full_dd_native.py "$@"
python3 integration/full_dd_native.py "$@" --persist --deployment
python3 integration/full_dd_native.py "$@" --sockets
python3 integration/full_dd_native.py "$@" --callbacks
```

The first command requires a complete registered static ELF and checks
its real CLI. The second uses an instrumented executable with disposable
storage grants, authenticated deploy, public response reset and restart,
then checks the signed L70 deployment on the same binary. It serves
the exact 5610-byte source after restart and rolls back to the first
1510-byte source. The separate 12289-byte request must fail with 503
and preserve the selected version and warm key. These sizes describe
specific fixtures. This ordinary workflow excludes TLS interruption.
The other commands check SQL dispatch and compiled callback entries.

The persisted command requires a warm authenticated replacement and
rollback, with an old gzip response draining or resetting first. It
checks deployed Memory mutations, retries the cancelled command on the
restored route, verifies stock shard recovery and repeats after restart.
It terminates the queue-owning SQL dispatcher before and after publication
during authenticated replacement and grouped callbacks. A dedicated
supervisor replaces that dispatcher without replay. The gate also exercises
eight idle replacements and checks continued service on other connections.
Single-key KV failures check prior or published storage before reuse.
Unknown outcomes quarantine the shard. See L69 in SPEC.md.
An active launcher with a clean backup replenishes four SQL lanes and two reserves. Non-memoized
operations fail when every lane is unavailable. Other shared queue owners
remain fail-stop. See the L72 process and capacity limits in SPEC.md.
Private rotation defers one control request while public Scriptw clients
continue on the active version. Trust and storage grants are
fixture-only. See the [SQL handoff](SQL_ABI.md) for the provider. Omitting
HTTPS preserves the 11-import negative control. Use `--check-blocker`
only for that control or the SQL-only case.

See L79 in SPEC.md for current provider pins and L70 for the control. The Linux-owned ordinary
deployment client consumes the signed provider APIs from those archives.

### Matched DD read costs

Add `--read-cost /absolute/path/to/stock/dd_server` to the registered
`--persist --deployment` command. The stock executable must match the
digest in integration/test_handoff.py. This rebuilds both L70 and L81,
checks each unchanged signed server and runs the disposable local
#83 and #84 read fixtures. It also resets one of two concurrent JS
requests during suspension and during snapshot delivery, then checks
worker reuse, replacement and stock restart. Run each direct profile. The test reports
the first route, warm p50 and p95 separately from traced base and WAL
reads. The extra scoped list series is an explicit test-only selector. Read the HTTP
status first. Timings for the explicit 500 controls measure only errors.

To require this test in the registered workflow set
`GOOSE_REQUIRE_DD_HTTPS=1` and `GOOSE_REQUIRE_DD_READS=1` with
`GOOSE_STOCK_DD` and the three existing private history paths.
No additional repository scopes are needed. There is no remote service
or Fly dependency.

### Clean local workflow replay

On Linux x86-64 with the workflow prerequisites and PyYAML available,
execute the direct job's shell steps from a clean archive of a reviewed
commit. Run from the repository root. Each profile gets its own build
directory. This uses preinstalled system tools and no GitHub Actions.
Private integrations remain visibly off in this default replay. Run the
paired commands in SPEC.md separately with authorized checkouts.

```sh
set -eo pipefail
for opt in -O0 -O2; do
  out=$(mktemp -d)
  git archive HEAD | tar -C "$out" -xf -
  (
    cd "$out"
    export GOOSE_OPT="$opt" GOOSEW_DAEMON=0
    python3 - <<'PY'
import os, subprocess, yaml
with open(".github/workflows/test.yml") as f:
    steps = yaml.safe_load(f)["jobs"]["direct"]["steps"]
for step in steps:
    script = step.get("run", "")
    if not script or script.startswith("sudo apt"):
        continue
    env = dict(os.environ, **dict.fromkeys(step.get("env", {}), "0"))
    subprocess.run(["bash", "-eo", "pipefail", "-c", script], env=env, check=True)
PY
  )
done
```

The local replay may reuse hash-verified tool archives from build/
and a preinstalled environment matching the workflow dependencies.
A successful replay does not verify hosted scheduling or private jobs.

[L56](SPEC.md#l56--grouped-memory-mutation-delivery-after-client-resets)
extends the L55 command with grouped mutation recovery at four failure
points and real disconnects before and after the SQL result is queued.

The registered persistent fixture now uses two clean launcher processes.
[The L75 and L76 recovery contracts](SPEC.md#l75--interrupted-worker-transfer)
cover one interrupted grant or one lost launcher at a time on Linux x86-64.
