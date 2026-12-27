# Linux host contract and release gates

The target is a **trusted single-threaded Linux x86-64 process** built by
goosew v2026.6-2 direct memory64 Wasm, then wtime-aot v0.14.0 bootstrapping
the private linker from [wtime 5349e35](https://github.com/mewhhaha/wtime/tree/5349e35a9270489c0b3c622598d2223ea6611d55).
[build.py](build.py) pins SHA-256 for all three artifacts. Build tools need
glibc 2.39+, curl and Python 3.12+. The final process must start directly
with no dynamic loader or external runtime. Only the x64 backend is supported.
ARM64, macOS, Windows, other Wasm hosts and sandboxed use are unsupported.
This contract can change internally as described in [AGENTS.md](AGENTS.md).

## Required evidence

| ID | Contract | Reproducible check |
| --- | --- | --- |
| x64 context | The 1024-byte standalone prefix must preserve the [reservation map](docs/context-layout.md) and 56 private grants. Review source changes before repinning. | `tests/test_context.py` rejects layout drift, reordered scheduler words and unreviewed inline accesses before writes. `tests/context_elf.py` checks grant boundaries, file reads, worker startup with a full grant table and the optional HTTPS hook. |
| L1 | No generated C, native object input, external compiler or external linker in the consumer build. Produce direct Wasm then x64 ELF with LOAD and without INTERP/DYNAMIC. | `tests/audit.py` traces a fresh build, fails closed on unknown executables and native build files, then checks program headers. `test_artifacts` also checks the Wasm import names. |
| L2 | Four IPv4 or sixteen unscoped IPv6 address octets, host-order port 0–65535, network byte order on wire. TCP descriptors nonblocking and close-on-exec. Negative Linux errno on failure. | `test_host_calls` checks IPv4 and IPv6 loopback, invalid inputs, ephemeral port, EADDRINUSE, EAGAIN, connect + SO_ERROR, payload and EOF. `test_split_frame` uses a Python client independent of Goose. |
| L3 | Poll record is little-endian i32 fd, i16 events, i16 revents. -1 waits indefinitely, 0 probes and positive i32 values are milliseconds. READ=1, WRITE=4, ERR=8, HUP=16, NVAL=32. A successful wait replaces all revents. | `test_host_calls` covers second-slot readiness, timeouts, overflow, reset, invalidated fd and eventfd coalescing. |
| L4 | Slices are borrowed synchronously. An operation may transfer fewer bytes. Read zero on a nonempty buffer is EOF. Suppress SIGPIPE and close each owned fd once. | `test_split_frame`, `test_malformed`, `test_premature_eof` and syscall observation below. See pressure coverage below. |

These checks run as an unprivileged user on loopback. Python generates the
split and truncated frames independently. The artifact and runtime checks
complement each other. Static ELF headers alone cannot rule out statically
linked C. The build audit covers observed file opens and process creation,
not the provenance of the released compiler executables. Build tools,
strace and the Python oracle may themselves use libc.

## Reproduce

From a clean checkout on Ubuntu 24.04 or Debian 13 with strace and permission
to trace child processes, run the following. Missing tools must fail the run.

```sh
GOOSE_OPT=-O0 python3 tests/test_linux.py
GOOSE_OPT=-O2 python3 tests/test_linux.py
python3 tests/audit.py
python3 tests/bench.py
```

The audit uses a new directory and compiler cache, reusing verified download
archives. Timing includes unpacking and tracing overhead. The benchmark checks
each reply and reports process startup plus TCP round trip. Timing is evidence,
never a correctness threshold. For syscall inspection use the README command.
On the verified x64 run the kernel observed socket with NONBLOCK and CLOEXEC,
bind, listen, getsockname, poll, accept4 with both flags, poll and recvfrom for
each fragment, poll and sendto with MSG_NOSIGNAL, then two successful closes.

## Consumer boundaries and open gates

[DD ca6dff2](https://github.com/mewhhaha/dd/tree/ca6dff2f2a5a09cafd2ce8e27f53ab5fccdcbeae)
uses generation-tagged handles and maps retry to -2 on accept, -1 on read and
0 on write. Preserve those values at the consumer adapter. Keep raw negative
errno in this library. DD's C host also configures TCP_NODELAY, reuse, process
signals and completion pipes. No full replacement is claimed. Pen's headless
renderer and desktop devices are outside this TCP contract. wtime's private
runner is the implementation reference, with the OS peer as independent oracle.

Pending release gates include full DD service parity and sustained
load. Unimplemented gates do not count as passing tests.

Baseline on Debian 13, Linux 6.18 x64, AMD EPYC 9V74, glibc 2.41 with warm
archives and cold compiler cache. Traced builds took 3.55 seconds at -O0
(205,674-byte ELF) and 4.48 seconds at -O2 (234,410-byte ELF). The optimized
50-process check measured 1.78 ms median and 2.34 ms p95 including client
and subprocess overhead. Re-run on the target machine before comparing.

### L5. Child lifecycle

`test_host_calls` creates a worker via the trusted runner, observes its
eventfd wakeup, cancels and reaps it, and requires ECHILD on a subsequent
wait. A second worker exits normally and its raw status must survive join.
The host owns one endpoint of a blocking seqpacket pair and exactly one
join or cancel per child. Close unused inherited descriptors in children.
Use this only in single-threaded hosts. `remaining_ms` takes nonnegative
monotonic timestamps, rounds up and caps to signed poll range. Recompute
after EINTR. `shutdown_fd` is for commands that exit after shutdown.

### L6. Opt-in DD interpreter integration

Run `python3 integration/test_dd.py`. This is a representative isolated
guest host, not the complete DD server. The harness verifies a downloaded
archive of DD ca6dff2 and modifies only its disposable copy. It builds the
[host](integration/dd_host.goose) twice, once under the same cold tool and
ELF audit as L1. It also checks the running host's /proc mappings for shared
objects. No compiled fixture or DD source is checked in.

* The staged [adapter](integration/tcp.goose) replaces the POSIX externs.
  DD retains its handle generation, poll records, HTTP parser and serializer.
  Loopback is the only permitted bind address. Reads and writes translate
  retry results according to DD's C contract. TCP_NODELAY and reuse are absent.
* The host reads a trusted worker (at most 1 MiB) from stdin to EOF, validates
  it with DD's embedded wtime and announces the port on stdout. POST /invoke
  returns DD's JSON invocation envelope. The staging script selects the
  interpreter portion of dd_wasm and rt_run_wasm, replacing the registry
  lookup with a module handle. The guest runs interpreted in a fresh child.
* `test_dd_fixtures` uses DD's own dd_fetch and dd_handle generators. The
  separate echo guest checks request copying and binary result handling for
  64 HTTP invocations from 12 client threads. The test verifies return to the
  baseline fd count and no remaining children. `test_timeout_and_shutdown`
  stalls an HTTP request while serving another, observes the one-second
  deadline, then checks SIGINT with a live child and SIGTERM on ordinary exit.
  The invalid module and unreachable instruction cases cover rejection and
  isolation. A trapped child must not prevent a subsequent invocation.
* Up to eight children are active. Each owns one connection. The parent
  cancels and reaps on deadline or shutdown. The deadline covers each child,
  not startup validation. Process creation and polling are Linux specific.
  Requires unprivileged clone, /proc, eventfd, signalfd and strace in tests.

On the baseline machine the optimized audited consumer build took 5.54 s,
producing 2,705,032 Wasm bytes and an 8,083,806-byte ELF. One 64-request run
took 108 ms including Python client overhead. These measurements do not
establish capacity. The .elf has no linked DD C host, libc or shared loader.

Still open for full DD adoption are deployment/auth, persistent state,
Scriptw and its native loader, queue/thread ownership, deferred requests,
WebSockets, outbound HTTP, crypto, compression, DNS, IPv6, signal restoration,
large HTTP response scheduling and non-x64 runners. Treat the guest host as a
local integration target with trusted input, never a public deployment.

### L7. Real TCP backpressure

The host check stops reading until a nonblocking send reports EAGAIN, then
drains and compares every byte and requires POLLOUT recovery. It accepts short
writes without assuming a specific kernel buffer size. A 64 MiB ceiling fails
the fixture if backpressure cannot be demonstrated. `test_kernel_contract`
uses strace to require nonblocking and close-on-exec flags on socket and accept4,
MSG_NOSIGNAL on the failed send, and successful write readiness. This covers
the transport independently of an HTTP application's buffering policy.

### L8. Stable pager I/O

Run `python3 tests/test_file.py` and `python3 tests/audit.py src/file_probe.goose`
in both profiles. This covers the file operations requested by
[goose-sqlite 8e2a809](https://github.com/mewhhaha/goose-sqlite/blob/8e2a809/PAGER.md).
Start the probe only in an empty disposable directory with `--allow-files . --`.
It reads commands on stdin and may create, overwrite, truncate or unlink db.

* `test_grants` requires explicit access, a single basename, openat2 confinement,
  no symlink following and a regular inode. Use a trusted private local directory.
  The kernel must support openat2 (Linux 5.6+). Creation is exclusive with
  permissions 0666 subject to umask. Hard links are possible. A directory
  grant cannot protect against other writers in the same directory.
* `test_inode_and_eof` compares device, inode, length, preferred I/O size and
  bytes with an independent process. Keep the open handle across rename,
  replacement and unlink. Check sparse offsets above 4 GiB, EOF, truncate,
  file and directory fsync. st_blksize is not a sector size or atomicity claim.
* `test_partial_io` injects ENOSPC and EINTR after a successful 4096-byte
  write, EINTR on the second read and EIO on each sync. Return the transferred
  count and the original negative error. Never acknowledge failed sync or
  silently retry. Close consumes ownership even if the kernel reports failure.

The API uses wtime's existing preopen, open, read, write, mutate and control
support. Blocking filesystem calls belong outside the network reactor.
It does not implement transaction ordering, recovery or WAL.

### L9. Byte-range locks

Run `python3 tests/test_locks.py` on Linux x86-64 with dpkg-deb and
/usr/bin/python3. This builds the direct candidate and checks the exact
SQLite 3.46.1 source ID and Debian library digest used by
[goose-sqlite](https://github.com/mewhhaha/goose-sqlite/blob/95884db/scripts/reference.sh).
Only the independent test process loads that library. The candidate receives
real kernel lock conflicts, never simulated lock results.

* Positive-length signed 64-bit ranges use SEEK_SET and nonblocking Linux
  F_OFD_SETLK. EAGAIN and EACCES indicate contention on acquisition. Treat
  other negative results as failures. F_OFD_GETLK tests for conflicts with
  a write lock. Check your own connection's reservation separately.
* `test_stock_writer` observes a stock RESERVED lock and verifies a stock
  transaction fails to commit under Goose SHARED, then succeeds on release.
  `test_goose_writer` tests the reverse, including PENDING blocking new
  readers, failed EXCLUSIVE upgrade, retry, explicit unlock and close.
  The probe uses SQLite's 0x40000000 pending byte, next reserved byte and
  following 510 shared bytes. The pager owns the actual lock state machine.
* Each open file description owns its locks. A contending second open in
  the same process fails and closing it preserves the first owner's lock.
  Process-scoped POSIX locks would be lost on unrelated closes. Duplicated
  and fork-inherited descriptors share ownership. Close inherited copies
  before worker use. Never mix POSIX and OFD ownership for one database
  inside the same process. Use a local filesystem supporting OFD locking.
* The temporary x64 linker adds one typed binding in [build.py](build.py).
  It passes a private 32-byte struct flock to syscall 72 using pointer mask
  4 for the third argument. Only [support/ofd.goose](support/ofd.goose)
  selects the two commands. It accepts scalar ranges, never memory pointers
  from the caller. The verified wtime archive and upstream tree stay intact.
  The release linker alone does not implement this private host ABI.

These tests exercise rollback-mode contention. WAL shared memory, sector
guarantees, pager recovery and DD transaction retries remain separate gates.
The file probe is audited via L1 including the extended linker.

### L10. Temporary DD package, replacement and public routing

Run `python3 integration/test_dd.py` in each profile. It builds and audits
both `dd_package` and `dd_host`. The fixture uses the same verified archive
as L6. No consumer files change. Scope is one local volatile worker with
a trusted control process. The public HTTP listener is loopback-only.

1. Stage DD's package-deploy flag parsing, Wasm detection and JSON builder.
   Run `dd_package.elf --allow-files . -- package-deploy Example worker.wasm --public --temporary`
   in a disposable input directory. Verify CompiledWasm bytes independently.
2. Pass a nonblocking Unix stream on fd 0 to `dd_host.elf -- --control`.
   Only this owner can submit a single outstanding HTTP POST /v1/deploy.
   The test exercises a fragmented request while the previous worker serves.
   Control EOF stops the host. Malformed HTTP, pipelining or exceeding
   1.5 MiB of control framing also terminates this test host.
3. DD's request parser, strict deployment fields, worker name and config
   validation, pure Wasm detection and ABI check run before publication.
   The fixture rejects unsupported capabilities. Store only an active
   name, module handle and up to 1 MiB of compact Wasm. Deployment IDs
   are local counters. Validation is synchronous in the parent, so only
   load trusted test packages. Deadlines cover requests after accept.
4. DD's public host extraction uses fixture.test. The host maps successful
   requests through rt_run_wasm, decode_response and http_write_response.
   Verify status, guest headers, body, HEAD, case and port handling, wrong
   host and denial of control paths on the loopback listener. An accepted
   child finishes against its inherited snapshot while later connections
   observe the new generation. A failed update preserves the live bytes.
   Eighteen wrong-ABI modules exercise recovery after the DD pool rotates.

`test_package_deploy_and_serve` and `test_reject_replacement` cover this
opt-in path. The original raw-guest entry remains the L6 interpreter and
transport regression. This is a subset of DD, with no persisted deployment,
auth token, TTL scheduler, queue, application cache, assets, bindings, JS
or Scriptw loader. Future DD storage and WAL belong to goose-sqlite.
Outbound HTTPS belongs to goose-https. Linux still needs integration with
the real scheduler and a decision on native Scriptw artifact loading.

### L11. Native guest images and interruption

Run `python3 tests/test_native.py`. This builds the pinned wtime-run entry
via `./build.py --native-runner` in a cold audited directory with the same
trusted x64 linker as L1. The upstream runner uses 8,388,608 virtual pages
for its sparse memory64 address space. Allow sufficient build RAM and
virtual address space. Only run trusted images created in a private directory
by the verified compiler. Native images execute with full host privileges.

The independent Python generator emits two small WASI Preview 1 modules.
Compile to the native Store format, check the source digest and WTMS0003
footer, remove the source, require default refusal and explicitly allow
the fresh artifact. Verify proc_exit(37) and a live loop interrupted by
an 80 ms epoch deadline. The runtime trace requires a successful executable
mapping, its release after exit or interruption, no separate execution
engine and no shared library opens. Require a standalone runner ELF without
INTERP or DYNAMIC. The separate Store image is an x64 ET_DYN object with
a dynamic table. It must have no interpreter or DT_NEEDED dependencies.

This exercises the upstream native loader, independently of the L10 DD
interpreter. It cannot load DD's Scriptw C guest ABI and does not establish
native DD execution. The deadline test covers guest computation. A blocking
host import can delay cooperative interruption.

The traced -O0 and -O2 builds on the baseline machine took 32.6 and 36.3
seconds respectively. The optimized runner was 27,057,931 bytes. Each image
was 8,949 bytes. Traced interruption took 86 and 88 ms including startup.

### L12. Private SQLite consumer gate

Run `python3 integration/test_sqlite.py /path/to/goose-sqlite` with
[a8ec259](https://github.com/mewhhaha/goose-sqlite/tree/a8ec259f4a8a2764ffc8a13e592d54fc0f3c56be)
available in the local clone. Archive the pin and build the consumer's
shard_io and wal_read entries against **this checkout's** src/linux and
build.py. Require L1 on each. The SQLite repository's scripts/dd.sh
builds its pinned DD SQL reference transport, using a separate vendored
host for that script's state-candidate control. Only the linux and
wal-reader gates below exercise the replacement host. The consumer's
reference script verifies the Debian SQLite 3.46.1 shell and library.
All files are disposable. Ordinary single-repository CI records this
private consumer gate as unrun.

Both direct profiles passed all 14 TestLinuxIO and 8 TestLiveReader
cases. These include rollback, interrupted file extension and recovery,
competing owners, a killed live WAL reader, stock checkpoints and reader
mark assignment races and failures. The WAL reader audit took 3.63 s
and 4.14 s with 298009 and 322729 byte ELFs. The Linux host supplies
mapping, file, ordering and lock primitives. The consumer owns the
WAL protocol. No live Goose WAL writer, full DD storage replacement
or production power-loss claim follows from this gate.

### L13. Processor affinity and the typed queue boundary

Run `python3 tests/test_threads.py` and, with a private clone containing
[HTTPS 2ff41ea](https://github.com/mewhhaha/goose-https/tree/2ff41ea73d826207d7927d67f47991ac834d5073),
`python3 integration/test_https_threads.py /path/to/goose-https`. Set
GOOSE_OPT=-O0 or -O2. The latter test stages the exact worker probe and
uses the consumer's v2026.6-5 goosew, v0.15.0 wtime-aot and temporary Linux
linker. Both tests require the same verified wtime 5349e35 sources. The
private checkout gate runs separately from CI. Invoke the HTTPS linker's
bindings hook and its own affinity check, control, marker and transfer
probes, and inspect all three ELFs. Both profiles passed with this host.
A blocked probe fails this gate. The stock linker and the consumer's
older vendored runner are outside that result. No production HTTPS worker
or trust store changes are implied.

Only the disposable x64 linker admits `goose.hardware_threads () -> i64`.
It resolves to wtime's existing wt_parallelism, backed by sched_getaffinity
with a 1024-byte mask and a fallback of 1. This counts allowed logical CPUs.
It does not model cgroup time quotas, GOOSE_THREADS or worker stack limits.
A tiny independently assembled import fixture avoids goosew folding the
single-thread query to a constant. Both profiles returned 1, 2 and 5 with
the corresponding affinity masks and refused a different result signature.

The private runner also binds goose.thread_spawn, thread_wait, qput,
qget, qpoll and qlimit for the compiler's ordinary packed memory64 ABI.
Require exact signatures, including goose.packet_alloc and goose.worker
for spawning. Every binding is restricted to trusted application builds.
See [scheduler_x64.goose](support/scheduler_x64.goose) for the ABI.

* Context words 840 through 864 hold the scheduler pointer, spawn source,
  worker ID, length and staging index. A clone inherits the spawn source
  by copy on write. The child resets its stack and mapping registry and
  reruns Wasm initialization with fresh linear memory. Copy the packet into
  its allocator and call the worker export. A parent-death signal plus a
  parent PID check covers a lost owner. Inherited file descriptions and
  the old private address space remain until child exit. Avoid spawning
  with sensitive descriptors, outstanding pager locks or large live heaps.
* Share one sparse anonymous mapping of 136402944 bytes. Each of 32 typed
  FIFOs holds up to 64 packets of at most 65536 serialized bytes each.
  Return false on a full queue, oversized put or invalid limit. A lower
  limit does not evict queued data. Copy out under a queue lock, release
  the lock before calling the guest allocator and bounds-check both packet
  and 12-byte metadata. Compare a wake generation in FUTEX_WAIT to avoid
  losing a put between empty inspection and parking. Timed reads recompute
  remaining monotonic time. Lock contention beyond five seconds is fatal.
* Only the owner spawns and joins, with up to 32 unjoined workers and
  generation-checked IDs. Reap each ID once. During idle reads and joins,
  check for a failed worker, terminate and reap remaining workers on such
  failure and fail the application. A normal stop requires a consumer
  message and join. No asynchronous thread cancellation or deadlock detection.
  Unsupported nested or contained spawns, oversized spawn packets and
  exhausted worker or type slots fail closed. No vector spawn, thread_array,
  shared native handles, shared fd table or general Rust host parity.
* Require FIFO, full and empty states, timeout, 40 spawn and join cycles,
  a 60000-byte owned payload, copied reachable globals and worker failure
  during both get and sibling join. The separate HTTPS probe requires one
  real transfer and join. CI must fail for any missing scheduler binding.
  Audit the probe's cold build with `python3 tests/audit.py src/queue_probe.goose`.

For another verified temporary build call
`build.install_runner_bindings(wtime_source_root)` immediately after
extracting the pinned source and before loading its scripts/build.py.
Use a fresh tree per linker. This helper also installs L9. Never apply
it to an upstream checkout or to a general-purpose guest compiler.

### L9 extension. Read-only handles

`linux::open_readonly(dir, name, file)` opens an existing regular file with
O_RDONLY, O_NOFOLLOW and O_NONBLOCK. It shares ownership and positional I/O
rules with `open_file`. It grants no snapshot isolation. Use an immutable
copy or a consumer lock protocol. `tests/test_file.py::File.test_readonly`
requires ENOENT on a missing file, EBADF on pwrite, EINVAL on ftruncate,
successful shared locking, clean close and unchanged contents. L9 lock and
build audits remain mandatory in each profile.

### L14. DD restart from an immutable control database

Run `GOOSEW_DAEMON=0 GOOSE_OPT=-O0 python3 integration/test_restart.py /path/to/goose-sqlite`
and repeat with -O2. Requires the private Git object
`dbe93e56f897e47c2c8084ce982a833032fb070b`. Stage its image reader with
L10's DD pin in a temporary directory. The independent fixture uses the
SQLite project's verified 3.46.1 CLI and Python library packages. Keep
those outside the consumer build. Audit the new entry through L1. Compare
the following with DD's own SQL extracted from dd_storage.goose.

* Run DD's staged package builder without --temporary. Use the two exact
  CREATE statements, deployment insert and active upsert from DD. Take a
  SQLite Online Backup and close stock connections before each startup.
* `dd_restore.elf --allow-files . -- --control` reads an immutable DELETE
  mode control.db up to 16 MiB via L9 and closes it before serving. The
  typed scan implements the active lookup by both deployment ID and name.
  Compare with the stock LEFT JOIN. Require exactly one active public,
  persistent Wasm worker and the L10 capability and size limits. Revalidate
  individual JSON columns and pass the result through DD's deploy parser,
  worker validation, public routing and interpreter. No writes to the file.
* Verify fetch, handle, then rollback to fetch across three separate process
  starts. Require exact HTTP results, grant and descriptor cleanup, no
  persistence through the temporary control channel and byte-identical DB.
  Fail before listening on missing, mismatched, extra or unsupported rows,
  broken modules, truncation, WAL and journal sidecars. Only supply trusted
  offline backups. Sidecar checks cannot coordinate live concurrent writers.

The test adapter supplies a single-worker lookup in place of DD's SQL
transport and multi-worker restore loop. DD persistent POST remains blocked
on a control-table write transaction with both primary indexes, history
and active update. The pinned Goose SQLite KV/Memory writer targets shard
tables. Keep control persistence in that project instead of introducing
a parallel deployment log. This gate cannot establish scheduler, live WAL,
Scriptw or arbitrary DD startup parity. CI reports L12, L14 and L18 unavailable
without a private checkout. A passing public-fixture job alone covers neither.

### L15. Shared WAL-index host primitives

The [SQLite pager boundary](https://github.com/mewhhaha/goose-sqlite/blob/3e8a44cd270a94c7a67533e56b32d09549adf432/PAGER.md)
requires stable file-backed shared regions, byte locks and ordered native
access. Run `python3 tests/test_shared.py` and
`python3 tests/audit.py src/shm_probe.goose` alongside L9 in each profile.
The runtime needs no SQLite library. Only the separate stock test process
loads the same pinned SQLite 3.46.1 oracle as L9.

Import `linux.file`, `linux.shared` and `linux.lock`. All offsets are bytes.

| Interface | Required behavior |
| --- | --- |
| `var r = linux::Region {};` and `linux::map_shared(file, offset, length, writable, r)` | Map an existing regular-file extent with MAP_SHARED. Offset and positive length must be 4 KiB multiples. At most 1 GiB per region. No automatic extension. Zero on success, negative errno on failure. |
| `linux::load_acquire(r, offset)` | Return a native-endian uint32 widened to i64, or negative errno. Require four-byte alignment and complete containment. |
| `linux::store_release(r, offset, value)` | Store a u32 only on a writable map. Preserve neighboring words. Return zero or negative errno. |
| `linux::shared_barrier()` | Full CPU memory fence (x64 mfence). No disk durability guarantee. |
| `linux::unmap(r)` | Release the entire region. Zero consumes the token. Keep ownership on failure. Do not copy Region or unmap while in use. |

The verified runner owns a 4 KiB private registry for up to 127 mappings
per process context. Slot 1016 in the pinned 1024-byte x64 launcher context
holds its pointer. Only a generation token reaches the application. Reuse
wtime's aligned view atomic and fence operations. Stale tokens return EBADF.
Simultaneous registry access can return EBUSY. Scope is serialized trusted
host calls, with a single owning process and no inheritance across workers.
A mapping remains bound to its original inode through rename and descriptor
close. **Keep the File open while relying on its locks.** Never rely on a
mapping alone to hold them. In the pager retain readers, unmap after the
last user, unlock explicitly, then close. Never truncate a mapped extent.
A concurrent shrink can cause SIGBUS. No live network filesystem support.

* `test_mapping` uses a scratch file and independent Python mmap at a
  nonzero offset. Require bidirectional visibility, read-only refusal,
  rejected misalignment, past-end and stale access, explicit pin conflict,
  unchanged adjacent word, mapping stability under replacement and removal
  from /proc maps on detach.
* `test_stock_wal` keeps stock SQLite open throughout. Take a shared
  dead-man-switch byte lock on an existing -shm, map region zero read-only,
  compare both header mxFrame words against the stock file before and
  after commit, and require writer conflicts in both directions. Hold the
  checkpoint byte against a stock TRUNCATE checkpoint, release, observe
  zero frames and a new commit through the same mapping. Check integrity
  and all rows. All comparisons run at explicit quiescent points.
* This does not select a live WAL snapshot or modify live reader marks.
  Goose SQLite still owns index initialization, barriers between header
  copies, read-mark validation, locking order, growth, crash recovery and
  checkpoint/reset rules. Consumer acceptance requires a Goose reader
  surviving concurrent commits and checkpoints, followed by two-way
  restart and crash tests. A frozen WAL fixture alone cannot prove this.

### L16. Native DD fetch through the staged guest driver

Run `GOOSEW_DAEMON=0 GOOSE_OPT=-O2 python3 integration/test_native_dd.py`
and repeat with -O0. Run L10 alongside it. Only use trusted, disposable
packages. Native execution and the private linker's pointer imports are
privileged. This test is unsuitable for untrusted tenants.

**Build.** Stage L10's DD pin with the exact wtime source from its build.sh
(`b7bbde582cb0343fb404662cf60cf46708744858`, SHA-256 verified archive).
Keep the same pinned goosew and wtime-aot binaries as L1. Only in a private
temporary directory, compile DD's guest.driver with its host and wtime's
Goose embedding code into one memory64 module. Change the private embedding
linker's target to a standalone ELF. Use the standalone _start once, omit
DSO initialization and delete the transient linker after use. Preserve
wtime's typed native pointer resolver only in that private build. This
eliminates the need for DD's memfd, dlopen, dlsym and pthread C bridge in
this single-owner case. A second general-purpose dynamic loader would
duplicate the resolver and introduce another lifetime protocol.

**Runtime.** Start L10's control channel, package a real dd_fetch worker,
POST it, and request the public host on loopback. Retain DD's request,
response and worker validation code. Admission uses DD's existing module
and export checks. Require dd_alloc and dd_fetch. Reject any imports and
start sections before instantiation. The L10 interpreter accepts the same
valid dd.now_ms import that the native gate rejects. Cold-compile and run
in one child per request through DD's dd_dispatch OPEN, RESET, ALLOC,
WRITE, FETCH, READ and CLOSE operations. Native words and handles remain
inside the host. Limit fuel to 10 million, set the driver page ceiling to
256 on reset, bound the copied response to 1 MiB and retain the parent's
one-second child deadline. The page ceiling applies after instantiation.

**Evidence.** Trace the consumer compile after fetching and staging DD.
Reject C/native object inputs and unexpected tools. Check Wasm magic and
static ELF segments separately. Trace the ELF with four requests. Require
one exec, no shared library opens and an executable mapping followed by
munmap in each request child. Exercise a normal response, unreachable,
an infinite loop and healthy replacement. Independently require method
bytes to affect the response across 16 concurrent GET/POST requests,
failed replacement preservation, stalled-client timeout, SIGINT shutdown
and child reaping. On this x64 host an audited -O2 build took 9.29 s,
produced 4,598,247 Wasm bytes and 12,891,807 ELF bytes, and served 16
requests at concurrency four in 43 ms. No throughput guarantee.

**Limits.** The staged closed-worker linker has no guest callback bindings.
This gate exercises the native driver used by Scriptw, including Wasm
translation in the request process. It does not execute JS, Scriptw
bridge imports, suspension/resumption, cross-lane module sharing or the
queue scheduler. No precompiled guest images are accepted. L14 snapshot
restart and L16 temporary deployment are distinct entries. L18 combines the reader and native driver. Production
admission, persistent writes and reuse across requests remain open.

### L17. DD executor deadlines and permit admission

L10, L14 and L16 now run DD's own runtime/executor.goose deadline,
wait_ms and expired functions in their parent poll loop. A partial request
must time out independently of other clients. Interrupting a blocked wait
must leave each child's absolute deadline unchanged.

Run `python3 integration/test_scheduler.py` in each profile. Require L1
on a direct build of the same DD executor and verify disabled, clamped
and expired waits. Independently build DD's actual one-permit init, acquire
and release sequence. Require 16 complete acquire/release cycles.
L13 separately requires owned cross-worker payload delivery and join.
The existing HTTP host still bounds admission by child count.
Native lane suspension and asynchronous cancellation remain open.

### L18. Native DD restart from SQLite

The L14 command now also builds and audits a second standalone host by
combining the pinned SQLite reader with L16's embedding driver. In both
profiles, select one stock-created active dd_fetch version, change its
response using another stored deployment, and roll back to the original
ID across three independent starts. Require the same stock LEFT JOIN,
byte-identical backup, closed file, public host routing and rejection of
control writes as L14. The interpreter also accepts dd_handle. Require
native restart to refuse that deployment before announcing a port.
The combined -O2 cold build measured 8.79 s, 4,662,979 Wasm bytes and
13,074,432 ELF bytes locally. This covers restart from a preexisting
offline backup. Live persistence and WAL recovery remain outside the gate.

### L15 extension. Bounded byte access and growth

The [SQLite consumer pin](https://github.com/mewhhaha/goose-sqlite/blob/038b5fe02a9bb38141bb56ed23f1ed304d8a36c7/PAGER.md)
uses the first shared-region API. This extension adds
`linux::read_region(r, offset, dst)` and `linux::write_region(r, offset, src)`
for unaligned ranges up to 65,536 bytes. Zero succeeds. Negative errno
indicates failure. Bounds, token and access checks precede the private
wtime wt_store_sync_page copy. Empty reads at the end are valid. Reads
include an acquire fence and writes a release fence. A copy spanning words
is not atomic. Use the aligned word API for synchronization fields.

`tests/test_shared.py::Shared.test_growth` maps 32 KiB, extends the
underlying file, maps a second region, patches its last five bytes and
compares both regions with an independent file read. Recheck region one
after dropping region two. Refuse partial copies, invalid handles and writes
to read-only maps. The live SQLite test now compares both complete 48-byte
header copies at quiescent points. The private consumer must update its
pin before using this extension. Do not use a bulk copy as an atomic
snapshot while writers are active.

### L19. DD Scriptw typed queues and cooperative shutdown

Run `python3 integration/test_scheduler.py` in each profile. In addition
to L17 this audits a real interpreted guest through DD's Scriptw lanes.
[The harness](integration/scriptw.py) stages the SHA-verified L10 pin.
Select the interpreter branches of script_prepare, dd_scriptw_submit,
script_thread, script_execute and finish_turn. Keep DD's module cache,
worker snapshots, typed inboxes, script_publish, script_evict and
script_shutdown. Bind dd_notify to an inherited eventfd. Remove native
calls and storage/continuation branches. A suspension fails the turn.
The guest uses DD's e2e sum worker function body as dd_fetch with small
independently generated dd_init, dd_alloc and dd_state exports. No JS
compiler or shared native handle participates.

Require 96 rounds over competing lanes 0 and 1 with one actual executor
permit and independent synchronous lane 8. Mutate each sender buffer after
submit. Check the guest sum of all 4096 bytes against an independent
formula, reject crossed replies and verify module eviction. Hold the
permit across 32 deadlines. A separate looping guest must reach the
interpreter interrupt callback before reporting a deadline. The harness
observes that callback with one stdout marker. An unreachable instruction
must produce a distinct trap. Require a successful sum after each error.
Trace clone, wait4, eventfd close and poll in the owner, including all
three successful joins. The timeout bounds are part of the test.

Independently stop the owner at a settled barrier, signal one verified
worker via pidfd and require the idle receive to fail and the entire pool
to disappear. Restart in a new owner with a fresh shared mapping and no
replay. In-place replacement could inherit a lost permit or interrupted
queue operation. Only an external supervisor restarts in this test.
Compare per-process descriptors and resident memory after rounds 32 and
96. Require unchanged descriptor counts, growth at most 16 MiB and at
most 128 MiB resident per process. Both profiles passed with four fds
each and at most 844 KiB growth in the sampled interval. Audited builds
took 5.06 and 5.64 seconds with 4951384 and 7857976 byte static ELFs.

This establishes a bounded process-worker interpreter contract on x64.
It leaves native continuation yield/resume, genuine shared-memory threads,
SQLite suspension, unbounded request lifetimes and DD's HTTP event loop
open. The L16 guest driver and L21 transfer pool are separate gates.

### L20. Sustained queue ownership and lost-worker cleanup

`python3 tests/test_threads.py` also requires Linux pidfds, procfs and
strace with --kill-on-exit. Run an owner and one persistent worker with
a one-entry message queue. Change a byte per round and wait for each
matching acknowledgement. Pause both after 64 warm-up cycles and again
after another 2048 transfers of 60000 payload bytes. Require constant fd
counts and at most 8 MiB additional resident memory per process. Require
worker disappearance after join while the parent is still running.
Independently use the traced child's pidfd and verify its executable before
sending SIGKILL. Require a failed idle receive, a wait4 record of that
signal and host failure within three seconds. No arbitrary PID input.

Both local profiles held three descriptors per process. Each process
reported the same resident size at both barriers, 4556 KiB in the fast
run and 4560 KiB in the optimized run. This measures two snapshots of
one queue workload. It excludes transient peaks and does not prove
absence of leaks for all DD workloads or cancellation of executing guests.

### L21. Bounded process startup and DD transfer pool

No signature change to L13. Use `build.install_runner_bindings` with the
complete support directory on a fresh copy of the pinned wtime source.
The single spawn snapshot now accepts up to 262144 packed bytes, including
compiler-added lengths and reachable globals. Validate the full guest
source range before clone. Copy once into the new instance through
goose.packet_alloc and validate the destination. This uses copy-on-write
memory. Keep GL_PACKET at 65536 for qput and all dequeue buffers.
Resizing every queue slot for startup would waste memory. A source length
extending past memory fails. The host treats in-range bytes as opaque and
relies on the trusted compiler for the object schema.

Run tests/test_threads.py and tests/audit.py src/startup_probe.goose in
both profiles. With the pinned compiler, require exact bytes after the
parent overwrites its captured vector at packed lengths 65536, 65537,
156171 and 262144. Require qput rejection above 65536. Verify join by
wait4. A 262145-byte startup and an independently assembled memory64
module with a two-byte capture at the last byte of memory must fail
without clone. The application's entry remains static and L1 audited.

The private L13 HTTPS command also runs the actual dd_pool and slots
test at 2ff41ea on Debian 13. It requires the consumer's stock codec,
certificate and libcurl oracle prerequisites. In a temporary archive
remove its expected failure of the old runner, diagnostic relink and
diagnostic length logging only. Bind this scheduler directly through
the consumer's linker hook. Require stock-equivalent responses, four
concurrent TLS peers, 16 slots, realm ownership, cancellation, oversized
submission and result rejection, descriptor checks and four joined workers.
Both profiles passed. The 156171-byte size comes from the consumer's
pinned diagnostic. Its diagnostic linker is absent from the new gate.
No DD server deployment or change to a consumer's vendored runner.

### L22. Bounded TCP delivery from DD Scriptw process workers

Run `GOOSEW_DAEMON=0 GOOSE_OPT=-O0 python3 integration/test_transport.py`
and repeat with `-O2`. CI requires both on x86-64 Linux, with procfs
and strace. The usual DD pin, direct tool hashes, cold build trace and
static ELF audit apply. The trusted linker exposes only the SO_SNDBUF
setter through `linux::send_buffer(fd,size)`. The Linux kernel may
adjust its actual size. This adapter requests 16384 to exercise a
stalled writer and never assumes a whole write will succeed.

The opt-in [adapter](integration/transport.goose) uses DD's TCP handles,
poll snapshot, HTTP parser, Scriptw submit, interpreter thread function,
permits, result publication, wakeup and shutdown. Start two process
workers before listening. Require neither worker to hold any socket.
The host accepts one POST per connection with at most 53248 raw bytes,
64 headers and a positive multiple of eight body bytes up to 49152.
A generated public dd_fetch Wasm fixture returns eight copies of the
request body with the second inverted. Use that exact guest on stock
DD via its public CompiledWasm interface for the codecs comparison.
This test adapts the ABI at the Scriptw boundary. It is specific to this
guest's response header and memory layout.

The owner adds DD's generation-tagged socket handle to each staged
ScriptResult. A new invocation carries the positive handle in the
otherwise unused initial task status. A credit has key zero and status
equal to the handle, negated to cancel. Consume only matching generations.
Allow one unacknowledged packet per lane, at most 61440 data bytes and
a 65536-byte packed queue limit. Hold credit across partial socket sends.
Use the same monotonic deadline for reading, execution and delivery.
On a reset or timeout, close the socket, retain the lane until the
terminal reply and fail the test on a missing cancellation acknowledgement
after three seconds. The fixture buffers one bounded guest result per
lane. Delivery is incremental. It does not stream guest production.

Require 393216 bytes with split input, a second lane making progress
during a stalled write, exact resumed bytes, cancellation after both
TCP reset and stalled delivery timeout, incomplete expired HTTP framing,
discard of an injected old-generation queue result on actual descriptor
reuse, subsequent reuse, malformed and oversize rejection and disappearance
of both joined children. The test harness checks the sender's peak packet
size and the count of pauses, cancellations and stale results.

**Release gate open.** This disposable two-lane loop omits the production
server's routing, persistent storage, keep-alive, streams from suspended
guests, shared-memory threads and native continuations. Next move generation
checks and cancellation into the full DD connection and completion loop
once those dependencies can run on direct AOT. Keep HTTP policy in DD.
The private codecs consumer can archive this pin with read-only Contents
access and reuse transport.stage and transport_check.lifecycle. Linux CI
requires no codecs access. Cross-repository results are separate.

### L23. Full DD link gate

Run `GOOSEW_DAEMON=0 GOOSE_OPT=-O0 python3 integration/full_dd.py`
and repeat with -O2. The command must fail while the production server
cannot link. Use the pinned unmodified DD archive and its own
prepare-scriptw.py with its verified cb962733 compiler. Materialize
the generated source links before invoking build.py to keep imports
relative to the prepared compiler tree.

CI uses --check-blocker as a **negative control**. Require a fresh
direct Wasm module, the specific unsupported env.sql_open(i64,i64)
returning i64, and no ELF. Emit a blocked warning and reject any changed
diagnosis. Neither that control nor a successful link establishes server
runtime parity. Inspecting the memory64 module also shows SQL statement
and observer functions, native guest steps and interrupts, HTTP transfers,
crypto, encoding and POSIX process and socket bridges. The SQL handle
owns transactions and statement lifetime. A Linux file descriptor cannot
satisfy it. Keep that integration in goose-sqlite and test DD's actual
event loop against the supported read-only projection separately.

The explicit --large-host profile reserves 64 GiB of sparse memory64
address space for compiler-bearing hosts and 256 GiB for the ephemeral
x64 linker. The original optimized link exhausted a Goose allocation
region. After resolving that, the build-time wtime decoder rejected the
trusted module above ten million instructions. Limit that decoder to
sixteen million instructions for this profile only. This change does
not affect deployed guest configuration, execution fuel, user input
limits or the standard host profile.

## L24 — DD public event loop and incremental Scriptw guest

Run `python3 integration/test_event.py` in both direct profiles. Trace
the cold build and check the ELF independently as for L22. L23's pinned
compiler, prepared JS web bindings and DD's actual e2e /stream and /broken
branches run inside the test. The host compiles source at startup. The
public listener, Host lookup, parser, connection slots, deferred admission,
poll loop, fetch pump, short writes and timers come from DD. Maintain two
process lanes and one executor permit. The wtime interpreter suspends a
real guest on operations 0, 6 and 7, releases the permit and reinstalls
its continuation after the event loop replies. Require the first decoded
chunk before the 150 ms timer, no stale Content-Length, incomplete framing
on guest error, a second fetch and health reply during backpressure, TCP
reset, deadline cancellation and successful reuse. Bound pending wire data
to 64 KiB per stream. Shutdown requires zero active requests, retained input
and connections before joining the two workers.

A compiler-produced module is about 2 MiB. Reassemble only the cold
invocation, before guest execution, using up to 48 ordered 49,152-byte
pages and one invocation on the lane's existing typed queue. Check total,
lane, offsets and lengths. The single writer owns an idle lane until
submission completes. Keep the existing 64 KiB packet limit. Reject large
request records, results and stream messages instead of expanding queues.
An oversized buffered response exercises the error path. This protocol
assumes trusted host producers and a live worker throughout transfer.

The source selector removes private control, storage, WebSockets, memoization,
native guests and outbound calls. It uses a finite request count, loopback
only, a small send buffer and one source route. L24 covers identity streams.
The external codecs gate can supply an encoder at the scheduler boundary.
This is a selected server path with real interpreter continuations. Process
queues still lack native shared-thread semantics, DD native guest interruption
and the complete L23 link. No production or general server claim.

## L25 — persistent active deployment selection through L24

Required command for paired validation, in each profile

    python3 integration/test_routes.py ../goose-sqlite

Provide a read-only checkout containing the L12 SQLite pin
`dbe93e56f897e47c2c8084ce982a833032fb070b`. Its reference script
verifies the stock SQLite library, CLI and source ID independently.
For a paired runner, provide the local path as GOOSE_SQLITE and set
the GOOSE_REQUIRE_SQLITE repository variable to 1. Missing input or
revision must fail. Ordinary single-repo CI tests the missing-input
failure and announces omitted private coverage. No new token needed.

Run DD's actual schema, insertion, activation and LEFT JOIN SQL on
stock SQLite. Produce a closed DELETE-mode backup. Permit the candidate
only its disposable directory. Use the L12 snapshot reader and project
the composite join into DD's framed result for sql_decode. Exercise DD's
rt_restore_from_storage, Scriptw branch of rt_prepare_worker, synchronous
startup lane, publication into an empty runtime, public route lookup and
actual deferred fetches. Require the selected deployment even when a newer
version exists, a second public worker, a hidden private worker, a change
of active ID across restart and byte-for-byte unchanged backup. Reject
dangling and wrong-owner IDs, journal sidecars and invalid source before
binding. The harness treats any restore failure as fatal.

Supported input is deliberately narrow. Use one to four permanent workers,
UTF-8 source up to 64 KiB, no initialization I/O, no asset headers,
empty arrays for assets and modules and exactly the serialized Scriptw
configuration in active.goose. The control image is a trusted offline
snapshot up to 16 MiB. The reader scans history per active key. Production
still needs transactional statement execution, online updates and the
remaining host imports in L23. This gate exercises neither private HTTP
deployment nor a live database. Keep SQL execution in goose-sqlite.

## L26 — stock DD deployment and rollback into the direct restart path

Run both profiles with the L25 checkout and a separate verified stock
server. Only the test oracle uses native host libraries.

```sh
for opt in -O0 -O2; do
  GOOSEW_DAEMON=0 GOOSE_OPT=$opt python3 integration/test_handoff.py ../goose-sqlite /path/to/stock/out/dd_server || exit 1
done
```

The pinned Debian 13 oracle from goose-codecs C27 has SHA256
`38ab9ebcaff9c8696d4026b0a59167ed4518f2dcd498faa689808e5cb3a86179`.
Rebuild from the same DD ca6dff2 archive as L23 in an isolated directory
with the verified goosew v2026.6-2 binary in GOOSEW, GCC 14.2, pkg-config,
SQLite 3.46.1, libcurl 8.14.1, OpenSSL 3.5.7 and DD's stock compression
headers. Run `GOOSEW_DAEMON=0 DD_BUILD_NATIVE_GUEST=0 CC=gcc DD_FAST=0 ./build.sh server`.
The complete stock builder is reference() in private goose-codecs
integration/bench_transport.py at 3c8aa3b. A different build digest
fails the handoff. Keep the build in a separate directory from the
candidate and its traced compiler inputs.

Use only disposable data and loopback endpoints. Start the unmodified
stock executable with native guest loading disabled. Use the actual
private /v1/deploy endpoint to create two public versions and one
hidden worker. Run /v1/admin/rollback with the first deployment ID.
For both active versions verify public routing on the live stock server.
Through the pinned stock SQLite Online Backup API copy the control
database while DD is running and switch the **copy** to DELETE mode.
Require both history rows and the expected active ID. Grant the L25
ELF access only to the isolated directory containing this closed copy.
Check its public response body, timer stream, hidden route and unchanged
snapshot. The stock process owns all writes. Direct control requests,
live WAL, serving during publication and native guest continuation
support remain open. No external listener or persistent deployment
is involved.

Ordinary CI checks missing arguments and displays an explicit omission.
A provisioned runner sets GOOSE_REQUIRE_DD_HANDOFF=1 as a repository
variable with GOOSE_SQLITE and GOOSE_STOCK_DD local paths. That mode
requires the command to run successfully. No wider repository access
is needed than L25.

For independent streamed-response tests, reuse test_routes.install_sqlite
and test_routes.build with L24's optional codec selector. The snapshots
iterator in test_handoff yields only verified closed images inside the
stock oracle's temporary scope. Keep the codec implementation and its
stock decoders outside this repository. The ordinary Linux gate always
uses identity and only the pinned SQLite checkout.

## L27 — full SQL ABI inventory

L23 checks all 22 SQL signatures against [the TSV](integration/sql_abi.tsv)
in every fresh direct module. Use `python3 integration/sql_abi.py MODULE SRC`
to repeat against the emitted file and prepared DD source directory.
[SQL_ABI.md](SQL_ABI.md) documents the ownership and acceptance contract.
Keep L23 strict until the real host implementations link and run.

## L28 — private Scriptw image after linear memory growth

Run `python3 integration/test_snapshot.py` in both direct profiles.
C32 profiling found repeated initialization on every large turn. The JS
guest grew from 30 to 34 pages and successfully reset its globals. The
interpreter then discarded a 1,966,080 byte image solely because the
current byte length differed. DD's native RESTORE already handles growth.

For the staged streaming interpreter, allow reset only after DD's own
eligibility checks and successful dd_state(0). Require one private dense
memory32, ordinary 64 KiB pages, no atomic access, shared memory or host
view, and consistent current size, page count and store accounting. Copy
the pristine image and restore all three sizes together between turns.
The saved immutable image stays within the existing 3 MiB budget. Decline
reuse on inconsistency. Keep DD's fresh fuel, cancellation, store retirement
and exceptional-turn paths. This is a host lifecycle operation between
requests. No guest can invoke a memory shrink or restore on live frames.

Require exactly one initialization across four different 256 KiB streaming
responses followed by a buffered response. Each invocation must see the
initial JS counter and only its own request bytes. The probe poisons the
discarded tail, regrows it through the actual wtime allocator and checks
every word for zero. L24 checks timer, disconnect, short writes, deadlines
and failure. L26 and the paired codecs C32 gate check both restored versions.
Keep this extension isolated to the pinned test consumer until the upstream
store exposes a supported private reset contract.

## L29 — native DD bridge suspension and cancellation

Run `python3 integration/test_native_bridge.py`. The L16 audited host
build selects a separate entry with a fixed, independently assembled,
import-free Wasm guest. It has the exact compiler bridge tag
`dd_bridge(i32 × 7) -> i32` and export `dd_fetch(i32,i32) -> i64`.
No user-supplied object enters the private linker. Exercise the original
DD driver with wtime b7bbde58. The driver's private linker needs no C
callbacks for this closed module. The native guest performs actual Wasm
suspend instructions at operations 7 and 0, keeping the first reply on
the operand stack through the second suspension. Check all seven words,
fuel monotonicity, interleaved handles, rejection of a second invocation
while parked and rejection of RESUME without a pending yield. Pass the
negative cancellation value and abandon suspended instances through both
RESET and CLOSE. Check both executable mappings are unmapped and no other
program or shared library is launched. The test covers the driver ABI.
Its probe supplies synthetic event arguments and does no socket I/O.

### Native continuation integration plan

Keep an opaque owner per lane and one generation per admitted operation.
The owner retains the instance, stack, fuel, interrupt state and eight-word
buffer. The poll loop receives a copied, validated event record and a
generation, never guest or machine pointers. Admit at most one outstanding
suspension. Correlate both connection generation and request sequence before
sending resume status to the owner. Use DD's existing FETCH_TIMER and
FETCH_WRITE transitions. On reset, timeout or peer loss, retire the
generation, post one cancellation, then drain or drop the parked instance
before reopening the lane. The owner must handle cancellation during a
running export via epoch interruption, independently of the poll timeout.
A late completion must release its resources without touching the next
request. Join only after handles, interrupts and native code are released.

L31 below exercises a compiler-produced module through guest::OPEN with the
four real imports fd_write, proc_exit, clock_time_get and dd.bridge_read,
including bounded copies across every suspend. Bind them to a checked,
Goose-owned host callback interface, then run the L24 and C32 guest
workloads against the same queue admission and teardown tests. Require
the real dd_guest_open, dd_guest_reset, dd_guest_step, dd_guest_bytes,
dd_guest_interrupt and dd_guest_close lifetime contract before enabling
that path. L29 adds no production imports and does not demonstrate shared
threads, interruption inside a running native guest or a native DD server.

## L30 — aborted integration runner cleanup

Run `python3 integration/test_event.py` in both direct profiles. With a
slow client reading a real bulk response, abort the Python driver while
the server and both Scriptw workers are still running. Reap the group
leader, require exactly two adopted worker exits, then run the L24
suite normally. A successful server exit must leave **zero** workers for
the supervisor to collect. This distinguishes normal DD shutdown from
emergency fixture cleanup.

The Python harness scopes Linux child subreaper status to a fixture
and waits only for its own new process group. This requires Linux
PR_SET_CHILD_SUBREAPER and PR_GET_CHILD_SUBREAPER (3.4+), plus signal
and wait access to the local group. The harness is a single supervisor,
with no concurrent server launch on other threads. The prctl binding
uses Python ctypes only in the test supervisor. It adds no imports to
the candidate, whose separate traced build and ELF checks are unchanged.
The supervisor cannot recover processes already adopted by PID 1.

## L31 — native Scriptw on the original DD public poll loop

Run the following on Linux x86-64 with the L24 and L29 prerequisites.

```sh
for opt in -O0 -O2; do
  GOOSEW_DAEMON=0 GOOSE_OPT=$opt python3 integration/test_native_event.py || exit 1
done
```

The unmodified DD Scriptw compiler at the L24 pins produces a guest
from the same JS on both paths. The staged native server uses wtime
b7bbde58, the L16 trusted linker and the original guest driver. Its
private linker's trusted input limit is 16 million instructions for
the combined host. The guest keeps DD's untrusted limits. The direct
build trace requires goosew and wtime-aot, rejects C tools and inputs,
and checks the resulting static ELF. A worker can only open compiler
output with a single memory, four validated imports, no start or imported
tags, and a dd_bridge tag. Failure cannot select the interpreter.

Each worker process retains a local module and owns its store,
stack and snapshot. No peer handle, function pointer or executable
memory enters the queue. Register the four imports as numbered events
with a null callback. A call into the ordinary callback mechanism fails.
DD's script_native_call and script_host service fd_write, clock_time_get
and dd.bridge_read using the real JS console, timer and crypto.randomUUID
paths. DD catches JS exceptions, so a separate independently assembled
negative module calls proc_exit(13) via the same native dispatch and
must get a host error. It also checks an out-of-range read and write.
The driver tests verify actual executable mapping teardown separately in L29.

Each submission consumes one monotonic lane sequence. A completion must
match the unique unanswered submission. A resume must also identify the
currently parked event. The stamp includes the lane and
never wraps. The test injects stale completions, wrong predecessor
resumes and duplicates while a real stream suspends five times. DD's
deadline branch sets an aligned interrupt word per lane in the inherited
scheduler mapping. Only the poll loop writes it. Clear it before the
next submission after the previous result was acknowledged. The address
remains stable across instance replacement. The x64 guest epoch poll
must return 0x7fff0002, send HTTP 504 and then serve a fresh stream and
UUID on the same lane. The explicit probe argument raises only that
test's fuel allowance to distinguish epoch interruption from fuel
exhaustion. It leaves the deadline in force. The ordinary comparison
retains normal fuel. The test also repeats L24 socket and L30 abort checks.

For the comparison, each side serves 86 requests. Discard one warm-up
round and retain 20 rounds of two 256 KiB streams and two small fetches.
One client holds a 2 KiB receive window after its first byte. Require
the other fetch to finish before draining. Reset the second bulk request
and fetch again immediately. Verify every byte, cancellations, normal
joins, one open and close per native lane, and bounded socket remainder.

Local sample on two shared CPUs, p95 milliseconds, native / interpreted.

| Profile | Small request during hold | Small request after reset | Bulk including hold |
|---|---:|---:|---:|
| -O0 | 9.55 / 343.34 | 0.84 / 32.95 | 17.05 / 571.70 |
| -O2 | 12.10 / 340.27 | 10.80 / 34.58 | 18.85 / 552.20 |

These short, sequential runs have different runtime pins. They measure
the entire staged path, with a single permit and identity responses.
The native lane remains a process and owns its stack while parked.
Production still needs the same dispatch lifetime under shared scheduling,
interruption on disconnect during CPU work, live storage and the full
HTTP/control path. L27's SQL gate remains unchanged.

## L32 — paired native consumer builds

The [native build audit](integration/native_audit.py) is shared by L16,
L29, L31 and the optional compressed guest suite. A trusted test can
supply an event_stage callable with event=True. It receives the pinned
test_event module and a disposable DD tree with TCP installed. It must
return that tree's event_server.goose. Its selector must request the
native Scriptw path, with the same guest driver and process scheduler
as L31. The private linker also stages the Goose codecs directory and
DD encoding module when that selector supplies them. Never pass an
untrusted tree or callback to this build helper.

Run the C36 native suite from goose-codecs with this private checkout.
Require the real two Scriptw and two encoder workers to complete C29,
the C35 parked-writer and timer rendezvous, resets and concurrent expiry.
The single-repository Linux CI runs the common linker, supervisor, native
guest and identity workloads. It has no access to private codec sources.
The paired gate belongs to goose-codecs. This selector adds no SQL
bindings, consumer defaults or permanent compiler artifacts.

## L33 — native Scriptw on restored DD routes

Run `GOOSEW_DAEMON=0 GOOSE_OPT=-O2 python3 integration/test_native_routes.py ../goose-sqlite`
and repeat at -O0. The L25 private input and required CI switch
`GOOSE_REQUIRE_SQLITE=1` apply. L32 now selects the same DD restore code
for the native driver. DD's synchronous validation queue uses slot 8 with
its own command and acknowledgement sequence and no network interrupt
word. Startup I/O remains forbidden. The listener is opened only after
every restored guest passes validation. Both public versions, the second
route, hidden and missing names, stream bytes, corrupt associations,
journal rejection, invalid JS and unchanged backups share L25 assertions.
This selects an immutable snapshot. Live SQL bindings and editing the
deployment set while workers are running remain outside this gate.

## L34 — CPU interruption on connection reset

L31 now polls running Scriptw sockets with an empty event mask. Linux
reports errors and hangups while preserving half-close and pipelined
input. A cancellation belongs to one lane, command sequence and DD
descriptor generation. Retain the job through its terminal reply and
send cancellation on a racing suspension. Discard its response and
release any encoder reservation. Low stamp bits distinguish the lane
even at identical sequence numbers. The probe injects wrong-generation
cancellations, cross-lane results, late results, stale resumes and duplicates.

Run `GOOSE_OPT=-O2 GOOSEW_DAEMON=0 python3 integration/test_native_event.py`
and repeat at -O0. Wait for the console import inside an infinite JS
loop, serve a health probe, reset with SO_LINGER, require the epoch trap
within five seconds against a 20-second deadline, then check the next
response after SHUT_WR. Repeat twenty times. Sample both workers during
the resets and across 1,280 subsequent calls including DD's 1,024-turn
retirement boundary. Require stable PIDs, descriptors and executable
mapping counts, at most two mappings of drift and an 8 MiB resident
range per worker after warmup. Linux procfs including smaps_rollup is
required. The harness rejects abandoned workers. These are bounded
observations, not a proof for arbitrary lifetimes. A clean FIN alone
cannot identify an abandoned request. Its deadline still applies.

## L35 — one native template per immutable route

The C37 paired profile on Linux 71cf57c showed native worker open taking
240–451 ms versus about 0.4–1.2 ms for guest initialization on three
fresh restarts. Recompiling the validated module in every process
dominated first-request cost. L31 and L33 now compile the template in
DD's preparation step and keep it until after the last worker join.
The inherited table holds at most eight validated keys, tags and local
template handles. It relies on the x64 Linux process backend's
copy-on-write clone, with the same address space layout. The child uses
DD's peer OPEN to retain a local module and creates its own store,
snapshot, deadline and continuation state. Every queue submission checks
for zero module bytes and a null native handle. The interpreted control
retains bounded cold module framing. Both use the same size limits.

Validate each startup guest in a fresh synchronous worker so its view
includes that route. Join before adding another route. Reject oversized
sets and unknown keys. Never evict a published template behind a live
worker. L33 selects multiple keys and both versions across restarts.
L34 verifies that execution, cancellation and bounded reuse survive
that change. This is specific to immutable deployments. A live update
needs a new, independently validated worker generation and a drain of
the old one. Moving handles through command packets would couple the
queue to mutable address-space lifetime and is deliberately excluded.

## L36 — read-only DD statement owner

[Memory64 SQL ownership and test command](SQL_ABI.md#l36--opt-in-same-memory-read-owner).
`GOOSE_REQUIRE_SQLITE=1` now also requires L36. The private checkout
must contain both L25 and L36 pins. This is the synchronous DD statement
contract with the real Goose SQLite provider, independent of L33's
immutable backup loader. L36 includes the serialized observer reference
from 2bb7bbe and tests Memory pin transitions. Writes and checkpoint
authorization stay disabled.

## L37 — full-server read-owner link diagnostic

[Staged full DD link after the read bindings](SQL_ABI.md#l37--remaining-full-server-imports).
Run both profiles. Required paired CI requires all 22 SQL bindings
and memory64 lowering and reports the expected blocked link. A release run omits
`--check-blocker` and fails closed.

## L38 — live replacement and rollback on one DD listener

Run the paired control oracle and candidate locally. Use the L26 pinned
stock executable and the L25 SQLite source pin, with no other checkout
changes. Required CI mode is `GOOSE_REQUIRE_DD_HANDOFF=1`. The default
reports missing private inputs. The executable, ELF and compiler audit
are the L32 native build. Only the control oracle uses stock SQLite.

```sh
export GOOSEW_DAEMON=0
for opt in -O0 -O2; do
    GOOSE_OPT=$opt python3 integration/test_generation.py ../goose-sqlite /path/to/stock/dd_server
done
```

The actual stock DD control API commits deployments and rollbacks in
a disposable data directory. Publish a consistent backup by rename in
the native server's private directory. Do not copy SHM or sample a live
database file. Replacing this input alone never changes serving routes.
The staged consumer keeps DD's public poll loop, parser, routing, restore,
compiler, validation, executor and native driver. Each generation forks
from the same single-threaded supervisor before initializing its queues.
Compile each immutable template once per generation. Only that generation's
processes share it through copy-on-write. Never send a native pointer to
another process. A shared listener replaces proxies or alternate ports.

The opt-in host control descriptor is an inherited Unix seqpacket socket.
Send one ASCII opcode and the current little-endian u64 staging serial.
Start at zero. S consumes a serial before forking. R waits for validation,
X aborts, A activates, J waits for prior retirement and Q shuts down.
Reject stale serials, duplicate activation and malformed packets. The
supervisor admits at most two generations. The replacement must initialize
its pool before the old loop acknowledges an accept pause. Only then can
the new loop accept. On failed arm, keep the old loop. On failed go,
resume the paused loop. D initiates bounded drain on the private peer.
Existing connections stay with the old loop. The drain limit shortens
outstanding guest deadlines and closes idle sockets. A forced reap fails
the clean-shutdown test. Validation, guest and codec children close their
copies of both management and listener descriptors.

Test six alternating real deploy/rollback transitions. Check request
bytes across the switch, validation errors, truncated backups, a stale
activation, a killed staged process, repeated prepared aborts, child
reaping, listener ownership and stable descriptor and mapping counts.
A separate infinite guest already sending a response must trap via epoch
at the 600 ms drain deadline and leave an incomplete body. The current
route must remain available. Three alternating fresh starts per side use
identical backup bytes and the same public GET /healthz as readiness.
Measure through the first decoded chunk and repeat warm. Stock readiness
retries connection failures at 1 ms. Keep these process restart timings
separate from deployment, backup and compilation of the host executable.

**Limits.** Control persistence is an external fixture. The candidate
does not implement DD's authenticated private listener, transaction
publication, crash recovery after the final handoff or a complete SQL
owner. Rollback compiles a fresh generation. Only the previously scoped
Scriptw routes are supported. Live writes, Memory pins, full runtime
parity, native shared-thread scheduling and additional architectures
remain release gates. Next connect validated native generation activation
to durable committed deployment IDs and replay on restart.

Local three-start identity sample in ms. The median of sums is computed
per trial. The JS guest emits a delayed tail after the timed prefix.

| Profile | Side | Public health | Cold prefix | Launch through prefix | Warm prefix |
|---|---|---:|---:|---:|---:|
| -O0 | Native | 445.13 | 11.63 | 456.17 | 0.52 |
| -O0 | Stock | 420.61 | 230.04 | 669.94 | 11.79 |
| -O2 | Native | 324.26 | 13.84 | 337.80 | 0.54 |
| -O2 | Stock | 413.19 | 261.93 | 801.16 | 13.24 |

This small x64 sample uses a warm filesystem cache. Stock runs the full
server. It cannot establish an SLA or full-server performance parity.

## L39 — DD worker completions

Use the real DD notification declarations and replace their bodies only
in the disposable checkout. The raw ABI is `env.dd_notify() -> ()` and
`env.dd_completion_fd() -> i64`. The latter returns a raw pollable fd.
The Linux implementation reuses the runner's nonblocking CLOEXEC eventfd
and its EINTR handling. Initialization belongs to one event-loop owner,
before any asynchronous publishers fork. Child processes inherit the
same kernel counter. Each live deployment generation gets its own
counter. The supervisor owns none.

1. Publish the complete queue record before signaling. A saturated counter
   is already readable. Queue capacity errors still belong to the producer.
2. Drain once before scanning **all** queues. Treat the counter as a hint.
   A later write stays readable. A late signal may find an empty queue.
3. Stop admission, drain or cancel work and join producers before shutdown.
   Closing invalidates the local owner before the syscall. Never retry a
   failed close. Fresh owners cannot inherit pending notifications.

Run twice with `GOOSEW_DAEMON=0` and `GOOSE_OPT=-O0` or `-O2`.

* `python3 integration/test_completion.py` uses barriers to put 96 queue
  records on both sides of the poll boundary. Trace exactly 32 EAGAIN
  writes at UINT64_MAX−1. Cancel and reap eight senders with unread
  results. Check stale signaling, descriptor recycling and 32 reopens.
* `python3 integration/test_scheduler.py` covers 288 Scriptw replies,
  deadlines, traps, worker loss and joins. The transport, interpreted
  event and native event tests share this binding. L38 requires live
  handoff, generation retirement and actual guest interruption.
* L37 rejects residual notification imports in the full server. With
  the 22 SQL providers, L39 first reached
  `env.gs_mul_add(f64, f64, f64) -> f64`. L41 supplies both widths.
  Full runtime, SQL semantics and launch remain unverified.

This assumes one poll owner per process. A producer killed between enqueue
and signal requires separate worker-death supervision. An eventfd cannot
make those two operations atomic. The current process pools fail closed
on observed worker loss. Shared-thread lifetime and crash recovery across
durable activation remain separate requirements.

## L40 — DD control database publication and recovery gate

Run with the L26 stock binary and L36 checkout at SQLite
2bb7bbe4db518ec5ca0e2b5360866fad23d6e736. Use both optimization profiles.

```sh
GOOSEW_DAEMON=0 GOOSE_OPT=-O2 python3 integration/test_control_owner.py \
  ../goose-sqlite /path/to/stock/dd_server
```

This positive test replaces the earlier control SQL rejection diagnostic.
Paired CI runs L40 with `GOOSE_REQUIRE_DD_HANDOFF=1`. Ordinary hosted CI
verifies missing-input rejection and reports the unavailable private gate.

Test both a stock-provisioned control.db and an empty preopened directory.
Use Goose start-save for first creation and init after each stock last close.
Require WAL mode, synchronous FULL and foreign keys. No stock priming write.
Only in the disposable deployment and interrupted-reset branches grant
write and checkpoint access. Keep general registration read-only.

Use the original DD storage calls on the direct Goose SQL owner. Compare
nine-column restore frames byte for byte with independently encoded
stock results. Verify detail JSON, history, active IDs, schema, indexes,
tokens and integrity. Reject duplicate IDs and rollback to another worker
without changing the database or WAL. Keep a reader pinned across save,
require a busy checkpoint, then verify the new revision after release.
Kill a checkpoint at half48. Require intact committed rows on fresh open,
a successful truncate and a stock server restart serving the new program.
Roll back through Goose, truncate and restart stock again. No success is
inferred for arbitrary database creation, device power loss, concurrent
application writers, a general SQL engine or the full linked server.
See [the SQLite handoff](SQL_ABI.md#control-database-handoff).

## L41 — correctly rounded multiply-add

Bind only env.gs_mul_add(f64,f64,f64) → f64 and env.gs_mul_addf(f32,f32,f32)
→ f32 in the trusted Linux x86-64 memory64 linker. The support module
uses only integer operations on raw operand bits. The ABI does not
require FMA3, AVX or particular CPU floating-point settings. Other
architectures remain unverified.

The exact product is at most 106 bits. Align both magnitudes to the
smaller of the product quantum and the least subnormal quantum. The
largest exponent gap plus mantissa is 3172 bits for binary64. Two fixed
100-word arrays cover either orientation and addition carry. Subtract
before rounding on cancellation. Round once, nearest with ties to even,
including the subnormal boundary and overflow. Exact cancellation gives
positive zero, two negative zeros give negative zero, and negative
underflow preserves sign. Invalid operations and NaN inputs yield the
positive canonical quiet NaN. No floating-point exception flags,
alternate rounding modes or NaN payload propagation are exposed.

Run `GOOSEW_DAEMON=0 GOOSE_OPT=-O2 python3 tests/test_fma.py` and repeat
at -O0. Generate deterministic raw triples and compare with GNU libm
fma and fmaf in the Python oracle only (glibc 2.41 locally, 2.39 on
Ubuntu 24.04). Cover both signs, infinities, quiet and signaling NaNs,
subnormals, tie directions, overflow rescue, cancellation, random bit
patterns and known single-rounding witnesses. Compare every output bit
after canonicalizing only the reference NaNs. Reject a mismatched
integer declaration. Require the direct imports in Wasm and the standard
build and ELF audits. On this x64 host the 51,966 pairs took 81 ms at
-O0 and 69 ms at -O2 including pipes and launch. Traced cold builds
took 3.99 and 4.54 seconds respectively. These are single-run observations.

L37 now reaches the DD guest interrupt import. Complete the lane lifetime
and generation contract before binding the other guest operations.

## L42 — executor interruption and CPU selection

The trusted linker accepts exactly env.dd_guest_interrupt(i64,i64) → ()
and env.posix_pin_cpu(i64) → i64. Use both profiles and disable the
goosew daemon. The original L37 control checks the four L41/L42
signatures in the prepared full server. The executable probes below
exercise each implementation before the corresponding release gate.

* `python3 integration/test_native_event.py` uses the actual DD deadline,
  disconnect and resume paths. The event loop validates the request
  generation before issuing an interrupt. The runner atomically writes
  0x7fff0002 for any nonzero expiration and clears on zero. Reject stale
  requests in the event loop. Ignore lane numbers outside 0–7 as DD does.
  Check all eight words for isolation, observe a live CPU-bound guest trap
  on deadline and reset and require successful reuse. Only the private
  guest linker exposes an address to the native reset operation.
* `python3 integration/test_pin.py` uses DD's actual script_core affinity
  call in a spawned worker. Compare the child and parent against kernel
  affinity masks, including a non-contiguous pair when available and an
  unavailable ordinal. The syscall operates on the calling Linux task
  only. Follow DD's 1024-bit cpu_set_t bound. Return -1 for unavailable
  CPUs or denied syscalls without substituting another processor.

Each generation owns one scheduler mapping. The first 1024 bytes track
workers, then eight aligned interrupt slots occupy separate cache lines.
Worker startup inherits the mapping. Reuse is authorized only after a
matched result. These operations do not confer ownership of native guest
handles. The L37 baseline without the private guest driver first requires
`env.dd_guest_reset(i64,i64,i64,i64) -> i64`. OPEN, RESET, CLOSE,
BYTES and STEP need the same authenticated executor-local owner. A raw
pointer created after a fork in another worker cannot satisfy that ABI.
The L31 path already executes those operations inside the scoped native
driver. Full DD, HTTP, crypto, encoding, process and persistence
integration remain separate gates.

## L43 — committed DD routes in the native event loop

Run `GOOSEW_DAEMON=0 GOOSE_OPT=-O2 python3 integration/test_persistent.py ../goose-sqlite /path/to/stock/dd_server`
and repeat at -O0. Required paired CI uses GOOSE_REQUIRE_DD_HANDOFF=1.
Both the serialized L40 owner and the L31 native public host are audited
direct Wasm and static native builds. Keep the two private address spaces
separate. The controller forwards the actual nine-column DD restore result
unchanged. It independently checks it against stock before forwarding.
The server runs in an empty directory and cannot read a backup file.

For this selector, S carries the L38 header and a little-endian u32
deployment ID length, 1–128 bytes of expected ID and the frame. Bound
the entire seqpacket to 65,536 bytes and read one extra byte to reject
truncation. Validate serial, size, row count, column count, field types,
lengths, exact end of message, deployment ID, name and configuration
before the original SQL decoder. Only one permanent public Scriptw route
with no assets, modules, headers or bindings is admitted. The payload
belongs to the receiving generation. No database handles cross the fork.
All other management commands stay nine bytes. Require old-route
availability after stale, oversized, truncated, trailing, corrupt-length
and wrong-ID inputs. L38's original backup contract remains independent.

Check the initial route, Goose replacement and rollback with an existing
socket crossing each switch. Verify fresh native supervisors after an
interrupted checkpoint before truncation, after stock restart and after
rollback. Check every retired child, worker count and listener ownership.
Use the stock executable to verify both recovered versions independently.

This is a composed test. A trusted Python controller serializes operations
and passes private packets. Goose creates the bounded control catalog,
WAL and first deployment under L45. Concurrent writers, arbitrary routes, externally
authenticated control, production crash reconciliation and full DD launch
are outside this result. The strict L37 gate still fails on guest reset.

## L44 — DD standalone process shutdown

Run `GOOSEW_DAEMON=0 GOOSE_OPT=-O2 python3 integration/test_shutdown.py`
and repeat with -O0. On x64 Linux the staged server platform uses
wtime's nonblocking, close-on-exec wt_shutdown_fd. Ignore SIGPIPE
explicitly with the runner's rt_sigaction syscall. This avoids requiring
CLI root access. Call process::install_signals once before spawning.
The supervisor owns the signal mask for its remaining lifetime. Never
consume the signalfd record. Its persistent readability both answers
process::interrupted and wakes the poll containing the DD completion
counter and listener. The private watch does not shift DD poll slots.
The owner and descendants release references on exit. Direct termination
targets the owner. Workers inherit the blocked mask and must be joined
or explicitly canceled. This is unsuitable for embedding or for returning
control to another signal owner.

Test repeated installation, an ignored SIGPIPE, pending SIGINT and
SIGTERM before wait, two consecutive infinite waits and exit code 37.
Verify flags and mask via procfs. Then run the actual native DD public
loop with its original checks surrounding wait. Serve a guest, confirm
a quiescent connection pool and two live children and observe the blocking
SYS_poll via /proc/PID/syscall before signaling the leader. Require guest
close, clean joins and exit before the idle timeout. Both local profiles
passed, with 8–11 ms from signal to observed exit. This checks idle stop.
Active drain, file identity, non-loopback networking and full service
startup remain separate. L37 now stages these same process, loopback TCP
and completion bindings and rejects residual server POSIX imports except
the separately verified CPU binding.

## L45 — first deployment from an empty directory

L36, L37, L40 and L43 now use the reviewed SQLite 2bb7bbe pin. Reuse
their commands and paired CI requirements. Account for all eight grants
and remove them all from the general read owner. Only the disposable
control gate retains init and start-save, scoped to control.db. L40
checks both existing and fresh catalogs. L43 starts with an empty data
directory. Require the first deployment and nonempty WAL before the
first independent SQLite connection. Rebuild sidecars with init after
stock exits. Continue the same reader contention, cut, restart, rollback
and native route tests. The provider owns provisioning and recovery.
This gate does not create cache or shard catalogs or exercise power loss.

## L46 — native guest ownership, dirty tails and request isolation

Use L31's `python3 integration/test_native_event.py` under both profiles.
The staged DD public loop uses integration/guest_owner.goose for all
open, reset, read, write, step and close operations. Keep eight cached
templates, eight serving slots and one validation slot at most. Use a
monotonic positive local ID. Reject unknown IDs, template execution,
pre-reset accesses, lane changes and out-of-turn resumes. Retain a
template's immutable module when opening a child. Closing the template
must leave existing instances usable. Bind the generation's epoch word
on each reset and keep the synchronous validation lane uninterruptible.
Only code in the trusted owner may dereference driver addresses.

The ABI probe generates a module with one initial page and a four-page
ceiling. Dirty three grown pages across 16 growth cycles. Check starts,
ends, 4 KiB boundaries and the midpoint. After restore require the old
size, the original last byte and zeros on regrowth. Reset while dirty,
verify the old snapshot is gone, enforce a one-page ceiling, then reset
with a higher ceiling. Check sibling isolation, a stale ID after slot reuse
and closure after a suspended exit. L31 retains the cancellation and
stale message probes and comparison with the interpreter.

Separately run compiler-generated Scriptw through the public socket.
Alternate eight pairs of dirty and clean requests using global object
mutation and a 2 MiB array. Both profiles passed in the interpreter and
native path. Require one native instance, 16 successful snapshot restores
between its open and close and no canceled requests. The 16 restore
events exclude the probe's own restores before opening the request lane.

These IDs are private to one executor. The L31 worker receives a module
key and resolves an inherited template. DD's full script_load instead
hands a newly created native handle to another worker, which may already
have forked. L37 cannot register this owner as a global pointer resolver.
The next gate must bind acquisition in the destination executor, including
cache eviction, late cold loads and overlapping core lanes. L48 covers immutable generations only and retains L37 as the negative control.

## L47 — multiplexed native turns on the DD core inbox

Run `python3 integration/test_core_owner.py` under both profiles. Use
the L43 paths with `python3 integration/test_persistent.py --core`
for the private persistence gate. GOOSE_REQUIRE_DD_HANDOFF=1 requires
both the original and multiplexed versions. Test only a Linux x64
generation with immutable compiled modules before fork. The serving
executor resolves each new key after dequeue. The event loop never
enqueues an address or store ID. Its sync validator stays separate.

Select the pinned script_core, native_turn, core_send, core_receive,
suspension and resumption functions. Two public lanes share one inbox
and one process. A lane retains its own instance, epoch and outstanding
turn. A valid yield returns the executor permit. A resume has to match
the parked stamp. Reject an eviction with an old stamp or during a
suspension. Release the old instance before opening another key on that
lane. On generation exit close remaining instances, join and retire
templates. No worker may retain the management or listener socket.

Hold a real eight-chunk HTTP response while the other lane alternates
two compiled programs for 40 requests. Require one worker, 41 opens and
41 closes, exactly 39 rejected stale evictions and the original body
through the final byte. Bound descriptor, executable mapping, total
mapping and RSS drift as in L31. Repeat L46 isolation, interruption,
20 CPU resets, 1280 follow-up requests, stale messages and mixed traffic.
Both profiles passed, including all six L43 restore phases with one
worker. The -O2 mixed run observed 24.48 ms held-client p95 and 17.62 ms
after reset under concurrent builds. Keep performance separate from
functional success. The original two-process path remains available.

The selector admits HTTP, timer and stream operations. Storage borrows,
mutable cache fills after fork, worker loss during a borrowed transaction
and the full admin path remain unverified. Replacing a generation is
currently the only supported way to install new code on these cores.
The release diagnostic stays fail-closed until full DD can guarantee
the same ownership contract for a previously unseen deployment.

## L48 — registered Scriptw lifecycle and strict native server link

Use the L45 SQLite pin with the private native driver. Run once per
profile with GOOSEW_DAEMON=0 and GOOSE_OPT=-O0 or -O2 on Linux x86-64.

```sh
python3 integration/full_dd_native.py --check-blocker ../goose-sqlite
python3 integration/full_dd_native.py ../goose-sqlite ../goose-codecs
```

The first invocation requires a successful registered guest probe and
the exact negative full-server diagnostic. GOOSE_REQUIRE_SQLITE=1
includes it in the paired matrix. The second is the strict gate and
**must currently exit 1**. Do not enable release on a change in imports
or a newly emitted ELF. Require a real serve, publication and recovery
test first. Keep L37 as the baseline without this private linker.

* Build a fresh archive of the actual DD server and a separate executable
  using the same Scriptw host, compiler, SQL registration and Linux bindings.
  Check both memory64 modules and all 22 SQL providers. Trace compilation
  and audit the probe ELF separately. Reject missing external functions
  before the private linker can emit a trap in their place.
* Use immutable modules and the L46 owner. Synchronous validation must
  complete and join before another template is installed. Dispatch both
  modules through the actual submitter into one shared core, resolving a
  local instance after dequeue. Alternate the two lanes and switch module
  every four calls. Require 32 parsed responses, no shared JS mutations,
  no dirty tail in a 2 MiB allocation, denial of late compilation, empty
  template and handle tables, joined children and completion shutdown.
  Keep L46's explicit memory regrowth and L47's suspended eviction,
  interruption and stale-message tests as separate requirements.
* The process selector removes DD's local observer cache. Issuing the
  normal scheduler operation avoids borrowing a connection after fork.
  A diagnostic build measured a 1,561,007-byte validation capture with
  the SQL registry reachable and 1,155 bytes after removing that path.
  Keep the 256 KiB startup and 64 KiB queue caps. The original L48 probe verified
  registration and guest execution, not SQL traffic through worker queues.
  Shared transactions, hot module admission after fork and cache and shard
  provisioning still require dedicated consumer tests.

Both profiles completed the probe. Local cold builds of both programs
and the private linker, excluding SQL registration and archive staging,
took 23.2 s and 47.9 s respectively under concurrent load. No server ELF
was produced. The following imports remain. Arguments are all i64.
Exact Wasm and linker signatures are checked in full_dd_native.py.

| Group | Returns i64 | Returns i32 | No result |
|---|---|---|---|
| HTTP | http_perform(11), http_size(1), http_authority(4) | | http_take(3), http_cancel_set(2), http_close(0) |
| Crypto | | evp_digest(5), evp_hmac(7), evp_gcm(12), evp_pbkdf2(8), evp_hkdf(9) | |
| Encoding | dd_encoder_new(1), dd_encoder_write(6) | | dd_encoder_drop(1) |

Implement these via typed owner interfaces. HTTP cancellation and
encoder teardown must reach the process that owns the in-flight state.
Never send an in-process library pointer to a previously forked worker.

## L49 — suspended KV reads and deadline isolation

The L48 command now also compiles a third real guest with a KV binding.
The pinned stock SQLite 3.46.1 process creates an isolated shard from
DD's schema and holds the WAL open. It seeds three distractor rows
and one matching blob. Open the shard in the Goose owner only after the
worker forks. Use DD's exact scheduler SELECT, kv_params and dd_db_query.
The fixture drives the submit and completion edges of the scheduler
directly. It does not run DD's batch dispatcher or assign production
binding permissions.

1. Require a real Scriptw lookup for KV and hello. Check the SQL frame,
   resume the warm lane, parse the HTTP response and verify the value.
2. Wait for a second get to suspend. Let its own absolute deadline pass.
   Require the exact resource-limit error after a cancellation reply.
3. Reuse the lane. After suspension and before lookup, commit a change
   from the independent writer. Require the observer version to advance,
   a new read and a response containing the new value. The worker must
   see no observer ID or version and report no local reads or point hits.
4. Reject the stale observer after close. Join, checkpoint to an empty
   WAL and verify stock integrity. Require zero orphaned children.

Both direct profiles passed with SQLite 2bb7bbe. Include this in the
required private L48 job. The 14 full-server imports remain blocked.
Next test cancellation with Memory read grants and real batched
dispatch before allowing transaction ownership across executors.

## L50 — SQLite registration pin

Use b7a3c7bb77750ef1b9fb60545cf27a4fcdf778b9 for current builds
including L48 and L49. Historical runs identify their own pins.
Repeat test_sql_owner.py and test_control_owner.py as above. Both
profiles passed observer contention and release, typed WAL reads,
fresh and existing control publication, interrupted checkpoint,
rollback and stock restart. Review the new startup grants separately
as described in SQL_ABI.md. Full server writes remain disabled.

## L51 — register the DD encoder owner

In the L48 environment with GOOSEW_DAEMON=0, repeat for GOOSE_OPT=-O0
and -O2 with read-only private Git histories. GOOSE_REQUIRE_NATIVE_DD=1
requires GOOSE_SQLITE and GOOSE_CODECS paths in CI. No token is provided.
The default workflow checks missing inputs and reports the paired skip.

```sh
python3 integration/full_dd_native.py --check-blocker ../goose-sqlite ../goose-codecs
python3 integration/full_dd_native.py ../goose-sqlite ../goose-codecs
```

Stage L50 and goose-codecs eebb064cd85299176fb1c410e9edee93063731c3.
Check [all 14 provider contracts](HOST_ABI.md). The first command requires
the precise 11 remaining imports, absence of a full ELF, a no-C build
trace and an audited static probe ELF. Without codecs the negative control
still requires all 14. The second command fails on any missing provider.
Full DD cannot launch. Do not treat a green negative control as release.

Both profiles exercised a real registered core and encoder workers sharing
the completion descriptor. Feed 81,920 bytes through fragmented input,
decode the sync-flushed body before the trailer, require gzip EOF only
after finish, verify chunk termination and join every child. Combined
host and probe cold builds took 19.3 and 39.6 s locally excluding SQL
preparation. Optimized full host validation exceeded the 10M work
default. Only the temporary DD build linker gets 16M checks matching
its 16M instruction ceiling. All validation still runs. Guest engines
and upstream sources are unchanged.

## L52 — stamped SQL batches and Memory cancellation

Run both L51 commands. The guest-only control also exercises this probe.
Use the same pins and read-only owner. See SQL_ABI.md for the narrowly
staged registry layout. No queue or startup cap changes.

* Spawn a single shard-zero owner after starting the native core. Select
  the execution body directly from DD sql_worker. Use real SqlJob,
  SqlDone, sql_batch_add, db_batch, sql_batch_next and Memory operations.
  Reject write, nonzero handle and oversized submissions. Limit each
  direction to eight messages and each data field to 49,152 bytes.
* Resume an actual suspended KV guest with the hit from a hit/miss
  pair. Require no partial output on malformed second framing. Leave
  another batch queued across an expired deadline. Reuse the lane,
  update the WAL from stock, discard the obsolete delivery and verify
  the post-commit value. Keep the registry and observer process-local.
* Alternate 16 Memory point pins and optimistic update snapshots at
  version 42. Deny a competing read, each wrong ticket field and
  duplicate release. Exercise real DD abort and pending-before-unpin
  ordering, then cancel two more jobs before consuming their snapshots.
  Distinguish abort acknowledgements from earlier data. Require owner
  close, stale observer failure, zero surviving children, unchanged
  stock Memory rows, WAL truncate and stock integrity.
* Both direct profiles passed locally. The snapshot lease is optimistic.
  No SQL write transaction is held during a callback. This tests the
  Memory job protocol separately from the native KV guest. The full
  scheduler still needs a per-shard, multi-request dispatcher, response
  demultiplexing, cancellation on connection loss and crash reconciliation.
  L51's 11 unresolved imports remain. No full server ELF was emitted.

## L53 — interrupt a compiled DD Memory callback

Both direct profiles passed this extension to the L51 probe with the
same package pins. Compile two additional native Scriptw modules with
the real Memory binding bit and DD's structured value runtime.

1. On lane zero call atomic, get count at version 42, queue a put of
   count + 1 and suspend at the commit operation. Parse the actual
   guest bytes independently in Python. Require a single v1 put of 43,
   empty actions, empty outbox and no idempotency key or result.
2. Expire the request before dispatching the commit. Retire the
   optimistic update using DD's abort command and require an exact
   Scriptw deadline failure. Do not fabricate a commit response.
3. Reuse the same lane for a second guest's read of the same entity.
   Require the ordered SCRIPTW_RELEASE_READ, release its owner pin
   and parse a 200 response containing 42. Check the original count,
   version and second row through stock SQLite after shutdown.

This proves callback cancellation before SQL commit in the registered
probe. The harness supplies dispatch and the deadline. Full DD socket
disconnect, committed writes and lost post-sync acknowledgements still
need scheduler and SQLite integration. Keep the 11-import gate closed.

## L54 — compose the managed HTTPS and lazy SQLite providers

Use Linux x86-64 and the L51 environment in both direct profiles.
Provide read-only Git checkouts containing goose-sqlite
be91cf3024bd939b2ec0f6875dba04e0908603d7, the L51 encoder pin and
goose-https f9ab9f535a07d5db67a6a62ceaa2c7eb476a925d. The latter
stages D28's pinned Goose dependencies with git and patch. CI requires
GOOSE_REQUIRE_DD_HTTPS=1 with GOOSE_SQLITE, GOOSE_CODECS and GOOSE_HTTPS
to exercise the paired negative test. No credentials are installed.

```sh
python3 integration/full_dd_native.py --check-blocker ../goose-sqlite ../goose-codecs --https ../goose-https
python3 integration/full_dd_native.py ../goose-sqlite ../goose-codecs --https ../goose-https
```

The first command requires exactly five unresolved WebCrypto functions,
no server ELF, audited compiler trace and the executable registered
L53 probe. The strict command still exits 1. Omitting HTTPS retains the
11-import control. D28's managed transport is unarmed in this server.
No general network access, trust anchor or permissive fallback is added.

The SQLite pin supersedes L52's local registry rewrite. Allocate each set
of connection, write and projection slots on demand in SQLite itself.
Both profiles passed L36 and L40 including independent stock restart,
and the combined link diagnostic with 32 replies, KV batching, Memory
cancellation and incremental gzip. See HOST_ABI.md for the remaining
provider boundary.

## L55 — disconnect and uncertain commit across DD shards

Use goose-sqlite 0febbd826e4d1073704b38f09e74f9db339af36f and
goose-https a8d46e9d831c6124d798c6377eb02ffaaefc8994 in place of
the L54 revisions. Keep the L51 codec. Run both L54 commands and the
following on Linux x86-64 with strace, pidfd support and readable child
descriptors in procfs. Set GOOSEW_DAEMON=0 and repeat with GOOSE_OPT=-O0
and -O2. GOOSE_REQUIRE_DD_HTTPS=1 requires both paired probes in CI.

```sh
python3 integration/full_dd_native.py --check-blocker ../goose-sqlite ../goose-codecs --https ../goose-https --sockets
```

Require the same five missing imports on the full server. Separately
audit the staged probe's compile trace and static ELF. Only this
disposable entry receives write authority. It drives DD's HTTP parser,
compiled Scriptw fetches, waiter ordering, KV batching, SQL dispatch,
point read and encoder queues through a bounded test poll loop.
The fixed GETs and replies fit 4096 bytes each. Two barriers expose
precommit and durable-before-delivery states. Only socket events trigger
peer cancellation. The controller never sends a cancellation command.

| integration/test_shard_sockets.py | Required evidence |
| --- | --- |
| normal | Distinct SQL owners hold simultaneous KV and Memory work. Seven workers have no socket copies. A request-side FIN preserves the reply. Stock zlib sees the full response at sync flush and EOF only after finish. |
| before, after | Actual TCP resets on one batched writer and the pinned Memory read suppress delivery on either side of publication. The surviving write succeeds, floor advances 100 to 102 exactly once, and the Memory lease becomes reusable. Evict the cancelled continuation before lane reuse. |
| lost, lost-point, lost-after | Kill the selected SQL child by pidfd while work is outstanding. Retire the process group with zero surviving children and no acknowledgement. Recover prior or published state according to the kill barrier. |
| readback | Reject stale generation and duplicate finish. During same-process reuse inject two obsolete completions ahead of a new read. Reconcile again after process restart with a byte-identical WAL, independent stock snapshots, checkpoint and integrity checks on all four files. |
| dd_dispatch.check | Repeat the pinned provider's five KV schedules with the same ELF, including rollback and contention. |

This covers a Memory point read concurrent with a KV transaction.
L53 covers precommit callback cancellation separately. SQLite owns grouped
mutation persistence. No cross-shard atomicity, durable external intent
journal, arbitrary pipelining, mid-send reset handling or unmodified server
launch is implied. The test supervisor retains known prior and proposed
revisions across restarts. A service must preserve this evidence across
owner loss and quarantine unreadable or divergent outcomes.

## L56 — grouped Memory mutation delivery after client resets

Repeat L55's `--sockets` command and L54's strict check in both profiles.
Use the same SQL and HTTPS histories and upgrade the encoder owner to
goose-codecs 95ad733dc568297299f85fda188fe53e69a72ba6. Keep
GOOSE_REQUIRE_DD_HTTPS=1 for required mode. The socket test must now
also print seven `PASS Memory dispatcher` lines.

The same audited static probe executes the five-command group on DD's
four SQL process workers. SQLite supplies the pinned command trace,
commit decoder, grouped savepoints, owner, evidence policy and
independent DD SQL oracle. Build the reference consumer separately
using the same direct toolchain. Only the reference process executes
its emitted statements with stock SQLite.

The disposable selector binds the delivery handles for lanes 0 and 2
to actual loopback clients after worker creation. A reset on the first
connection must enter draining while the transaction is held. On normal
completion or explicit abort, reset the second after dequeue and before
lease retirement. Require an observed receive error for both. Never
substitute a stdin cancellation command. The test controller supplies
only the write barriers, SQL oracle and kill timing.

| tests/dd_mutations.py from the pinned owner | Required observation |
| --- | --- |
| group, cancel | Match stock tables, floor, versions, saved commands and outbox. Suppress only cancelled replies. Saved command replay leaves the WAL byte-identical. |
| cancel abort | Reject after staging the item savepoints. No WAL growth or new observer version. |
| cancel writing | Kill the selected owner before WAL output. Both live and cold readers retain prior state. |
| cancel frame | Incomplete frame. Goose reports unavailable. Cold stock recovery sees prior state. |
| cancel synced | Live pre-publication view remains prior. Goose refuses to infer a live result. Fresh owners without the shared index find published bytes. |
| cancel published | Independent readers see the new group. Reconcile saved commands and reject mismatched evidence. |

These are delivery leases for the SQL trace. The HTTP requests do
not generate the mutation bytes. The L55 compiled guest path exercises
the concurrent KV batch and Memory point separately. The release gate
still needs compiled callback mutation persistence, service-owned intent
recovery and the five missing WebCrypto calls. No untested production
write authority is added to the server.

Local x86-64 evidence for L56 used the README clean replay on Linux
45dcc25 (292.4 s at -O0 and 396.1 s at -O2) and codecs 95ad733
(50.4 s and 56.0 s). The L56 delta reran the changed workflow step
with inputs missing in both optional and required mode, plus the actual
private socket and strict commands with all three providers. In each
profile 6 socket, 5 KV and 7 Memory cases passed. Registered socket
cold builds took 25.492 s and 49.762 s during concurrent tests.
Both strict commands exited 1 with the same five unresolved calls.
These are local checks. Hosted Actions did not start due to billing.

## L57 — full registered link and instrumented JS

L57–58 supersede the historical L54–56 commands and import failures.
Use Linux x86-64, the README prerequisites, Git, OpenSSL CLI, GNU tar,
patch, dpkg-deb, Python with TLS support and independent stock SQLite
3.46.1 as pinned by the provider. Grant read access only to the following
already-authorized local histories. CI never acquires other credentials.

| Provider | Pinned revision | Contract |
| --- | --- | --- |
| goose-sqlite | 6a6615b05d1ff12192046b0152ac706292e4102e | All 22 SQL bindings on the supported subset, grouped recovery and compiled callback evidence |
| goose-codecs | 95ad733dc568297299f85fda188fe53e69a72ba6 | DD-owned bounded streams and cancellation |
| goose-https | 3042625254846eb3784cf3823b240fa482407457 | Managed HTTP and five WebCrypto bindings, signed admission and JS fixture |

Run all four README commands at both -O0 and -O2. With HTTPS selected,
reject the old --check-blocker mode. Require successful full linking,
no outstanding DD, HTTP or EVP imports, compiler trace without C or
object inputs and a static x86-64 ELF without interpreter or dynamic
section. Launch the actual --help entry with an empty environment.
Omitting HTTPS remains a separate negative control. The uninstrumented
configuration has no catalog provisioning or service trust grant.
A cold empty-directory launch without grants failed storage initialization.

For --exercise-js the pinned D33 registrar adds a fixture argument marker
and an observer. Use the admission supervisor built separately by HTTPS
with its digest-checked goosew v2026.6-5 and wtime-aot v0.15.0. The server
continues to use Linux's pinned v2026.6-2 and v0.14.0. Require actual JS
digest, HMAC sign/verify, derivation, GCM, exception and key isolation
checks, limits, revocation, malformed DNS and certificate rejection,
binary POST, gzip, redirects, queued and active aborts, truncation,
deadlines, slot retirement and joins. See HOST_ABI.md. Closed fixtures
provide no general service authority or independent security review.

## L58 — persistent admitted deployment and compiled Memory

* --persist adds the four reviewed SQL grant switches only around
  rt_init in a disposable full-server copy. Empty --data-dir selects
  leaf names under a temporary working directory. Use fresh loopback
  ports, a per-launch test bearer, empty environment and the actual
  private and public listeners. Require unauthorized metrics rejection,
  authenticated /v1/deploy, public native Scriptw fetch, TCP reset after
  the gzip header starts, subsequent requests with exact decoded bytes,
  signal shutdown and zero orphans. Repeat the first version after
  restart. Replace it on the next launch before the first guest fetch.
  Verify both source records and the active deployment by independently
  opening copied database and WAL bytes without the shared index. Require
  integrity checks for both control and cache.
* --persist --exercise-js uses the identical instrumented server ELF
  for those five launches and the subsequent D33 exercises. Each launch
  has its own scoped process environment. The JS fixture supplies
  supervised signals separately from the deployed Scriptw route.
* --sockets retains the six overlap, five dispatch and seven group
  schedules. --callbacks uses a distinct registered probe compiled from
  the same sources and the sibling's three-argument dispatch selector.
  Run all eight dd_callbacks cases, two actual optimistic atomic callbacks,
  stock replay of the serialized proposals and two encoded HTTP replies.
  Cover half-close, one and two resets, four worker-loss boundaries,
  independent cold recovery, command identity, no duplicate effects
  and stale saved responses. This probe does not run under /v1/deploy.

The warmed core intentionally rejects new code with HTTP 400. This
protects immutable inherited templates. Live replacement needs a new
generation and bounded drain. A cold replacement is verified here.
Admin rollback is independently blocked as detailed in SQL_ABI.md.
With the current pin, require exactly HTTP 500 and unchanged deployment,
including on the fifth launch. The following strict command must fail
until the missing lookup and the subsequent activation work.

```sh
python3 integration/full_dd_native.py ../goose-sqlite ../goose-codecs --https ../goose-https --persist --require-rollback
```

GOOSE_REQUIRE_DD_HTTPS=1 requires the three private history paths
GOOSE_SQLITE, GOOSE_CODECS and GOOSE_HTTPS in the runner environment.
GOOSE_REQUIRE_ROLLBACK=1 additionally requires this paired mode and
successful rollback. Both default off. No credential changes or hosted
reruns are needed for the local replay. Do not deploy these selectors.

Local L58 results on Linux x86-64 in both profiles passed the paired
server and JS run, 18 socket and SQL schedules and eight compiled Memory
schedules. The instrumented registered build took 27.560 s at -O0 and
55.536 s at -O2 with concurrent work. Both --require-rollback commands
exited 1 at the exact HTTP 500 above. Replayed the changed CI step's
optional and missing-input paths for both profiles, in addition to the
full L55 clean default replay and L58 paired commands. No hosted success
or release readiness is inferred.

## L59 — warm deployment and rollback

Supersede the L58 rollback blocker and optional flag. The README
`--persist --exercise-js` command now requires successful rollback.
Use SQLite 8fa7fe63c8d2020500cadd0c72423470145920b8 with the L57
codecs, HTTPS and DD versions. Repeat both profiles.

* In the persistent selector, DD authenticates the private request and
  runs its existing drain before handling deploy or rollback. Require
  zero active fetches and eight free lanes. Join all Scriptw executors,
  clear their lane ownership and require an empty result queue. Retain
  compiled code until DD itself retires the deployment. A new process
  inherits the updated templates only after publication.
* Do not hold the listener or active HTTP sockets in Scriptw and encoder
  processes. The staged TCP adapter records those descriptors and detaches
  their child copies on fork. Require zero child socket descriptors in
  procfs and the same two encoder processes after each core join.
* Use a 4096-byte socket send buffer, a slow reader and a five-second
  Scriptw deadline. The test-only drain marker must occur before a private
  response. Require the first gzip stream's prefix, full decoded bytes and
  trailer before the replacement request completes. With the new version
  serving after restart, reset another stream during authenticated rollback.
  Require the original ID, another full gzip response, independent stock
  database and WAL recovery and the original route on the next launch.
  The same static server ELF runs JS admission and WebCrypto checks.

This is a bounded stop-and-drain boundary for the tested Scriptw traffic.
Parallel admission across generations, continuous deployment under arbitrary
traffic and a production trust broker remain outside this selector.

Both Linux x86-64 profiles passed the combined persistence and JS command
locally. Registered cold builds took 27.981 s at -O0 and 54.899 s at -O2.
These are concurrent local measurements. Hosted scheduling is separate.

## L60 — deployed Memory during warm replacement

Use the L59 pins and rerun the README registered native commands. The
persistent selector exercises DD's public Scriptw route with a real
binding on `w.example.com`. Each deployment of worker w runs a compiled
callback on M/73. It increments count, emits counter and returns the
integer under a version-specific idempotency key. The same executable
runs authenticated control, public requests, restart and, when paired
with `--exercise-js`, the admitted HTTPS and WebCrypto cases. Print its
SHA256 and check it again after the last process exits.

1. Start the completion descriptor and DD's four SQL workers before
   opening control, cache, shard or listener descriptors. The event loop
   provisions the shard on first use. Only shard+1 travels in the DB
   field of SqlJob. Zero still signals shutdown. The SQL worker validates
   routing, opens a process-local owner for one operation and closes
   it before publishing SqlDone. Only write operations get a writer.
   The temporary SQLite registration opens the existing state directory
   relative to its allowed parent with O_DIRECTORY and O_NOFOLLOW.
2. Use DD's real begin/read/commit flow. Route an isolated commit through
   the same checked envelope as a group, with a count of one. Use the
   SQLite owner's pinned DD decoding, child page sets, floor, replay,
   outbox and WAL publication. Keep the 49152-byte group bound. Return
   DD's original unframed receipt for a single callback. The separate
   `--callbacks` probe still exercises grouped interruption schedules.
3. Complete one commit before the first backpressured gzip stream and
   deliver all eight blocks during replacement. On restart, commit the
   second mutation, observe gzip output and reset during rollback.
   Require no active shard, queued SQL or Scriptw result or live old
   executor before lane reuse. The same four SQL workers and two encoders
   must remain, with no shard descriptors. Retry the second and then
   first command through the restored first version, both immediately
   and after another restart. Require version one and results 2 then 1.
4. After each server exit, recover copies of the control, cache and
   state/shard-12 database and WAL without shared indexes using pinned
   stock SQLite. Check integrity, active deployment and sources plus
   exact floor, revision, entity, state, both serialized command results
   and pending outbox effects. A lost response cannot justify a second
   mutation. Check all descendants are gone.

This checks cancellation **after** commit. It does not demonstrate
crash reconciliation inside the full persistent server. The 18 socket
schedules and eight compiled callback schedules have separate entries.
An invalidated writer is a fatal invariant here. Automatic quarantine,
restart and reconciliation before reusing the shard remain release gates.
The persistent selector is a disposable, single-supervisor test. Keep
all L59 admission and trust limitations. No general KV or SQL parity
is inferred from the one deployed entity.

Local registered cold build and server SHA256 during concurrent testing
follow. Digests identify these runs, not a promise of reproducible builds.

| Profile | Seconds | Server throughout persistence and JS |
| --- | ---: | --- |
| -O0 | 29.141 | a5246d06b3954c6d6fc5a300b71f04197404d96f56e2f85a76e4083e6ac8f5e6 |
| -O2 | 53.876 | 7780b9c499539b59a20101d8b61aa0b69655dd46d9c03d4bbf6d787fcd173923 |

Both profiles passed the static artifact and compiler trace checks,
persistent route sequence, JS admission suite and independent probe.
Both passed the L59 SQLite pin's 18 socket and eight compiled callback
schedules. Replayed the paired workflow step with optional and missing
required inputs. Local execution used cached pinned source objects for
the five SorinS modules. GitHub did not schedule the preceding L59
jobs due to billing. This local result does not cover hosted execution.

## L61 — repeated warm rollback and template retirement

Extend the same L60 persistent command. After the initial warm rollback,
alternate between the same two durable deployment IDs for three complete
round trips on one live supervisor. Each transition starts with an
in-flight gzip response from a deployed Memory retry. Alternate orderly
drain and reset on both routes. Recheck actual response versions, gzip
bytes, the pending queues, both durable receipts and independent stock
recovery. The final revision, command and effect counts must remain two.

Check the supervisor's descriptor targets, including duplicate counts,
and the list of anonymous executable mapping sizes at the same restored
route before and after each round trip. Wait up to five seconds for the
server to finish closing accepted sockets and require the two listeners.
Comparing immediately on receipt of the final HTTP byte is unsynchronized.
An earlier -O0 comparison failed before the harness recorded the differing
targets. The check still requires exact equality, with the two snapshots
included on failure. This covers descriptor and code lifetime at those
boundaries. It does not establish a total heap bound or production safety.

On every insert and removal rebuild the bounded inherited template table
from the live DD cache, checking each native ID and tag. Previously the
table could retain a closed ID until the next compile. In the independent
registered entry join the cores, forget the middle key of the cache and
check the native ID is dead, all survivors match and the retired key is
absent before another compile. Full shutdown must leave no slots. The
guest probe and persistent server are built in one audited invocation
but remain distinct executables.

Both x86-64 profile runs passed, with 20 open descriptors and 3272704
anonymous executable bytes at each repeated first-route observation.
The same per-profile ELF passed the admitted JS and WebCrypto checks.
Cold builds took 27.679 seconds at -O0 and 53.855 seconds at -O2. These
figures cover local concurrent testing only.

## L62 — persistent JavaScript and overflow rejection

Run the README `--persist --exercise-js` command in both profiles. Use
the unmodified [D39 deployment oracle](https://github.com/mewhhaha/goose-https/blob/bd0a340167ffc76c9d51b53e12c6bd4bc18a96f8/tests/dd/deployed.py)
and its `register_store.py` in the temporary source tree. The same
instrumented DD server digest is required for the CLI, L60–61, D39
and the registered JS, DNS and WebCrypto tests. Use separate disposable
directories for independent deployments. The admission writer and
independent oracles are separate processes. No stock implementation
is linked into the server.

| Input | Exact revision or oracle |
| --- | --- |
| goose-https | bd0a340167ffc76c9d51b53e12c6bd4bc18a96f8 |
| goose-sqlite | 8fa7fe63c8d2020500cadd0c72423470145920b8 |
| goose-codecs | 95ad733dc568297299f85fda188fe53e69a72ba6 |
| DD | ca6dff2f2a5a09cafd2ce8e27f53ab5fccdcbeae |
| Independent JS | Node 24.22.3 with OpenSSL 3.5.9 |
| Independent database | SQLite 3.46.1 from the pinned SQLite reference script |

The D39 upstream comparison used Linux 2e6084b. Here retain the same
private dependency pins and exercise that registration on the newer
L61 scheduler. The D39 observer reads worker `fixture`. L60 reads
worker `w`. Both require the exact active ID, full source history and
integrity checks on independent copies after shutdown.

1. Use signed disposable policy 7 for the permanent fixture worker only.
   Require matching instance and realm and restrict outbound traffic to
   fixture.test:8443. Call the actual listeners. Reject bad credentials,
   wrong-worker rollback, mixed DNS answers, invalid certificates and
   replaced work. Compare the verified gzip body, digest and HMAC with
   the Node reference. Require fresh keys on replacement and restart.
2. Preserve the exact `deployed.mjs` bytes (SHA256
   4df1a7a7ed1d0df54ebf5af5c389f7af1c9c5ae5eb1c670fe0177c0cb6139c0d).
   With the version declaration, the first and second source lengths
   are 1510 and 1511 bytes. Both deployments must succeed. Before
   deploying the second, append a newline, two slashes and 4096 x bytes
   to a copy. Require HTTP 503 for those 5610 source bytes, the prior
   active version and the existing in-memory HMAC key. Reject any extra
   durable history row. This pin cannot write a deployment requiring
   overflow pages. Record layout, configuration and page occupancy
   matter. These lengths do not define a general source limit.
3. Roll back to the original ID during an incomplete TLS response.
   Require upstream closure, HTTP 500 with `deployment replaced` on the
   superseded request, no replay and a fresh first-version heap. Restart
   again and revoke during another incomplete response. Both peers close,
   all children join and stock recovery must still select the first ID.

The Linux direct CI job selects Node only for the paired check. Keep
GOOSE_REQUIRE_DD_HTTPS=1 and supply the L58 private paths to require it.
Missing dependencies are a failure in that mode. No credentials are
provisioned here. This remains a closed fixture with test authorities
and fixed assignment. Arbitrary uploads, production key custody,
deployment authorization, hostile policy rollback, crash-safe recovery
from owner loss and independent security review remain release gates.

Local direct goosew → wtime-aot runs passed both composed profiles and
all 18 separate socket schedules per profile. The persistent command
observed five fresh JS key checks, 39 invalid or unpinned DNS denials,
eight authenticated in-flight Scriptw rotations and independent recovery
of each fixture's databases. Registered build times include concurrent
work. Each row identifies one server for the entire composed run.

| Profile | Cold seconds | Unchanged server SHA256 |
| --- | ---: | --- |
| -O0 | 29.247 | eb96657ae5ca1cda44f5f19f228e6daf2fe4da18073f0ec78e7bb2dc46acb8bd |
| -O2 | 66.718 | ceb06dbd561983d00305ee3d5421fa374edd5b3c43c4807e87756b4698b7ffe2 |

## L63 — loss of a live Memory writer

Run the same L62 paired command with the same dependency pins in both
profiles. The disposable DD server uses its four SQL dispatchers as
supervisors. A Memory commit forks a private writer from its dispatcher
**before** opening the mutable database. Each dispatcher can supervise
at most one writer at a time. Reads retain the existing process-local
path. No guest callback is scheduled inside a writer.

This boundary avoids continuing a shared Goose queue after killing a
process that may own its lock. Only the surviving supervisor uses the
queues. The writer receives a copy of the admitted command and a fresh
Linux seqpacket channel. It sends one bounded record containing the
shard, starting floor, committed count, new floor, expected revision
and at most 49152 payload bytes. A guard byte detects truncation.
Wait up to five seconds for hangup, not merely readable data. Join the
exact child before consuming any result or opening a recovery reader.
On timeout cancel and reap. Require clean exit and matching record for
success. Never reuse a channel or deliver a queued success after a crash.

On abnormal completion, fail the original request. A fresh owner uses
SQLite's reconcile_group on the original entity, key, serialized result
and starting floor. Prior permits reuse. Published advances accounting
once without acknowledging or replaying the failed callback. Other,
unkeyed or ambiguous evidence quarantines subsequent queued shard work
until restart. This is bounded to single commands with exact receipts.
Group failures do not guess individual outcomes.

### Required live cases

In the persistent selector only, the test launcher arms one cut via a
command-line argument. No network input selects the cut. Issue an actual
public Memory request. Wait for the private writer and an authenticated
replacement to reach DD's drain. Verify the descendant's executable,
process group and unique socket, then send SIGKILL. Require actual signal
status, removal of that PID, the original six persistent workers, an
HTTP 500 for the lost call and a successful replacement.

| Cut | Required evidence and behavior |
| --- | --- |
| Staged pages before publication | Prior. Serve a new key as revision one. |
| Closed connection and queued successful receipt | Published. Discard that record, serve revision two, then fetch the first receipt on the original route. |
| Staged unkeyed transaction | Unavailable. Two requests must fail on this shard. Require an empty stock shard, then revision one after restart. |

For each case restart the same ELF, require the expected receipt, issue
an authenticated rollback while a gzip stream is open, reset the stream
and verify the restored route. Use the L60 stock checks on independent
copies for every command, outbox effect, version, active ID and history.
Run L61 descriptor and mapping checks and L62 deployed JS key, policy
and overflow tests on this same executable in separate disposable roots.

Remaining gates include loss of the queue-owning dispatcher itself,
other shared workers, grouped and KV reconciliation in the live server,
shared multi-writer policy, torn WAL recovery and the added per-commit
fork cost under load. Unexpected death of a queue owner remains fatal.
Do not infer uninterrupted multi-generation admission, callback CPU
exactly-once execution or general crash safety from the durable effects.

Both x86-64 profiles passed all three cuts, the L61 warm cycle with 20
descriptor targets and 3272704 anonymous executable bytes, the signed
D39 and DNS checks, the no-C audits and the independent guest probe.
Local concurrent build times and observed SHA256 values follow.

| Profile | Cold seconds | Server used for all live cases |
| --- | ---: | --- |
| -O0 | 26.649 | 317f1c4d117ae28a66c6759f01f7153a4296474dd0470afb08bd67d09e76fa49 |
| -O2 | 55.015 | df380946b5425174f2a17caccd28db36c26d83b51e4871c7ffef2b3c528f45ec |

## L64 — authenticated overflow deployment

Use the L62 DD, HTTPS, Node and stock SQLite pins with these replacements.

* goose-sqlite e4ea4e3967176015a63e4f3bede4fece5210f8de
* goose-codecs b977cc48401b846c7ec8af09178c741ec7e1a21c

Run the README `--persist --deployment` entry in both profiles. Keep
the exact D39 deployment generator, signing, policy 7, listener and
independent Node key oracle. The staged client checks unauthorized
deploy, then publishes the 5610-byte source with the private token.
Check version and key initialization, restart on the second version
and reject a 12289-byte deployment with 503. Confirm the same key and
version remain warm. Check unauthorized and wrong-worker rollback,
authenticated rollback and a second cold restart. Compare the active ID
and exact source strings against stock SQLite copies after each drain.
Preserve L63's live Scriptw, gzip and writer loss checks on this binary.
The ordinary deployment workflow does not run outbound or in-flight TLS
cases. Keep separate JS transport coverage visible and outside this run.
The earlier L62 rejection applies only to its historical owner.

The selector uses SQLite's existing-only executor_shard grant during
each state file open. Reset that grant immediately. Keep all 22 bindings
and check both the compiler trace and static ELF. The provider's page
and payload bounds still apply. Do not infer a universal byte limit
from these two cases.

| Profile | Cold seconds | Unchanged registered server SHA256 |
| --- | ---: | --- |
| -O0 | 25.988 | 897fddd2e5e38a615f5b5ac1c37e76b6aebc1c2261bcf55fdfdd5c9344e4e217 |
| -O2 | 55.512 | e1f9524b418b8677ff368017bb4422fadec755716021b725d718c4e6df3624f5 |

## L65 — grouped callback recovery

Run the L64 paired entry. With a startup-only test flag, hold a ready
callback before DD admits its commit. Run a second independent callback
for w/M/86 alongside w/M/73. Both map to shard 12. Release the barrier
and require DD's own scheduler to assemble a single two-element batch.
Only the disposable launcher enables this schedule.

Interrupt the writer before sealing and again after close with a queued
success, in independent launches. Both affected HTTP requests must fail.
Require another route to answer while the writer is stopped. Keep an
existing gzip client connected through the loss and check its trailer
and entire body. The supervisor must use the pinned owner's ordered
group receipt check on a new reader. Decode keys and serialized results
into owned buffers before taking views. A proven publication advances the
floor by exactly the command count. An unknown, partial, unkeyed or
divergent group cannot authorize another write.

Require no rows for the first cut and exactly two commands, entity states,
versions and outbox effects for the second. Check stock integrity and the
active deployment after shutdown. After restart, client requests with
the original keys must produce one effect per entity in total. Both
profiles passed these cases. This tests durable effects. A response
lost after commit still cannot be reported as delivered.

## L66 — replace a queue-owning SQL dispatcher

Run the L64 paired command. Keep DD's waiters, batch selection, guest
callbacks, SQL worker body and finish logic in the staged persistent
server. Replace only the SQL queue transport and process ownership of
L63. A shared queue lock cannot be safely reclaimed after an arbitrary
process exit. Keep the four lanes independent instead.

* Start four supervisors before opening databases or listeners. Each
  owns one persistent dispatcher and retains one exact intent. The main
  and drain loops poll the four return sockets alongside DD's normal
  readiness sources. Leave pending requests with DD when full.
* Use private Linux SOCK_SEQPACKET channels with one credit per lane.
  Limit records to 65536 bytes including an 88-byte job header or 40-byte
  reply header. Read one guard byte beyond the cap. Check the monotonically
  increasing lane serial and shard. Require a distinct eight-byte release
  record for that serial. Discard incomplete and unsealed results.
* Reap before reconciliation or replacement. Allow five seconds each
  for child readiness, reply and release. Open a new channel, require
  a ready acknowledgement and never replay the original job. Apply
  L65 receipt rules on a fresh reader. Quarantine unprovable writes.
* Run L63 and L65 at the same cuts with the actual dispatcher as writer.
  Require an unrelated route to answer and an existing gzip stream to
  finish while grouped clients receive errors. Verify the changed child
  PID, stock SQLite copies, restart behavior and absence of duplicate
  durable effects. Separately terminate each idle dispatcher twice.
  Require eight reaps, unchanged sibling and supervisor PIDs, a successful
  keyed request after each, stable server handles and anonymous executable
  extents, and clean joins with no surviving descendants.

This is x86-64 Linux staged DD. The readiness and cut hooks exercise
disposable processes only. The outer supervisors, script and encoder
queues remain fail-stop. Live KV uncertainty, concurrent multi-writer
recovery and service continuity through a full host crash are unverified.
The admission pause during rotation and the L64 storage limits remain.

Both profiles passed the L64 paired entry including the stock copies,
signed 5610-byte activation, 12289-byte rejection, restart and rollback.
Six more warm rollbacks held the supervisor at 24 descriptor targets
and 3272704 anonymous executable bytes in each profile. The compiler
traces and ELF audits passed. Cold times are concurrent local observations.

| Profile | Cold seconds | Server SHA256 used across live cases |
| --- | ---: | --- |
| -O0 | 26.614 | 3dd2e56be0ed74cf127d91b977897d5738b11eaa36a4d553b9f5393124f86462 |
| -O2 | 52.604 | ecf2cd5d348b8487fee95d3d74a5007f333200d3ff6149a8ec9f4f8236f91579 |

## L67 — SQL supervisor replacement

Run the L64 ordinary paired command. L66's four independent inboxes still
have one credit each. Before opening storage or listening, fork two cold
reserve processes. Retain the original record at the event loop until a
checked supervisor reply is consumed. Retaining at most four 65536-byte
records allows recovery without guessing whether a failed peer dequeued.

Install PR_SET_CHILD_SUBREAPER on this dedicated single-threaded Linux
x86-64 host before forking. wtime uses zero-signal clone children with
PR_SET_PDEATHSIG and checks the parent after clone. First join the failed
supervisor via WAIT_CLONE. Then drain only ordinary adopted child statuses
until ECHILD. Stop on unexpected errors or 1000 unsuccessful waits. The
host must own the entire process tree and have no ordinary children or
competing waiters. This is unsuitable for a general embedding process.

Promote a reserve on hangup or failed submission. Its first message is
an activation marker or an evidence-only record. A promoted process
never executes that record. On uncertain writes reconcile independently,
fail the request and only then permit reuse. Start a fresh dispatcher.
Do not fork from a live server with guest, listener and database handles.
L67 originally allowed two outer failures per boot. See L72 for replenishment. Reserve loss, depletion
followed by another exit, a stuck supervisor, shared script/encoder
queue loss and main server exit remain outside the recovery guarantee.

The persistent test consumes both reserves after eight idle dispatch
replacements. Verify all unrelated lanes and the active command, and
require disappearance of each dead supervisor and its dispatcher.
Repeat both L65 grouped cuts by terminating the outer process during
the commit. Require the same HTTP, gzip, stock and restart observations,
including zero leaked descendants. Initial -O0 direct run passed.

## L68 — keep serving while private rotation waits

Use the ordinary L64 deployment command. On a verified private deploy
or rollback during a Scriptw fetch, leave one bounded request in DD's
existing connection buffer. Retain only the generation-stamped handle
and a monotonic two-second deadline. Return to the main poll loop. When
fetches reach zero, find that same generation, reparse, reauthorize,
retire the old executor and run the real control handler. Refuse a
competing rotation with 409. Under sustained load return 503 at the
deadline without changing storage. This supersedes L66's synchronous
private rotation drain. The publication itself remains synchronous.

Require the same HTTP/1.1 socket to see the old version before and during
a slow gzip response and the selected version after activation. Require
a new public connection to finish before the delayed admin reply. Exercise
both full consumption and reset of the older stream, including six warm
rollbacks. Independently hold an old client through a competing request
and timeout. Finish its gzip body and verify the previous complete history
in stock SQLite. The -O0 paired persistent run passed with stable 26
descriptor targets and 3272704 anonymous executable bytes.

This does not overlap execution of two mutable DD generations. Under
continuous traffic rotation can be rejected. Public deploy, arbitrary JS,
WebSockets, other synchronous admin operations and guaranteed latency
during compilation and publication are outside this check.

## L69 — live KV outcome evidence

Run the L64 paired entry with L67 and L68. Deploy the unmodified
`benchmarks/worker-http/kv.js` from the verified DD archive on the public
Scriptw route with binding STORE. Compare the seven schedules below to
stock SQLite 3.46.1 on disposable copies. Derive the shard independently
from the three length-prefixed byte strings. Require the exact identity,
value, type, deletion flag, version, singleton floor and integrity. Verify
the active deployment and history after drain. Restart the same ELF and
require a read plus exactly one new revision for a fresh put.

| Cut | Exit | Observation after failed put |
| --- | --- | --- |
| Queued before dispatch | Supervisor | Prior, next put uses revision two |
| Staged before commit | Dispatcher or supervisor | Prior, next put uses revision two |
| Queued success after close | Dispatcher or supervisor | Published, next put uses revision three |
| First put, no prior evidence | Supervisor | Quarantine, stock sees revision one |
| Queued success then stock changes bytes at the same revision | Supervisor | Quarantine, stock sees the intervening value |

Only an exact single-key text put following a confirmed put on that same
key at the current shard floor is eligible. Retain one prior and one
proposed record of at most 8192 payload bytes each per shard. No extra
read on the normal path. Never replay or acknowledge a lost operation.
After reaping, check a fresh existing-only reader via the pinned SQLite
owner. A published verdict advances DD's version and committed count once.
A prior verdict keeps the old floor. Unknown evidence blocks the shard and
disables memo hits. The stock writer is a separate negative control,
never linked into the server.

A failed KV read cannot use Scriptw's negative get status, which would
look like a missing key. Evict its suspended lane and require an HTTP
storage error. Both reads and writes on a quarantined shard must fail
until restart. This is conservative containment. No claim covers arbitrary
batches, deletes, cross-key reconciliation, continuing independent writers
or durable exactly-once delivery. The conditional recovery read is
synchronous. Test hooks are disposable launch flags only.

Both profiles passed the seven live KV schedules against e4ea4e3 in
the same registered server as the L67 and L68 checks. Concurrent
traced cold native builds took 27.426 s (-O0) and 64.869 s (-O2) on
this Linux x86-64 host. Use the unchanged server SHA256 printed by the
gate to compare fresh builds. Timings exclude SQL owner preparation.

## L70 — ordinary registered DD with pinned providers

Run the README registered commands with the private histories. The ordinary
gate exports these exact revisions with git archive. It runs the stock
reader on a disposable copy. No sibling client edits or patched checkouts
are prerequisites.

| Provider | Registered revision |
|---|---|
| SQLite | e5d4d93e626390bf9604f33c00cb487ad1bab6ce |
| Encoders | eda743b860182a4c4433940cc51680aa1b00bca0 |
| HTTP and WebCrypto | 5e8e85621f8328757f691698e4cc4079d33e3c1e |

The Linux-owned ordinary_deployment.py signs the allowed fixture digests,
including the 5610-byte deployment and the separate 12289-byte negative
control. Require 401 on wrong credentials, 400 for unsigned source,
503 above the tested storage bound, 404 for a mismatched rollback worker,
unchanged warm key on rejection, fresh key on activation and restart,
and exact stock active/history rows after each drain. Compare local JS
key behavior with Node 24.22.3. Reuse the persistent executable throughout.
This does not exercise an external connection or test TLS interruption.

For L69 the new SQL owner may shrink its shared result arena on close.
Goose rejects receipt views borrowed across that operation. Capture an
exact snapshot with the provider's evidence_image first, close the reader,
then call its layout, floor, read_kv and matches primitives. Require
version and floor to agree with the saved consecutive text revisions.
Keep the unknown and intervening-write quarantine tests mandatory.

Release still requires full SQL and storage-limit coverage, independent
provider review, actual production policy and capability provisioning,
and an uninstrumented live scheduler with equivalent recovery and drain
semantics. The registered executable uses test grants and startup barriers.

## L71 — cold worker transfer

Run `python3 tests/test_linux.py` on x86-64 Linux with either direct
profile. The standalone check supplies 24 children from one clean
template. Each receives a private sequenced-packet socket. Require fd
reuse with no readable stale data despite a deliberately discarded
second reply, cancellation-independent exit status, no second successful
join, and a final exchange after the template exits. The kernel trace
requires 24 SCM_RIGHTS receipts with MSG_CMSG_CLOEXEC.

On a dedicated private fork_worker channel only, supply_worker sends
one PID and one freshly created endpoint to the template's parent. It
returns -1 in the template and the peer fd in the supplied process.
receive_worker consumes that exact message, returning PID and fd or
negative errno and -1 on a failed socketpair or clone. The template
closes its copies. CLONE_PARENT makes the loop the wait owner, including
when the template exits. The new sibling installs parent-death SIGKILL
and checks its parent before returning. Use the existing clone join
path exactly once per child. This requires an exclusive single-threaded
host, no exec, a trusted launcher and an unshared control socket.

The private runner constructs the x86-64 msghdr, iovec and ancillary
bytes. It exposes no arbitrary message or pointer interface. Missing
rights, malformed records, ancillary truncation (including receive-side
fd exhaustion) and loss of the control connection remain fatal. Do not
expose either endpoint or these imports to untrusted guests. Additional
ABIs need independently verified syscall, structure and lifecycle tests.

## L72 — finite SQL capacity and replenishment

Run L70's ordinary persistent command in both profiles. This supersedes
L67's two-loss lifetime allowance. Before storage or listeners, fork a
single clean launcher. Request four active lanes and two spares through
L71. Retain one outstanding refill at most. Poll the launcher and idle
reserves on the same DD wait as the four live inboxes. Fill vacant lanes
before replenishing spare capacity. Preserve the 65536-byte packet,
one in-flight record per lane, serial and logical shard across replacement.
After initial provisioning a reported socketpair/clone failure defers
another supply request by at least 250 ms. No fork from the active loop.

Join the prior supervisor and drain adopted dispatchers before resolving
any write. A cold activation receives only evidence or an empty start.
With no standby, retire an outstanding intent once, send an explicit
failure and retain the L69 exact KV proof or quarantine. A later supply
cannot forward that mutation. Unproven Memory effects remain unavailable.
With no live lanes the non-memoized operation must fail without waiting
for the launcher. Stop accepting new work before draining the outstanding
supply, launcher, reserves, supervisors and dispatchers.

* The seven L69 schedules still run. Repeat the five outer cuts while the
  test holds the launcher and consumes both standbys. Require three
  unrelated dispatcher identities to survive, the lost pair to disappear,
  stock row and version evidence, explicit errors, safe reuse or quarantine,
  full replenishment and restart.
* After eight idle dispatcher losses, repeat three full pool outages.
  Twice consume both reserves and once terminate both idle reserves.
  On each cycle remove all four active supervisors while supply is paused.
  Verify the same HTTP keep-alive peer before loss, with no SQL capacity,
  after a failed Memory call and after replenishment. Require the original
  durable effect, no duplicate mutation, four dispatcher pairs, two
  standbys, one launcher, the same parent descriptor categories and
  anonymous executable extents, and no surviving children on shutdown.
  With a warm core and two encoders require ten direct children and
  eleven child socket references. Tests use only their own process group.

Linux x86-64 clone workers remain distinct from native threads or
continuations. The launcher, main loop, shared core and encoder owners
are still single failure domains. No claim covers a stuck active process,
a launcher stalled through shutdown, kernel resource exhaustion, concurrent
external writes, or loss of the main process. Separate release gates remain
for those cases, full SQL semantics, production authority, independent
review, and deployment. Healthy keep-alive does not imply uninterrupted
storage access. No other platform is qualified by this test.

## L73 — DD late cursor and large Memory reads

At L73 ordinary full registration used goose-sqlite
5ab7253a885fa558ccffdbe3e0266fe5be3ace5f. Keep the DD, codec and HTTP
archives fixed at the L70 tuple. With the README read-cost flag, use the
same Linux checkout to build and exercise both L70 and this indexed
revision through signed deployment, negative controls, persistent
worker recovery and the no-C audit. Check the SHA256 of each server
copy before use. No edits to the sibling archives or consumer checkouts.

The independent DD oracle is the L26 stock executable (SHA256
38ab9ebcaff9c8696d4026b0a59167ed4518f2dcd498faa689808e5cb3a86179)
with DD_SCRIPTW_NATIVE=0. It creates the deployed catalog and empty
shard schema through actual HTTP. Use SQLite 3.46.1 to seed disposable
copies. Compare real public HTTP requests against that oracle. It uses
the interpreter for Scriptw, so the reference timings do not isolate
SQLite CPU or predict native stock throughput. Only the two Goose
servers are direct goosew to wtime-aot builds.

* [DD #83](https://github.com/mewhhaha/dd/issues/83) uses default JS
  KV.list on 100000 keys routed across all 32 shards with tombstones.
  Require the next ten live keys and decoded 151-byte text values after
  k090000, with prefix k. Empty cursor semantics are outside this case.
* [DD #84](https://github.com/mewhhaha/dd/issues/84) uses one read
  callback on entity 73 with 1000 fields. Alternate k1000 and k0999,
  checking every 151-byte result. The Scriptw point case shares the
  shard with its background KV rows from the same partitioning, putting
  it above the 128-page image threshold. Run the same data through the
  default JS bridge, the same Scriptw entity on a compact shard without
  those background rows, and a ten-field Scriptw positive control.
* For each copy change only state_floor, begin a stock read after
  frame one and keep it open through the final response. Use one and
  33 committed frames per shard, ending at floor 34. Verify both stock
  views, WAL lengths and integrity before and after serving. Release
  readers before shutdown checkpoints. The serving process never owns
  the stock connections.
* Use two warmups then 31 serial fresh loopback connections, measuring
  connect through full body and close. Report nearest-rank p50 and p95.
  Repeat separately under strace -ff -yy with four measured requests.
  Count successful read/pread64 calls and returned bytes from shard base
  files and WALs between the warmup and shutdown boundaries. These are
  logical syscall bytes. They exclude SHM loads, control DB reads, page
  faults and checkpoint work. Parent and workers are traced together.
  Zero observed stock reads after warmup can reflect SQLite caching.
* Require HTTP 200 for every stock case, both ten-field controls and
  the indexed large Scriptw and late cursor cases. Require the precise
  failure response for each unsupported case and label it BLOCKED.
  A changed result requires review. Keep base reads bounded and check
  one complete WAL per indexed point and 42 per page (32 ordered ranges
  and ten value lookups). Review these exact budgets for any future
  change to transaction or checksum reuse.

The L70 owner lacks the list plan and cannot serve these large Memory
fixtures. The indexed provider still fails the compact 1000-field
shard and default JS read. Compact initialization uses the small
image layout where the Memory root and primary index are expected to
remain local. The default JS bridge requests the full snapshot SQL in
dd_storage.goose rather than the scheduled point query. These two
routes need SQLite and DD work before replacing their C-backed paths.
No synthetic values, query rewrite or fallback is admitted here.

### L73 local measurements

One local run per profile on a shared four-CPU Linux x86-64 host, with
the client and server restricted to the same two logical CPUs and other
builds in progress. Each row is p50 / p95 in milliseconds from the
untraced run. An HTTP 500 means the route is blocked. Its error latency
is printed by the tool but excluded from the table. Stock is the same
independent executable in both profiles. These figures do not establish
a portable latency threshold.

| Profile | Request | Frames | Stock | L70 | Indexed |
|---|---|---:|---:|---:|---:|
| -O0 | Scriptw 10 | 1 | 10.288 / 93.659 | 1.072 / 1.389 | 1.686 / 2.252 |
| -O0 | Scriptw 10 | 33 | 8.512 / 16.915 | 1.946 / 2.209 | 2.702 / 2.923 |
| -O0 | Compact 1000 | 1 | 7.577 / 10.009 | HTTP 500 | HTTP 500 |
| -O0 | Compact 1000 | 33 | 10.188 / 72.285 | HTTP 500 | HTTP 500 |
| -O0 | Scriptw 1000 | 1 | 10.177 / 12.083 | HTTP 500 | 1.893 / 5.970 |
| -O0 | Scriptw 1000 | 33 | 7.283 / 14.847 | HTTP 500 | 2.865 / 7.047 |
| -O0 | Default JS 1000 | 1 | 6.653 / 10.410 | HTTP 500 | HTTP 500 |
| -O0 | Default JS 1000 | 33 | 6.055 / 7.786 | HTTP 500 | HTTP 500 |
| -O0 | KV late page | 1 | 10.153 / 15.905 | HTTP 500 | 19.705 / 51.332 |
| -O0 | KV late page | 33 | 10.324 / 27.700 | HTTP 500 | 54.217 / 108.944 |
| -O2 | Scriptw 10 | 1 | 10.044 / 13.680 | 2.179 / 3.986 | 1.293 / 4.661 |
| -O2 | Scriptw 10 | 33 | 11.762 / 16.858 | 2.156 / 4.463 | 2.131 / 5.677 |
| -O2 | Compact 1000 | 1 | 7.382 / 12.267 | HTTP 500 | HTTP 500 |
| -O2 | Compact 1000 | 33 | 7.216 / 9.930 | HTTP 500 | HTTP 500 |
| -O2 | Scriptw 1000 | 1 | 9.928 / 24.973 | HTTP 500 | 1.139 / 1.329 |
| -O2 | Scriptw 1000 | 33 | 7.069 / 12.998 | HTTP 500 | 1.693 / 2.922 |
| -O2 | Default JS 1000 | 1 | 4.321 / 8.807 | HTTP 500 | HTTP 500 |
| -O2 | Default JS 1000 | 33 | 4.112 / 6.560 | HTTP 500 | HTTP 500 |
| -O2 | KV late page | 1 | 11.705 / 23.596 | HTTP 500 | 21.595 / 142.675 |
| -O2 | KV late page | 33 | 9.633 / 21.593 | HTTP 500 | 36.910 / 43.861 |

Both profiles observed identical per-request shard bytes on successful
reads. The warmed stock control recorded no shard read or pread64
syscalls during the measurement interval.

| Owner and request | Base bytes | WAL bytes, 1 frame | WAL bytes, 33 frames |
|---|---:|---:|---:|
| L70 Scriptw 10 | 49152 | 4152 | 135992 |
| indexed Scriptw 10 | 20480 | 4152 | 135992 |
| indexed Scriptw 1000 | 28672 | 4152 | 135992 |
| indexed KV late page | 917504 | 174384 | 5711664 |

For the late page, validation reread the longer WAL once per statement.
This added 5537280 syscall bytes per request without changing base reads.
The next performance gate is revision-safe reuse of WAL validation across
consistent reads, with separate stale-revision and writer tests. Do not
infer a speedup from fewer base reads alone.

Both registered executables were fingerprinted after signed recovery and
used unchanged for the read measurements. Cold times in seconds include
guest compilation and static linking and exclude SQL owner preparation.

| Profile | Owner | Cold s | ELF SHA256 |
|---|---|---:|---|
| -O0 | control | 32.652 | 5e57169cad9b1b774538a71060d97a99fd46c5add5122b57b42006334b26a30d |
| -O0 | indexed | 33.303 | 19fe4c928f580eb82d5dbe9f305b960c000a044a5ea58ba71364021180cb529b |
| -O2 | control | 62.577 | b1329aea25f7adebbb5161b7f8d84481605df6e1cf4a7d5da42b210172fa0963 |
| -O2 | indexed | 61.734 | 3539512fdee299251ccaf87e010ea6351a56c27b1ef022842e3310623d4a6687 |

## L74 — stock Memory contracts

The L73 read gate also requires the [L74 stock-export fixture](SQL_ABI.md#l74-memory-snapshot-handoff)
and its default callback and compact point tests. The stock oracle must
return HTTP 200 with the exact results. Track the two 500s separately as
blocked. A change in response or listener health requires review.

### L75 — Interrupted worker transfer

The L71 supply protocol requires adoption before the first launcher fork,
one outstanding grant per family and exactly one receiver. On x86-64 Linux
CLONE_PARENT_SETTID records the sibling in the shared control header. A
received grant must match and consume that PID. After launcher loss, join
the launcher and close its socket before consuming abandoned_worker once.
Join a positive result before issuing another grant. The worker must exit
on first-packet EOF without opening storage. src/check.goose exercises an
unreceived grant, exact join and empty second read in both direct profiles.

### L76 — Survive single launcher loss in the staged persistent DD server

The loop owns two clean templates, two cold reserves and four supervised
SQL lanes. Start before listener, catalog and client acquisition. The
first record assigns a role. A template remains in a single command loop
across promotions. Only the active template receives supply requests.
On loss, settle the L75 credit before promoting its peer and refilling
the missing template. Committed or uncertain jobs keep their original
evidence and are never resubmitted by this path.

Run the registered persistent gate. In idle_replacement terminate each
template separately and also the active one with a request queued after
reserve exhaustion. Require the previously opened peer, unchanged active
lane PIDs, the original Memory count, the replacement PID relationship,
refill to 11 direct children, stable parent descriptors and mappings,
stock storage inspection and clean shutdown. Test-only PID reporting
requires --test-launcher. No simultaneous loss of both templates, startup
loss, hung-process detection, loop crash recovery or migration of client
sockets between loops is covered. This is Linux x86-64 process supervision.

## L77 — Separate scoped and ordinary DD read costs

Use SQLite d35ccaf28bb5f0067330e368a38f4ed31eb6a8a6 for the ordinary
paired registration and keep the L70 control. Run the L73 matched
workflow. Each server starts fresh on a copy of the fixture. Time the
first route after health readiness once, then the warm distribution
described in L73. Do not infer cold disk or compile latency. Use a
different launch to measure first and warm base and WAL reads with
strace. Include negative controls with explicit HTTP status.

On the same indexed executable compare an extra --test-scoped-list
series. The first list opens shards normally. When all 32 handles exist,
begin_reads and end_reads surround exactly one synchronous DD list,
including release on a failed list. Never hold reader marks between
requests or through suspension. A failed scope cannot fall back to
success. Expect identical first I/O and warm base reads, 32 full WAL
validations plus ten 32-byte header checks instead of 42 validations.
This selector does not change ordinary DD behavior. The 1344-byte
standalone measurement under a continuous mark is a different lifetime.
Memory callbacks and compact shards retain L74's explicit blocked status.

## L78 — Actual Memory callbacks and fresh reads

Pin SQLite 70ae376246e96d94dfb29328c77e045690e1e339 at the ordinary
registered boundary. Use the same L70 provider control and stock fixture
as L77. The L74 snapshot and compact point, all indexed L73 workloads
and the opted-in scoped list must now return 200 with stock results.
The unchanged L70 server remains a historical error control on the
large cases. Keep pinning the first frame for the two L73 series.

[The answer protocol](SQL_ABI.md#l78-signed-memory-replies) applies only
to the registered JS snapshot request. Run integration/memory_contract.py
through --read-cost. Require the stock and native 1000-field callbacks
twice, including exceptional exits and handle expiry. In separate fresh
copies test normal and backslash-heavy structured values with identical
projected size. DD must deliver each complete JSON value without changing
the record limit. A projection above the SQLite budget must return the
actual load error twice and keep the public listener responsive. Stock
has no such bound in this fixture.

Before timing, integration/read_freshness.py mutates k090001 under a stock
writer while the old stock view remains pinned. Require the old and new
views, full ordered DD page and updated value, then release the old view,
truncate the WAL from stock and re-read. Repeat with new commits after
WAL recreation in stock DD and both direct modes. No other owner can
retain a blocking reader mark after the request. Keep these mutations
out of the byte accounting series.

See [L78 results and provider locks](L78.md) and the [128 measurements](L78.tsv)
for the two profiles, both series and explicit historical controls.

## L79 — Synchronous DD read scope v1

Use SQLite 80d881be842827508e49fe9587f4e00c6d9c0988 for the indexed
server. The 22 SQL imports are unchanged. The serialized executor
captures the positive JS slot instance and acquires a private token
with begin_reads_v1 only for an opted-in list with open shard handles.
Pass the original pair exactly once to end_reads_v1, including on
query failure, abort or retirement. Authorize delivery only with the
same non-retiring live instance and a release result of 1. A result
of 0 discards the answer. A negative result fences the process because
it cannot establish which marks remain owned.

Use the L78 matched and freshness gates. The ordinary server stays
unscoped. The 33-frame list reads 23.8% fewer WAL bytes only when
explicitly scoped. No prefix survives unlock, suspension or return to
the socket loop. The 72- and 247-page SQLite storage fixtures and the
69- and 230-page Linux callback fixtures use different synthetic keys
and layouts. A pass in one harness cannot stand in for the other.

## L80 — Cancel and replace a DD snapshot reader

Use the L79 pins. Both profiles of the registered --read-cost gate
must run [the transfer cases](integration/test_snapshot_transfer.py) on
the same signed-deployment executable as the Memory and KV read gates.
The test runs against a stock-created catalog, 1000 fields or 100000
keys and loopback sockets. No production listener or default changes.

* Capture the original isolate instance in its thread entry. For DD
  op 5 bind the RPC to that instance and the currently executing direct
  fetch ID. The loop checks the generation before calling DD and before
  each queued part. The worker checks instance, slot, serial and exact
  offset, including for a terminal null. Discard the entire provisional
  string on cancellation. The original 64 KiB record limit applies.
* A uniquely owned direct fetch can detect a reset while copying its
  reply. Match the live stream, connection and single pin. A nonblocking
  poll observes errors or full close. Never consume request data to
  detect close. Do not infer cancellation from a read half-close.
  Use DD's js_abort, retire the heap, consume the terminal response,
  and join through the normal js_trim path before reuse.
* The explicit --test-snapshot-cuts flag parks after one or three
  chunks, outside SQL and queue locks. Between the marker and a real
  TCP reset, a separate stock writer commits a new revision and runs
  TRUNCATE. Require four cancellations on one server, exact old child
  removal, stable parent descriptor count, a new child and strictly
  newer generation in the same slot, the exact new value each time,
  then restart, a normal read and a write-half-closed client.
* --test-list-cancel with --test-scoped-list retires the slot after
  DD has read the page but before ending the scope. Require a discard
  status of zero and HTTP 500 for that specific cancellation. A stock
  writer must truncate each of 32 nonempty WALs before the replacement
  performs two identical successful reads. No reader marks survive.
* The reset path covers one attributable direct fetch. An ambiguous
  shared slot cannot safely be aborted on one peer's behalf. Async JS
  continuations with no direct stream ID, cancellation after the last
  part and abrupt death with a dirty shared queue remain outside this
  guarantee. An abnormal process exit still fences the scheduler.

### L80 local verification

[64 matched measurements](L80.tsv) cover both profiles, including
historical L70 errors. The build used Linux c1ad6790b9913771e04dd4d1014430eddfbd49ee
and SQLite 80d881be842827508e49fe9587f4e00c6d9c0988. The DD, codec,
managed registration, tool, stock oracle and L70 control digests are
unchanged from [L78](L78.md). Rebuild with the README registered
--persist --deployment --read-cost gate. The local run built the signed
deployment servers and invoked the three read scripts separately on
their hash-checked copies and the hash-checked L70 binaries. The server
compiler trace, static ELF and startup checks passed on Linux x86-64.

| Profile | Registered build seconds | DD ELF SHA256 |
|---|---:|---|
| -O0 | 30.121 | ae1be19bb8722719e8c0c1e74a9b5b03399848bb61da2755adf5f22ff000ba75 |
| -O2 | 65.788 | 7c122c25520b3233ddfc4895c51ddfcb4bfa20bb438df30694b8ab4118bf29c5 |

Per profile, four peer resets advanced slot 0 from instance 1 to 5.
Each replacement read the new revision and the parent retained 28
descriptors after each successful read. Cancellation before list
delivery discarded the answer, joined the old isolate and allowed
32 nonempty WALs to truncate. The separate SQLite archive's unmodified
tests/dd_live_snapshot.py check function also verified revision 35,
the concurrent stock view and both restarts against these executables.

Warm list p50/p95 in ms with 33 frames per shard and 31 requests per
series. The ordinary and test-only scope belong to the same binary.

| Profile | Stock | Ordinary | Scoped |
|---|---:|---:|---:|
| -O0 | 9.313 / 10.659 | 48.337 / 104.029 | 41.172 / 63.171 |
| -O2 | 9.277 / 10.509 | 35.860 / 128.856 | 33.097 / 39.456 |

Base reads remained 917504 bytes in both direct modes. The opted-in
scope reduced WAL reads from 5711664 to 4352064 bytes. No prefix
survived release. These shared-host samples do not resolve the earlier
p95 variability or establish a production throughput gain. The local
replay covers the signed server and read paths. Hosted jobs were blocked
by billing before execution. Extended HTTPS interruption was excluded.

## L81 — Overlapping JS fetches and request cancellation

This supersedes L80's single-pin rule in the staged persistent server.
Use the L79 providers and the registered `--persist --deployment
--read-cost` gate in both profiles. The ordinary deployment, stock
restart, SQL and codec checks must pass on the same executable.

* Each DD fetch owns a stream ID in a specific isolate instance. Store
  the original socket handle on the live entry. Match all three before
  polling. No JS value supplies the identity. Reject cancelled, expired
  and wrong-generation calls before storage. Stream output must target
  the caller's own ID. Permit a matching terminal op 23 to release its
  pin on cancellation. Preserve DD's separate transfer cleanup and
  provider authorization checks.
* [The staged interpreter](integration/js_context.py) captures the
  subscriber on pending reactions, immediate jobs, thenables, awaits,
  microtasks and timers. Restore the previous owner after dispatch.
  This keeps each subscriber's identity when another fetch fulfills
  a shared promise. Origin zero is reserved for non-fetch turns.
  [Timer rights](integration/js_timer.goose) follow the live fetch
  until DD finalizes it, including waitUntil. Remove its timers and
  refuse late timer registration. Retain at most 256 live IDs per VM.
* A suspended peer reset follows DD's existing poll and cancellation
  path. During a fragmented op 5 reply, a detected reset closes only
  the matching socket, posts cancellation once and terminates the
  exact outstanding serial at the current offset. Discard the prefix.
  Let sibling pins and queued commands drain before the normal worker
  join and replacement. No SQL scope covers JS suspension or delivery.
  The optional scoped list still ends synchronously before sending.
* [The executable regression](integration/test_snapshot_transfer.py)
  uses two sockets in one isolate. One fetch resolves the other's
  promise. Reset the waiting socket after both JS turns park, then
  separately reset during a fragmented snapshot. A stock SQLite
  connection must commit and truncate while both calls are pending.
  Require the abort signal, rejection of a late Memory mutation, no
  stale interval, and exact new bytes from a timer and microtask on
  the surviving request. Prove idle, waitUntil, 260 sequential
  requests and same-instance reuse for the first case. Require the
  old child to disappear before a higher generation handles a new
  fetch in the second. Reopen through both servers and check every
  value and revision of the 1000-field shard with stock SQLite.
* The test-only flags observe parked/idle states or pause a copy
  outside locks for a real reset. They do not synthesize success.
  This covers the pinned DD interpreter in Linux x86-64 process
  workers. It does not preempt arbitrary JS, reclaim user-held
  closures, undo a committed write or revoke already delivered bytes.
  Worker replacement requires an idle point. Abrupt loss of a shared
  queue owner still fences the scheduler. Production admission and
  native thread/continuation parity remain open.

## L82 — Staged JS response text and read attribution

The [ordinary persistent fixture](integration/full_dd_native.py) applies
[the text optimization](integration/js_strings.py) to the disposable
DD VM at `ca6dff2f2a5a09cafd2ce8e27f53ab5fccdcbeae` with the L80
indexed provider. Never cache values, extend a SQLite read mark or keep
a borrowed packet past the RPC. For owned string replies at least 256
bytes long, reserve space once and widen the leading ASCII bytes. DD's
UTF-8 decoder consumes the entire remaining suffix. Append ordinary
UTF-16 JSON spans in bulk, stopping before a control, quote or escape.
Keep the wire-text representation, errors, escapes, interning and GC
ownership on DD's existing paths. This changes neither consumer sources
in place nor scheduler behavior.

[The Memory contract](integration/memory_contract.py) compares stock
and direct callback results on 1,000-field databases, long escaped
values and the 524,288-byte projection cap. The 540,000-byte projection
still fails with HTTP 500 where stock succeeds. Check repeated round
trips of Unicode, non-BMP text, controls and quotes. Compare SyntaxError
for five malformed inputs, including a raw newline and a trailing escape.

### Matched read reproduction

Use [the L78 stock build](L78.md#what-ran) and private histories for
SQLite `80d881be842827508e49fe9587f4e00c6d9c0988`, codecs
`eda743b860182a4c4433940cc51680aa1b00bca0` and HTTPS
`5e8e85621f8328757f691698e4cc4079d33e3c1e`. Use absolute stock and
output paths. With goosew and wtime-aot installed as in the direct
workflow, repeat with -O2 and CPUs 2,3. The extra L80 executable is
optional. Supplying it reproduces the four-arm rotation. See L80 local
verification for its hashes. Without that arm the three-way comparison
uses 93 warm samples per arm.

```bash
export GOOSEW_DAEMON=0 GOOSE_OPT=-O0
bench=integration/bench_reads.py
out=$(mktemp -d)
for variant in before candidate timed-before timed; do
  python3 "$bench" build "$variant" ../goose-sqlite ../goose-codecs ../goose-https \
    "$out/$variant" || exit 1
done
git -C ../goose-sqlite show 80d881be842827508e49fe9587f4e00c6d9c0988:scripts/reference.sh >"$out/reference.sh"
source "$out/reference.sh"
taskset -c 0,1 /usr/bin/python3 -B "$bench" run "$STOCK_DD" \
  "$out/before" "$out/candidate" --published "$L80_ELF"
/usr/bin/python3 -B integration/memory_contract.py "$STOCK_DD" "$out/candidate"
taskset -c 0,1 /usr/bin/python3 -B "$bench" run "$STOCK_DD" \
  "$out/timed-before" "$out/timed" --diagnostic
```

[The benchmark](integration/bench_reads.py) retains the full static
link audit and help probe. Performance-only builds skip deployment
qualification. Never promote them based on timing. Run the normal
conformance command separately for release. Stock uses SQLite 3.46.1
and DD_SCRIPTW_NATIVE=0. Each rotation starts fresh servers with copies
of the same stock-generated databases and 33 frames per shard pinned
by stock readers. Exclude first read and second-key warmup. Validate
each of 31 alternating responses. Report median and nearest-rank p95
over pooled requests. Sequential rate divides completed requests by
the sum of timed HTTP durations, excluding validation between requests.
Separately trace four warm requests for base and WAL reads. Do not mix
the optional synchronous scope into the ordinary KV comparison.

[Diagnostic builds](integration/read_profile.py) time a single JS fetch
with one list or snapshot operation. Subtract all RPC time from js_call
to measure guest work. The RPC residual contains queue waits, packet
transfer, reply assembly and any other RPCs. The bridge excludes
dd_db_query calls. SQL includes crossing the owner boundary. Medians
from eleven warm turns exclude initial reads. These observations cannot
separate syscall time or storage CPU from scheduling. Never use a
diagnostic executable for the HTTP series.

### L82 observed responses

[L82.tsv](L82.tsv) records EPYC 9V74 runs on CPUs 0,1 for fast and
2,3 for release. `published` is the L80 binary, `before` the L81 code at
e177d27417be170d6c86bb04757c4f31502a9fa3 and `candidate` the staged
text change at 59b957553f2e76579678e624f21a0fe760f76497. Fresh builds
via the CLI reproduced both candidate hashes. The first run overlapped
the two profiles, the second ran them sequentially. Background work
shared this host. Latency fluctuations in the Scriptw control cannot
be attributed to the JS change. All four arms completed every read.
Both profiles passed the separate Memory contract against stock.

The sequential default snapshot median improved by 19.6% in fast and
9.1% in release against L81. In the concurrent release run median
improved by 3.9% but p95 increased from 24.434 to 29.142 ms. KV list
p95 in sequential fast also increased from 79.117 to 99.098 ms.
This is insufficient evidence of consistent tail-latency improvement.
Compare the original L80 data directly with the published arm to
see the variability of the same executable.

Separate direct instrumentation on CPUs 0,1 and 1,2 respectively yielded
the following component medians in milliseconds. Each pair is before /
candidate. Components use independent medians and need not sum to the
median end-to-end time.

| Profile | Read | Guest | RPC residual | Bridge | SQL |
|---|---|---:|---:|---:|---:|
| -O0 | snapshot | 13.219 / 6.006 | 0.684 / 0.514 | 0.931 / 0.719 | 8.604 / 5.800 |
| -O2 | snapshot | 6.700 / 6.287 | 0.504 / 1.034 | 0.483 / 0.890 | 4.256 / 7.067 |
| -O0 | list | 1.229 / 1.122 | 0.955 / 0.893 | 0.181 / 0.192 | 48.667 / 46.244 |
| -O2 | list | 1.545 / 1.486 | 1.049 / 0.985 | 0.122 / 0.130 | 36.070 / 36.366 |

On 80d881b the ordinary 33-frame list issued 224 base
reads totaling 917504 bytes and 1554 WAL reads totaling 5711664 bytes
per warm request. This is 42 complete WAL prefix scans over 32 shards.
The JS change leaves those counts unchanged. Stock showed zero read
calls in that warm window. Keep mmap accounting separate and validate
the entire committed prefix within the original reader lifetime.

## L83 — Batched WAL reads and snapshot cost attribution

Use the L82 build flags and histories, plus SQLite implementation
`0b59d9ec11bb390b5074ac09f254c8b7a99b222d`. See the separate
[provider handoff](https://github.com/mewhhaha/goose-sqlite/blob/26f7194c581551af34bb733bb960e7582a379db6/LINUX_ABI.md).
Only the isolated performance builder accepts this extra pin. The
ordinary registration and release gates retain their previous providers.
Do not promote a performance build based on the read test. No signed
write, interruption or lifecycle qualification is implied.

Build as in L82 with a new output directory. Both candidates below
include the text change. Compare provider revisions with identical VM,
guest, scheduler, transfer, 22 bindings and v1 scope. The timed pair
instead holds the new SQLite pin fixed and varies only the text path.

```bash
export GOOSEW_DAEMON=0 GOOSE_OPT=-O0
bench=integration/bench_reads.py
out=$(mktemp -d)
deps=(../goose-sqlite ../goose-codecs ../goose-https)
python3 "$bench" build candidate "${deps[@]}" "$out/old"
for variant in candidate timed-before timed; do
  python3 "$bench" build "$variant" "${deps[@]}" "$out/$variant" --batched-sqlite || exit 1
done
git -C ../goose-sqlite show 80d881be842827508e49fe9587f4e00c6d9c0988:scripts/reference.sh >"$out/reference.sh"
source "$out/reference.sh"
runner=(taskset -c 0,1 /usr/bin/python3 -B "$bench" run "$STOCK_DD")
for frames in 1 33; do
  "${runner[@]}" "$out/old" "$out/candidate" --batched-sqlite --frames "$frames"
done
"${runner[@]}" "$out/old" "$out/candidate" --batched-sqlite --scope
/usr/bin/python3 -B integration/memory_contract.py "$STOCK_DD" "$out/candidate"
"${runner[@]}" "$out/timed-before" "$out/timed" --diagnostic
```

The uninstrumented comparison requires all HTTP bodies and statuses.
The tracer separately counts successful WAL reads and the sum of
successful read-only shared mapping lengths. Require 7, 61 or 224 base
pages per point, full snapshot or list respectively. For 33 retained
frames require exactly one 131072-byte mapping per scan on the new
provider and none with one frame. Across 42 ordinary list statements
require 42 complete prefixes and headers. With the optional scope,
require 32 prefixes and 42 headers. Every prefix includes each 4120-byte
frame. No prefix survives unlock. Requested map lengths can overlap and
do not measure physical device I/O. Tests retain the generation, socket
and ownership checks. No request option in DD selects a benchmark mode.

### Snapshot breakdown

[Per-run component medians](L83-snapshot.tsv) use fresh processes,
eleven warm turns after two initial reads, three trials per profile,
with the second trial in reverse order. For the reverse trial invert
the timed arguments above and read labels in argument order. Check
the exact 212025-byte snapshot and four validated fragments on every
successful turn. A missing measurement fails the diagnostic. Values
below are medians of the three run medians in milliseconds on a shared
EPYC 9V74. All use 33 frames, 1000 fields and the same new SQLite pin.

| Build and staged text | SQL | JSON format | Dispatch | Receive tail | UTF-16 | JSON parse | Whole guest outside RPC |
|---|---:|---:|---:|---:|---:|---:|---:|
| Fast, previous | 6.190 | 0.794 | 0.213 | 0.072 | 2.300 | 7.691 | 12.916 |
| Fast, L82 | 4.614 | 0.482 | 0.207 | 0.057 | 0.946 | 3.135 | 6.121 |
| Release, previous | 4.986 | 0.448 | 0.207 | 0.078 | 1.272 | 4.792 | 8.155 |
| Release, L82 | 3.528 | 0.458 | 0.175 | 0.054 | 1.347 | 4.335 | 7.972 |

SQL times dd_db_query including result materialization. Formatting runs
from reading the version through appending the closing JSON. Dispatch
times send_snapshot, including descriptor lookup and polling, per-part
ownership checks, copies and queue publication. The receive tail starts
after the first packet arrives and includes waiting for the remaining
parts and assembly. It overlaps dispatch. Queue delays before the first
packet are part of the RPC residual. UTF-16 conversion and the JSON
parser on that exact string are subsets of guest time. Never sum these
columns. The server and guest use local durations, without assuming
synchronized clock origins. The release parser improved in these trials,
but conversion and total guest time varied. SQL and formatting code did
not change in the text comparison. Their spread illustrates host noise.

### L83 provider comparison

[L83.tsv](L83.tsv) preserves both ordinary 33-frame series A and B, a
separate one-frame series and two four-arm list trials. Reproduce with
`8b303b8d107ab70a48c33077b1e41e5df15b1a66`. Each three-way comparison
uses 93 warm samples per arm. Scope trials use 124. All have a live
stock reader pinning the designated WAL, separate traces of four warm
requests per server, matched guest requests and stock result checks.
The CPU column records logical affinity. Each profile is independently
paired with stock. Shared-host load and the extra arm in scope trials
make absolute comparisons between series unreliable.

* **33 frames.** `before` uses 80d881b with L82 text. `candidate` uses
  0b59d9e with the same text. These provider revisions contain multiple
  changes. In release the list p50 fell from 39.964 to 12.340 ms in A
  and from 47.310 to 13.487 ms in B. Stock medians were 9.459 and
  11.890 ms. Neither trial beat stock at p95. Each candidate list still
  consumed the equivalent of 5711664 logical WAL bytes. Read calls fell
  from 1554 to 126, plus 42 read-only mappings of 131072 bytes each.
  The same change made little consistent difference to default JS.
* **One frame.** In this separate series the release KV list won on
  p50, p95 and throughput against stock DD, 6.864 versus 9.534 ms,
  9.780 versus 15.005 ms and 122.04 versus 97.13 requests/s. Fast won
  on p50 and throughput but lost on p95 at 29.939 versus 22.766 ms.
  This case used no WAL mappings. SQLite's [paired results](https://github.com/mewhhaha/goose-sqlite/blob/26f7194c581551af34bb733bb960e7582a379db6/PERFORMANCE.md)
  use an earlier Linux staging revision and a different provider control.
* **Opt-in scope.** The same new provider and ELF performed 32 complete
  scans with ten additional header checks. Count 157760 read bytes plus
  4194304 mapped bytes per warm request. This reduces the logical span
  by 23.8%. Fast p95 rose from 23.092 to 26.589 ms in the second trial.
  Release p95 rose from 19.088 to 19.425 ms in the first. Keep the scope
  off by default.

Both provider builds passed the stock Memory comparisons in both
profiles, including the above-limit rejection. Clean default workflow
replays passed in both profiles at the Linux runtime change 59b9575.
The subsequent 8b303b8 benchmark extensions ran separately through the
direct build and actual DD read entry points. The default jobs omit
private paired release gates. GitHub Actions reported billing blocked
jobs before start. No consumer defaults, credentials or deployments
changed.

## L84 — Staged JS string decoding

This is a DD interpreter experiment in a disposable checkout, selected
only by [bench_reads.py](integration/bench_reads.py). DD owns the VM,
JSON grammar and GC policy. The Linux repository owns the optional
staging and differential evidence. No ABI, scheduler, storage or
consumer default changes. Keep L83 controls and the 0b59d9e provider
fixed. Full snapshots remain mandatory even for a single point result.

* [The staged change](integration/js_strings.py) widens four ASCII
  bytes per iteration. A group containing a high byte is revisited
  one byte at a time, then the original UTF-8 decoder consumes the
  suffix starting at the first non-ASCII byte. The complete JS string
  is still available to the guest. Keep JSON.parse observable.
* Decode positive VM strings at the tail of the VM's UTF-16 arena.
  Track source offsets across growth, scan unescaped runs using a local
  cursor and copy each run from the original range. Restore the original
  length before every parse error. Finalize with DD's original JS or
  native tail policy. Keep the independent wire-text representation on
  its existing path. No scratch object or parse cache crosses requests.
* Look up an existing atom for a simple member name only after checking
  its units through the closing quote. Leave escapes, control characters,
  misses and long names on the normal parser. String-valued object fields
  still use the same decoder and maximum depth. A fresh plain object
  has neither indexed elements nor a callable body. Apply DD's existing
  property update and special handling of `__proto__`.
* [The stock tests](integration/memory_contract.py) require duplicate
  key replacement, escaped names, revivers, ordered numeric keys, empty
  and long names, non-BMP text, nested objects and nine SyntaxErrors.
  Parse valid input again after failures. Preserve the existing snapshot
  projection limits, callbacks, dead keys and stock integrity checks.
  Both direct profiles passed these comparisons, including refusal above
  the documented projection limit. These fixtures cannot establish full
  language conformance.

### Reproduce the text comparison

Use the L83 prerequisites, a fresh output directory and the stock DD
binary. Use the same three private provider checkouts for every build.
For both -O0 and -O2 repeat these commands. Set CPUS to 0,1 and 2,3
respectively. The diagnostic pair can also be run in reverse order by
reversing the arguments. The printed labels follow argument order.

```bash
export GOOSEW_DAEMON=0
bench=integration/bench_reads.py
out=$(mktemp -d)
deps=(../goose-sqlite ../goose-codecs ../goose-https)
for variant in candidate direct timed direct-timed; do
  python3 "$bench" build "$variant" "${deps[@]}" "$out/$variant" --batched-sqlite || exit 1
done
git -C ../goose-sqlite show 80d881be842827508e49fe9587f4e00c6d9c0988:scripts/reference.sh >"$out/reference.sh"
source "$out/reference.sh"
runner=(taskset -c "$CPUS" /usr/bin/python3 -B "$bench" run "$STOCK_DD")
/usr/bin/python3 -B integration/memory_contract.py "$STOCK_DD" "$out/direct"
"${runner[@]}" "$out/timed" "$out/direct-timed" --diagnostic
"${runner[@]}" "$out/candidate" "$out/direct" --nearby
for frames in 1 33; do
  "${runner[@]}" "$out/candidate" "$out/direct" --frames "$frames"
done
```

The build option selects SQLite. The L83 run option with the same
name compares two different providers, so omit it when comparing
guest code. Each ordinary series still uses 93 checked warm responses
per arm and the 33-frame nearby series covers 10, 257, 997 and 1000
fields. Validate VM changes in DD before upstream adoption. This
performance-only selector never authorizes deployment.

### L84 results and limits

[L84.tsv](L84.tsv) records the ordinary whole-request timings and the
separate trace. The controls are the L83 staged code with the same
SQLite `0b59d9ec11bb390b5074ac09f254c8b7a99b222d` as L84 and the
independently built L83 stock DD. The [README](README.md#l84--default-js-snapshot-decoding)
shows 1000-field results. Use the same AMD EPYC 9V74 CPU pairs as L83.
This was a shared machine with other builds and benchmarks running.
Treat differences between profiles, and especially tails, with care.

* Release p95 improved by 25% in A and 20% in B against the staged
  control. At 997 fields it fell from 19.798 to 16.499 ms. Stock took
  7.315 ms. At 10 fields it rose from 1.343 to 1.715 ms. At 257 fields
  fast p50 rose from 3.801 to 4.046 ms. No claim of a uniform speedup.
* Both profiles still beat stock for Scriptw point reads. One-frame
  list p50 and rate still beat stock in both. Release one-frame list
  p95 was 11.288 vs 14.704 ms. Fast lost at p95, 17.121 vs 15.556 ms.
  Both profiles still lost on the 33-frame list. No scoped-list option
  was used. The fast one-frame snapshot had a stock p95 spike to
  30.013 ms. Stock won on p50 and rate for every snapshot size.
* The two Goose arms made identical measured base reads, WAL reads
  and WAL mappings for every paired fixture. Neither guest reduced
  materialization or the number of fields inspected.

[L84-snapshot.tsv](L84-snapshot.tsv) uses the L83 component definitions.
Run twice on CPUs 0,1 for each profile, reversing argument order on
the second pass. Each cell below shows the two separate eleven-turn
medians in ms for the 212025-byte snapshot at 33 frames.

| Profile and guest | UTF-16 | JSON parse | Whole guest outside RPC | SQL |
|---|---:|---:|---:|---:|
| Fast, L83 | 1.017 / 0.871 | 3.069 / 3.189 | 5.937 / 5.758 | 4.292 / 3.728 |
| Fast, L84 | 0.824 / 1.368 | 2.084 / 3.263 | 4.476 / 6.688 | 3.364 / 4.041 |
| Release, L83 | 0.969 / 1.406 | 2.928 / 4.725 | 5.493 / 8.842 | 3.417 / 3.472 |
| Release, L84 | 0.911 / 0.900 | 1.993 / 2.015 | 4.330 / 4.656 | 3.271 / 3.070 |

Release parsing improved in both orders. Fast components were mixed.
The release guest outside RPC still takes roughly as long as a complete
stock request before accounting for SQL and transport. A host-only
change cannot remove the VM's string representation. Next measure
the cost of VM object construction against DD's complete language
tests and pursue row materialization with the SQLite provider. Keep
the full visible JSON and callback semantics, including error paths.

Clean archives of 5585da9 passed the Linux loopback tests, ELF/build
audit and DD package/deploy/serve smoke tests locally in both direct
profiles. These are targeted checks in addition to the staged comparisons,
not a new full release qualification.

## L85 — Shared substring trial, rejected

On a disposable copy of `06258d05dfb704c41419c38b22b0abcf0155b56c`
use git apply with [the experiment](docs/experiments/text-sharing.diff).
The patch adds a performance-only selector. Follow the L84 recipe in
each profile using variants direct and direct-share. Pass direct first
and direct-share second to the runner, once with --nearby (A) and once
with --frames 33 (B). Both compare stock DD on the same fixtures.
Repeat the stock memory_contract.py check on direct-share as well.

After validating an entire ordinary span through its closing quote,
the trial asks DD's own str_slice to share the source text. Keep the
original paths for escapes, negative wire IDs, host GC and prelude
loading. Only try to share if no earlier segment of this string has
been emitted. No change to the UTF-8 conversion, syntax checks, parser
visibility, rows requested or snapshot delivered. The extra branch and
shared lifetime do not justify a change without measured benefits.

The [full results](L85.tsv) label L84 before and the trial candidate.
Each figure below shows **trial / L84 / stock DD**, for 93 warm
1000-field requests per arm. The CPU pairs, storage oracle and pins
match L84. Other local builds overlapped on a shared host.

| Build | Run | p50 (ms) | p95 (ms) | Sequential req/s |
|---|---|---:|---:|---:|
| `-O0` | A | 13.037 / 13.591 / 6.458 | 23.06 / 20.592 / 9.1 | 72.17 / 72.03 / 162.02 |
| `-O0` | B | 12.205 / 14.388 / 5.796 | 23.809 / 22.203 / 10.084 | 67.94 / 67.34 / 161.32 |
| `-O2` | A | 10.739 / 10.1 / 4.542 | 17.788 / 14.007 / 9.018 | 86.78 / 91.63 / 137.63 |
| `-O2` | B | 12.881 / 13.386 / 8.46 | 23.944 / 21.188 / 22.044 | 69.98 / 72.03 / 87.99 |

Both release runs lost to L84 on p95 and throughput. At 997 fields,
release p95 rose from 22.469 to 24.232 ms. Keep the original L84 staging
and pursue the VM and SQL costs separately. Both profiles passed the
stock Memory and JSON contract on the trial variant. This limited check
does not qualify substring lifetime under all VM garbage collections.

## L86 — Repeated object keys in the staged guest

The default callback needs a complete snapshot even for one value. L86
is an opt-in DD interpreter experiment. It keeps L84's UTF-16 conversion,
value parsing, depth checks and string ownership. No storage, queue, ABI,
release build or consumer default changes.

During one JSON.parse, remember the first property index of the last
completed nonempty object. On a new object, compare each short key against
the next previously interned name. Require the closing quote and exact
UTF-16 equality for every unit. Reject controls, quote or backslash in
that span. No hash-only equality. Keep indices across recursive calls,
never pointers into a growing arena. The template is read-only throughout
parsing and gone before the reviver runs. An empty object needs no lookup.
Parsing wire text uses the old path.

A prefix of an ordered property list contains distinct keys, except
for `__proto__` which DD unconditionally appends. A matched name can use
the existing atom and append a fresh property without scanning a new
object's prior keys. On any mismatch, use ordinary parsing, interning
and duplicate replacement from that point onward. Even on a hit, the
parser consumes the value and delimiters and allocates an independent
property. Nested values retain the outer object's cursor.

The [fixture](integration/memory_contract.py) tests changed order,
duplicates, escaped equivalents, an escaped control followed by a raw
control, empty and numeric names, `__proto__`, nested arrays and objects,
non-BMP names, revivers, all 14 malformed inputs and successful parsing
after errors. It keeps the original callback, value, projection and
stock integrity checks. Run this in both profiles on a disposable tree.
This is a finite differential suite. DD owns full language and garbage
collection qualification.

### Reproduce L86

Use the [L84 prerequisites](#reproduce-the-text-comparison) and the
same stock executable and private source archives. Keep the experimental
SQLite implementation at `0b59d9ec11bb390b5074ac09f254c8b7a99b222d`.
The other source references remain those of L83. For each of -O0 and
-O2, set GOOSE_OPT and CPUS as for L84, then use a fresh output directory.

```bash
export GOOSEW_DAEMON=0
bench=integration/bench_reads.py
out=$(mktemp -d)
deps=(../goose-sqlite ../goose-codecs ../goose-https)
for variant in direct direct-keys direct-timed direct-keys-timed direct-keys-counted; do
  python3 "$bench" build "$variant" "${deps[@]}" "$out/$variant" --batched-sqlite || exit 1
done
git -C ../goose-sqlite show 80d881be842827508e49fe9587f4e00c6d9c0988:scripts/reference.sh >"$out/reference.sh"
source "$out/reference.sh"
/usr/bin/python3 -B integration/memory_contract.py "$STOCK_DD" "$out/direct-keys"
base=(/usr/bin/python3 -B "$bench" run "$STOCK_DD")
runner=(taskset -c "$CPUS" "${base[@]}" "$out/direct" "$out/direct-keys")
"${runner[@]}" --nearby
"${runner[@]}" --frames 33
"${runner[@]}" --frames 1
"${runner[@]}" --nearby
"${runner[@]}" --nearby
for pair in 1 2; do
  taskset -c 4 "${base[@]}" "$out/direct-timed" "$out/direct-keys-timed" --diagnostic
  taskset -c 4 "${base[@]}" "$out/direct-keys-timed" "$out/direct-timed" --diagnostic
done
taskset -c 4 "${base[@]}" "$out/direct-timed" "$out/direct-keys-counted" --diagnostic --verify-keys
```

The measured direct control and its timed variant were the unchanged
L84 binaries. [L86.tsv](L86.tsv) records hashes, timings and separately
traced reads and mappings. A, C and D are the nearby series. B is the
ordinary 33-frame run. The single-frame series is separate. All keep
the live reader, three-way rotation and 93 checked warm requests per
arm. The two Goose arms made identical measured reads and mappings for
all cases. Local AMD EPYC 9V74, CPUs 0,1 fast and 2,3 release, with
other local builds and benchmarks sometimes overlapping.

[Diagnostic timings](L86-snapshot.tsv) use CPU 4 alone in four paired
runs per profile with the L83 component definitions. Reverse trials are
relabeled by executable hash. These eleven-turn medians include local
scheduling noise and are separate from HTTP performance. The additional
counted build must report 2997 hits out of 3002 names on each of 13
snapshots per profile. Two outer names and the first three item names
take the ordinary path. Every later item reuses its three names. The
counter build is excluded from all timing tables. An uncounted binary
must fail the counter gate.

### L86 decision

Both direct profiles passed the exact counter and stock Memory checks.
An uncounted fast diagnostic failed --verify-keys with no key records.
For release, the median of four parse medians dropped from 2.154 to
1.746 ms, winning three pairs. Fast rose from 2.219 to 2.529 ms, winning
two. These parser times include object construction. Do not equate
them to the cost of the skipped lookups alone.

For each 1000-field, 33-frame request below, the figures show
**L86 / L84 / stock DD**. The first two share one experimental provider.
Rates use sequential request times. The independent stock executable
served the same guest and response body.

| Build | Run | p50 (ms) | p95 (ms) | Sequential req/s |
|---|---|---:|---:|---:|
| `-O0` | A | 12.49 / 13.635 / 5.516 | 20.433 / 19.27 / 8.521 | 79.17 / 69.47 / 155.11 |
| `-O0` | B | 12.156 / 13.665 / 4.995 | 19.596 / 19.845 / 8.472 | 79.21 / 69.23 / 162.72 |
| `-O0` | C | 12.261 / 14.317 / 4.372 | 20.213 / 25.621 / 28.328 | 77.3 / 60.58 / 124.17 |
| `-O0` | D | 13.333 / 13.638 / 5.19 | 22.849 / 20.966 / 8.091 | 68.72 / 69.15 / 188.35 |
| `-O2` | A | 13.101 / 12.175 / 6.634 | 25.115 / 19.038 / 8.727 | 62.42 / 79.01 / 150.54 |
| `-O2` | B | 13.293 / 13.107 / 4.798 | 18.945 / 19.136 / 7.956 | 74.9 / 74.06 / 193.66 |
| `-O2` | C | 11.916 / 12.707 / 4.91 | 16.953 / 20.005 / 7.46 | 80.3 / 72.79 / 185.89 |
| `-O2` | D | 11.033 / 12.324 / 5.793 | 20.631 / 20.27 / 10.447 | 79.43 / 77.99 / 159.84 |

At 997 fields, L86 improved p50 in all six pairs against L84, but
release lost on p95 in all three. At 257 fields, fast lost on p50
in all three and release won all three. Per 1000-field series above,
release p95 won twice and lost twice. Aggregate release rate (equal
request counts) was 73.5 versus 75.9 versus 170.6 requests/s. Fast
was 75.8 versus 66.9 versus 154.1. The single-frame release point and
list smoke tests still beat stock on p50, p95 and rate. No broader
claim follows. Keep L86 isolated. A parser gain did not close the
whole-request gap.

The SQLite owner's [phase handoff](https://github.com/mewhhaha/goose-sqlite/blob/475b8dd6777bdbc4384dab0c4ec7a0e0c6b2b49b/PERFORMANCE.md#storage-phase-probe)
uses a different provider. That standalone 212025-byte snapshot measured
2.83 ms row lookup and projection, 1.81 ms in the rest of the bound
query and 0.09 ms DD row decoding. SQLite owns row projection and query
framing. Do not combine those timings with L86 or promote a provider
from this benchmark. DD owns adoption and VM validation. The next
useful comparison needs the guest and the provider together with
unchanged wire bytes and a control for each component.

## L87 — Direct snapshot rows in a disposable DD VM

This opt-in experiment changes the private representation of a completed
op 5 result. The ordinary launcher, DD source repository, SQLite provider
and public API stay unchanged. Compare against L86 at 4d9d376 and the
same L83 stock executable. The worker now asks for rows only when the
global JSON and JSON.parse still have the original own data descriptors'
values. The check uses captured intrinsics before a synchronous bridge call.
A replacement, accessor or nonstandard row shape gets DD's text path.
No user getter runs speculatively. A null result still signals failure.

The owner checks the SQL result before selecting rows. A zero byte marks
the private packet, followed by DD's little-endian SQL result with one
revision row, then three length-delimited strings per entry. The receiver
revalidates the whole frame before building a plain object, array, row
objects and strings with DD's VM operations. The 64-bit revision remains
decimal text. DD still constructs the Map and decodes structured values.
The validator checks framing, tags, nonnegative revision, lengths, count
and trailing data. The existing UTF-8 conversion handles non-ASCII text.
No VM string borrows a packet or SQL buffer. This still copies the raw
result into a reply, then into fragments and the assembled packet. The
existing origin, instance, slot, serial, completeness and byte bounds
apply before decoding. No SQLite mark crosses the RPC.

### L87 reproduction

Use the L86 source and oracle prerequisites. Keep the experimental
SQLite provider at 0b59d9ec11bb390b5074ac09f254c8b7a99b222d, separate
from newer SQLite work. Use the same AMD EPYC 9V74 environment as L83.
Repeat per profile with GOOSE_OPT set to -O0 and -O2. Use a fresh out
directory. The example assumes the L86 deps array and STOCK_DD.

```bash
export GOOSEW_DAEMON=0
out=$(mktemp -d)
bench=integration/bench_reads.py
for v in direct-keys direct-rows direct-keys-cost direct-rows-cost; do
  python3 "$bench" build "$v" "${deps[@]}" "$out/$v" --batched-sqlite || exit 1
done
python3 -B integration/test_rows.py
git -C ../goose-sqlite show 80d881be842827508e49fe9587f4e00c6d9c0988:scripts/reference.sh >"$out/reference.sh"
source "$out/reference.sh"
py=(/usr/bin/python3 -B)
"${py[@]}" integration/memory_contract.py "$STOCK_DD" "$out/direct-rows"
arms=("$STOCK_DD" "$out/direct-keys" "$out/direct-rows")
for cpus in 2,3 4; do
  run=(taskset -c "$cpus" "${py[@]}" "$bench" run "${arms[@]}")
  "${run[@]}" --nearby
  "${run[@]}" --frames 33
  "${run[@]}" --frames 1
  taskset -c "$cpus" "${py[@]}" integration/snapshot_cost.py "${arms[@]}"
done
"${py[@]}" integration/snapshot_cost.py "$STOCK_DD" "$out/direct-keys-cost" "$out/direct-rows-cost" --vm
```

[Requests and I/O](L87.tsv) use the ordinary default-JS fixture from
read_cost.py. Each server runs three rotations of 31 warm alternating
reads after two warmups. A and B use CPUs 2,3 and C and D use CPU 4.
A and C also run 10, 257 and 997 fields. B and D include point and list.
Single and control are the corresponding one-frame checks. Concurrent
builds and benchmark activity shared this machine, including CPU
contention in the paired runs. These are local observations. Inspect
all arms within the same series. Trace-only reads matched L86 exactly.
The rows below are **L87 / L86 / stock DD**, 33 frames, 1,000 fields.

| Build | Run | p50 ms | p95 ms | Requests/s |
|---|---|---:|---:|---:|
| `-O0` | A | 11.659 / 15.757 / 5.662 | 15.782 / 25.198 / 8.353 | 86.8 / 56.34 / 171.2 |
| `-O0` | B | 8.398 / 14.027 / 6.082 | 13.376 / 25.609 / 8.579 | 110.92 / 58.57 / 173.26 |
| `-O0` | C | 8.873 / 13.106 / 4.483 | 15.34 / 22.759 / 9.328 | 100.53 / 73.58 / 201.76 |
| `-O0` | D | 8.669 / 12.406 / 6.292 | 14.427 / 21.926 / 9.092 | 97.82 / 77.18 / 161.34 |
| `-O2` | A | 10.98 / 14.843 / 7.038 | 14.394 / 21.714 / 8.997 | 94.74 / 62.44 / 135.62 |
| `-O2` | B | 8.942 / 14.307 / 6.769 | 19.986 / 20.412 / 8.953 | 96.72 / 69.57 / 152.46 |
| `-O2` | C | 10.841 / 13.393 / 6.141 | 13.879 / 23.438 / 8.845 | 96.42 / 66.98 / 164.17 |
| `-O2` | D | 6.523 / 12.109 / 3.919 | 11.301 / 21.324 / 5.315 | 140.94 / 66.55 / 245.49 |

[Separate resource samples](L87-cost.tsv) report server process CPU
deltas for each 31-response interval and summed lifetime VmHWM at
its end. All process IDs in DD's session must remain stable at the
sampling boundaries. Stock has one multithreaded process, staged DD
has 14 processes. Shared pages count multiple times and peaks need
not coincide. This upper bound cannot measure unique physical memory.
ELF lengths are bytes. Every successful snapshot returned the same
151 response bytes. No tracing or VM counters ran in the timing arms.

[Separate VM counters](L87-spans.tsv) are net changes in array lengths
across a complete decode, including the initial text conversion in L86.
They include reuse and are not allocator call counts. On the first
1,000-field request in both profiles, SQL returned 196,019 bytes and
3,003 cell references. L86 formatted 212,025 JSON bytes and copied
the result into a second reply buffer. L87 appended 196,020 bytes
directly to the reply. Both sent four fragments. VM units fell from
391,020 to 178,995, a reduction of 424,050 logical bytes, and string
slots fell from 2,002 to 2,001. Both built 1,002 object slots and 3,002
property slots. Later turns reuse slots. No instrumentation was added
to stock.

The 56 direct framing probes include every truncation of a sample row.
The real guest checks include a guest-installed parser and getter,
an exact 9007199254740993 revision, Unicode and controls, ordinary
JSON error cases, compact and split trees, and 470,000 versus 540,000
projected bytes. The last still exceeds the provider limit and returns
500 on the staged server. The smaller 10-field fast C case regressed
from 1.030 to 1.133 ms p50. Release A p95 at 10 fields rose from
1.737 to 2.750 ms. Keep this isolated pending DD review of the private
protocol, malformed-text behavior, heap accounting and wider guest
semantics. No new lifecycle qualification or production claim.

## Current DD Scriptw artifact host

The [artifact fixture](integration/test_artifact_guest.py) accepts a trusted,
prepared DD source tree and its matching wtime checkout. It reuses the
existing Linux runner, event linker, import guard and executor-local registry.
The artifact selector targets DD fdc3b5d, Scriptw cedfd15, wtime 906075a,
goosew v2026.6-2 and the Linux x64 wtime-aot v0.16.0 bootstrap.
The original pinned DD selectors retain their four-argument open function.

### Required evidence

- The compiler emits Wasm and a native module image in memory before fork.
  The image must pass DD's checksum using DD's Goose SHA-256. A flipped
  checksum must fail. The checksum cannot authenticate an external image.
  Only the embedded fixture source is accepted.
- Only a live template ID may export immutable bytes. Reject a closed ID,
  an instance, an empty destination or a request to load an image while
  cloning a template. Executors resolve keys in their inherited registry.
  Templates stay alive until all executors have joined.
- Trace each cold build with the native compiler audit and inspect ELF
  program headers for a static x86-64 executable. Check a GET, a POST
  with an embedded NUL, fresh globals on each request, eviction on an
  unbound fetch, a successful subsequent request and exit after SIGTERM.

Prepare DD's pinned sources with its build script, or supply matching
prepared trees directly. The four arguments are the prepared DD directory,
wtime source root, goosew executable and wtime-aot bootstrap executable.

```sh
for opt in -O0 -O2; do
  GOOSE_OPT=$opt python3 -B integration/test_artifact_guest.py \
    "$DD_SOURCE" "$WTIME_SOURCE" "$GOOSEW" "$WTIME_AOT"
done
```

Both profiles passed on Linux x86-64. The fast build produced 8,609,581
Wasm bytes and 19,467,186 ELF bytes. The release build produced 23,444,904
Wasm bytes and 56,383,794 ELF bytes. The traced tools were Python, goosew,
wtime-aot and the temporary Goose linker.

This loopback test uses DD's HTTP framing, Scriptw compiler, artifact
installation and fetch queues with a small single-request-at-a-time listener.
It grants no storage, outbound HTTP or streaming access. The supervisor
compiles once at startup. The worker test also checks the
trusted host's private cache guard. The descriptor must belong to the
effective user, have no group or other permissions, and be a directory
or a single-link regular file as requested. This check grants no worker
file access.

DD can now use the same host linker with its SQL intrinsic lowering
pass. The registered scheduler accepts the separate encoder, reserves a
distinct state for grouped Memory callbacks during outbound fetches and
can omit fault injection switches, forced deadlines and socket tuning.
In the disposable DD consumer a cold compiler process supplied bounded
image chunks. Deployment, replacement, restart and rollback served the
expected worker versions. Recovery from a dead compiler queue owner
remains open. Keep the worker-only probe separate from the full service.

### Dual-stack DD sockets

Select AF_INET or AF_INET6 from the supplied byte count, keeping the
existing 28-byte runner ABI. The DD listener adapter accepts 127.0.0.1 and
::1 only. Each accepted or listening descriptor belongs to the existing
socket registry. The application owns name resolution and family selection.
Flow labels and interface scopes are zero.

Both direct profiles passed all six checks in tests/test_linux.py. The
kernel trace includes nonblocking IPv6 connect to ::1. Each family
exercises backlog, ephemeral ports, accept, SO_ERROR, partial writes
under pressure, EOF and cleanup.

### Stopped-copy restore of standalone DD

Local Linux x86-64 evidence for [DD c4e1f0b](https://github.com/mewhhaha/dd/blob/c4e1f0bf972bf86fe84156d5d6abc2f21f774f16/docs/development.md#deployment-size-and-backups)
with its pinned providers (Linux dc6550a, SQLite 603c141, codecs 96d14e9,
HTTPS f529032). Run `./build.sh test-goose-server` and then
`GOOSE_OPT=-O0 ./build.sh test-goose-server`, saving each build separately.
Both suites passed using goosew v2026.6-2 direct memory64 Wasm and
wtime-aot v0.17.0 bootstrapping DD's 97083c2 linker. Both server ELFs
had no interpreter or dynamic section.

| Profile | Wasm bytes | Static ELF bytes | ELF SHA-256 |
|---|---:|---:|---|
| Release | 29,059,668 | 70,495,486 | `21438ffce64d3180411dc2567fa2a9f4dd22fccb3d970adcf64e789460c2a238` |
| Fast | 12,315,950 | 28,526,542 | `d3905915815ba630751d4ab0f90e18b398aec5ad00ecdb8f51771f27c7d70b73` |

A separate uncommitted loopback harness passed this sequence in each
profile. The standard DD suite covers same-directory restart.

1. Use DD's `goose_server_worker.js` fixture and the pinned Linux
   `live_registered.launch` helper with a private temporary directory.
   Deploy worker `w` twice through authenticated `/v1/deploy`. Versions
   `one` and `two` each had a 1 MiB comment, distinct 49,728-byte
   `/asset` and a 36,864-byte private Text module imported and returned
   at `/module`. Save both IDs. Write text and binary KV and advance
   Memory to 2. Stop cleanly and wait for exit 0 and worker cleanup.
2. Copy the directory recursively, omitting only `scriptw-*`. Verify
   file hashes before first launch. Each backup held 21 files
   (2,689,968 bytes) including control, cache and three shard databases
   with WAL and SHM sidecars, plus six SHA-256-checked `dd-object-v1-*`
   files for source, assets and modules. Two compiled artifacts were excluded.
3. Move the original aside and restore the backup into a new directory.
   Verify both admin deployment records, version two and its exact response
   bytes. Roll back to one via `/v1/admin/rollback` and verify the same
   fields and responses again. Scriptw reported two compilations and zero
   hits, then one hit and zero compilations on restart with one still
   active. KV stayed intact and Memory advanced through 3, 4 and 5.
4. Restore another copy omitting only one's source object. Its admin
   readback and rollback both returned 503. Two remained active and
   served the expected bytes. Stock SQLite 3.53.1 on independent copies
   confirmed active IDs, KV, Memory and integrity of all five databases.
   Database integrity alone cannot establish object completeness.

This covers application rollback with the same executable per profile.
Binary downgrade, online snapshots, crash recovery and device durability
remain unverified. Keep a fresh-directory test alongside any future
consumer backup workflow.

## L88 — End-to-end runtime gate

[Performance criteria and reproduction](PERFORMANCE.md) cover the rejected dense-array trial and [stock comparisons](L88.tsv). L87 remains a staged experiment.

## L89 — Staged DD read view

[Runtime contract and reproduction](PERFORMANCE.md#l89--materialize-the-read-view-once) cover direct VM Map construction on read-only snapshots, observable fallback and timing limits. This remains opt-in.
