# Contributing to goose-linux

Plan each change at two horizons. Record the immediate deliverable and the
long-term interface, together with the test that permits the next step.

* **Near term** — maintain a reproducible Linux x64 build and syscall contract.
  Require single-rounding fma and fmaf against stock libm in both profiles. Keep the portable integer path as a reference for future CPU specialization.
  Exercise temporary DD package replacement and isolated interpreter and native requests with poll, worker cancellation,
  wakeups and bounded teardown. Test stable read-only and writable pager handles and byte-range locks against stock SQLite.
  Verify shared-region growth, bounded copies, lifetime and barriers against a live stock WAL index.
  Restore both interpreted and native DD fetch workers from an offline SQLite backup.
  Run DD executor deadlines in the host and test actual interpreter calls, owned Scriptw queue transfers, deadline interrupts, process-pool recovery and joins.
  Test bounded startup captures independently of steady-state queue limits in the real DD HTTPS transfer pool.
  Exercise TCP credit, deadlines and generation checks with real Scriptw workers.
  Require clean worker joins after normal shutdown and bounded test supervision on assertion failures.
  Run DD public routing and the poll loop with the real compiler and suspended guest. Test persistent route selection separately.
  Compare offline control snapshots across real stock DD deployment and rollback. Keep live SQL execution in goose-sqlite.
  Check full SQL imports against the actual emitted module. Profile the restored guest before optimizing its execution boundary.
  Exercise the real Goose SQLite memory64 read owner on live stock WAL. Test observer invalidation under contention. Check all 22 signatures and serialized Memory pins. Keep server writes and checkpoint authorization off. Use the L40 writer only on disposable control catalogs. Prove first creation without stock seeding and recover sidecars through the pinned provider. Preserve the original restore frame when moving committed routes into the event loop.
  Keep the eight DD interrupt words per generation. Check CPU masks from the kernel and require executor-local handle ownership before extending the guest ABI.
  Exercise dirty-tail regrowth and cross-request isolation with executor-local IDs. For full DD, acquire stores in the destination executor and verify eviction and interleaved lanes before enabling registration.
  Retain the L47 shared-core tests while closing full DD registration. Keep acquisition after dequeue and reject stale evictions. Verify post-fork cold loads and transaction borrowing before declaring parity.
  Keep the L48 registered consumer probe separate from the strict full-server gate. Route storage misses to the SQL owner. Never inherit observer borrows in process workers. Require real HTTP, crypto and encoder ownership before running that ELF.
  Preserve L49 live KV continuity, expiry and observer isolation. Extend to Memory read grants and the real batch dispatcher before claiming transaction parity.
  Keep L50 storage initialization grants separate from the control and read builds. Route encoder state to one executor per response and retain explicit link failures for absent HTTP and crypto services.
  Verify standalone signal ownership in the real DD poll loop. Keep process termination separate from request interrupts and generation drain.
  Test the native Scriptw driver on DD compiler output under matched load, with stamped resumes and interruption evidence.
  Test restored native routes, socket resets mid-execution, stale generations and worker teardown. Profile cold compilation separately from warm calls.
  Use the same completion binding in every staged event loop. Exercise saturation and both sides of the drain/scan race before changing notification behavior.
  Stage immutable native DD generations, pause accept only at handoff and drain the prior loop. Require committed IDs from L43. Keep frame ownership and replay checks when moving the private test controller into the full server.
  Keep the audited host selector shared with private negotiated-stream tests. Do not fork the native linker for codecs.
  Keep private linker extensions shared with HTTPS. Preserve the baseline DD checkout.
* **Long term** — own the shared typed descriptor and lifecycle layer. Keep
  wtime's private imports in one boundary per service. Port an additional ABI
  only with an independent runner and consumer parity tests. Leave HTTP policy,
  queue ownership, journal ordering, generations and guest authorization to consumers.
  Preserve cancellation semantics through future native continuation and shared-thread support.
  Keep the native bridge conformance probe separate from public worker admission. Require affine handles, checked wakeups and terminal cleanup before joining the paths.

Choose small tested parts of that design. If a shortcut duplicates work, delays
the durable path or needs replacement, implement the durable part directly and
explain why in the change. Never fake an import or silently select C. Follow
[SPEC.md](SPEC.md), update the evidence matrix, and run both direct-Wasm profiles
through wtime-aot. Keep deployment and upstream changes outside this repo.

This is a greenfield project. Re-architect freely, break internal APIs and
delete superseded code whenever that reduces long-term effort or maintenance.
Discard provisional scaffolding and compatibility shims when they no longer
serve an external contract. Preserve the relevant protocol and codec standards,
consumer behavior and mandatory direct Goose AOT path. Update the specification,
tests and consumer fixtures alongside internal changes.

Checkpoint continuously. After each coherent tested increment, commit and
push directly to main of private mewhhaha/goose-linux, then compare the remote
SHA with local HEAD. Preserve the local commit and promptly report a blocked
push. Never force-push, overwrite others' work, publish private data or
secrets, or push to DD, Pen or wtime.

Follow HOST_ABI.md for L51. Keep the strict gate closed through the
outbound and WebCrypto handoffs. Next route real batched state reads and
Memory cancellation to a storage owner, then use that same protocol in
the scheduler. Never copy a local database or statement token into a job.

Keep L52's per-process lazy registry and stamped replies. Next exercise
Memory through compiled callbacks and preserve cancellation across
disconnect. Extend to concurrent shard owners only with exact reply
demultiplexing. Coordinate registry changes with goose-sqlite. Follow
HTTPS D27 for managed transport. Keep WebCrypto independently gated.

Carry L53's cancellation-before-commit test into real scheduler work.
Distinguish a safely retired lease from an uncertain durable commit.
Require independent reopen evidence before resolving the latter.

Use the L54 lazy SQLite registry directly. Exercise concurrent shard
cancellation over real sockets and reconcile uncertain writes in a
fresh generation. Retire the whole process on failed queue ownership.
Keep the D28 HTTP selector opt-in and the five WebCrypto gates independent.

Keep L55's socket reset, half-close, stale continuation and process-loss
checks when extending the selector to compiled Memory mutations. Use
goose-sqlite's actual callback owner and reviewed HTTPS WebCrypto bindings.
Move the verified ownership rules into the DD event loop with durable
intent recovery and generation-scoped native continuations. Avoid a
second service implementation around the disposable barriers.

Keep L56's two socket leases and all seven stock mutation comparisons
when connecting the SQLite project's compiled callback owner. Replace
the staged command producer at that boundary. Keep delivery, worker-loss
detection and teardown here, and keep recovery semantics in SQLite.

Use L59–64 for authenticated warm rotation, deployed Memory and admitted
JS. Keep L64's exact overflow history, above-limit rejection and warm-key
checks with the same verified SQLite owner. Keep the ordinary deployment
path separate from TLS interruption tests. Keep the paired JS, persistence and
stock integrity checks on one unchanged static binary. Keep L63's SIGKILL cuts
and extend live evidence checking to complete command groups. Measure
fork and recovery costs before changing the supervision boundary.
Keep queue-owner death fatal until lock and publication recovery are
demonstrably safe. Coordinate
an existing-only state directory API with the SQLite owner. Keep the
two-phase catalog and reader grants distinct and test descriptor lifetime.

Longer term, lift the admission pause with supervised generation handoff
only after proving the same ownership, lease and old-response guarantees.
Never bypass signed admission or inherit test-only authority in service.

Preserve L66’s four independent SQL inboxes and one credit per lane.
Exercise grouped recovery, idle replacement, drain and socket ownership
after every transport change. Next extend live KV recovery and four-lane
saturation semantics before expanding authority. Keep recovery evidence
independent of provisional reply bytes. Prove outer supervisor loss and
the same ownership contract for each remaining queue before broadening
reliability claims. Never repair an abandoned lock by clearing it.

Maintain L67's evidence-only standby activation and the distinction
between native clone joins and adopted child cleanup. Keep cold launch
authority separate from runtime guest handles. Extend replacement capacity
only via a clean launcher with measured limits and a verified drain path.

Keep L68's keep-alive and busy-rotation cases. Future overlapping
publication needs immutable generation ownership for code, controller
state and per-socket callbacks. Never recycle a handle with live jobs.

Keep L69's stock conflict and unknown-write controls. Next exercise
four-lane saturation with concurrent shard loss. For additional KV
shapes agree on SQLite-owned evidence and preserve explicit storage
failure on unknown reads. Never turn an unavailable read into a miss.

Keep L70 on exact archived revisions. Exercise ordinary deployments
through the providers' admission APIs from the Linux-owned client.
Retain negative controls for authority and storage separately. On a
provider update run the paired workflow and record the actual revisions.

Keep L71 transfer private to the trusted host. Preserve the exact-parent
join test and control socket isolation when evolving the SQL service.
Require separate evidence for a new kernel ABI or a threaded launcher.

Keep the L72 no-capacity cases and ordinary keep-alive peer. Preserve
the original provider tuple as the matched control on pin refreshes.
Compare end-to-end base and WAL costs separately. Long term, require
bounded admission, liveness and an independently recoverable owner for
every queue before removing the process-worker restrictions.

For L73 retain the L70 tuple as control, validate stock results before
reading timings, and keep trace and latency runs separate. Preserve the
one-frame and pinned 33-frame fixtures. Coordinate the compact layout
and default JS snapshot gaps with the SQLite owner. Any future reduction
in WAL scans must preserve generation validation, end marks and revision
ownership. Never trade read consistency for a timing or byte budget.

Keep the single family-wide transfer credit and exact joins when replacing
a failed launcher. Prove liveness on existing client connections and keep
the clean fork boundary free of databases, listeners and client sockets.

Compare L77 ordinary and synchronous scoped reads separately. Keep the
L70 control fixed. Hand off compact tree correctness and snapshot queries
to the SQLite provider. Do not retain marks across a yield or request.

Keep DD JS reply framing local to the staged consumer until its queue
ownership and cancellation can be reviewed upstream. Do not widen the
kernel queue or replace a full Memory snapshot with a point operation.
Use the owner projection budget and verify escaped bytes separately.

Use scope v1 with the executor's original generation and token on all
exits. A cancelled or retired read cannot publish bytes. Keep tests for
delivery after actual worker replacement and stock WAL reset. Never
carry outstanding reader marks into an asynchronous transfer.

Retain the real socket reset and nonempty WAL checkpoint tests whenever
changing DD op 5 or scope delivery. Require L81's overlapping abort
and waitUntil checks after any interpreter scheduling change. Capture
the subscriber at registration. Never guess from the current resolver
or retire a sibling to simplify cancellation. Next prove bounded drain
under continuous new admission and verify timer/stream identity through
each additional callback source. Long term, expose the same lifetime
contract to reviewed native continuations. A shared queue with an
abruptly lost owner remains fail-stop.

Keep L82's production-free four-arm comparison reproducible and time the
ordinary owner path before changing I/O. Share measured base and WAL reads
with goose-sqlite. Long term, move verified VM improvements into their
owning consumer only with separate authorization. Keep leases local to
synchronous operations and remove staged copies when the owner catches up.

For L83 keep the one-frame series independent from the 33-frame charts.
Include mapping spans as well as read calls when comparing providers.
Measure guest parsing and request-local transfer separately before
changing ownership. A provider re-pin for release still needs the full
lifecycle and persistence gates, independently of any benchmark result.

For L84 keep JSON and UTF-8 behavior observable to the JS caller, test
small and large snapshots, and compare the same pager across both builds.
The staged parser belongs in DD only after separate authorization and full
VM validation. Prefer a single upstream grammar over any long-lived fork.

Keep L84 as the staged comparison. L85 sharing increased 1000-field
tail latency in both profiles. Next separate VM object construction
from string decoding using the same snapshots. Preserve full parse,
GC, reviver and property behavior. Coordinate SQL row costs with the
provider and let DD own adoption of any interpreter changes.

Use L86 only to measure guest work. Require the exact 3002/2997 member
counts separately from HTTP timings. Keep the L84 control, stock behavior
and negative check. Before changing the DD VM, require consumer-owned
language and GC validation and repeatable whole-request improvement.
Coordinate projection and bound-query costs with the SQLite owner. No
provider or default change follows from a faster isolated measurement.

Use the [per-workload runtime gate](PERFORMANCE.md) for all performance changes. Keep stock losses visible.
