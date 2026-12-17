# DD SQL handoff to goose-sqlite

Target [DD ca6dff2](https://github.com/mewhhaha/dd/tree/ca6dff2f2a5a09cafd2ce8e27f53ab5fccdcbeae).
[The inventory](integration/sql_abi.tsv) gives the 22 mandatory imported
functions, positional arguments, return types and owners. Every argument
is i64, including both members of a memory64 slice. The import namespace
is env. Empty result signatures mean void. In both profiles L23 checks the
emitted module's type and import sections against the catalog and the
source declarations. This tests the consumer boundary only. No SQL
symbols are provided by the private linker.

Read [sqlite/host.goose](https://github.com/mewhhaha/dd/blob/ca6dff2f2a5a09cafd2ce8e27f53ab5fccdcbeae/src/sqlite/host.goose)
for the actual binding and retry protocol and
[the stock oracle](https://github.com/mewhhaha/dd/blob/ca6dff2f2a5a09cafd2ce8e27f53ab5fccdcbeae/host/native/sqlite.c)
for the semantics below. Never load this C code into a candidate.

## Ownership and failure

* sql_open returns a positive opaque database ID or −1. Reject an empty
  path or embedded NUL. The reference creates parent directories as needed
  and opens read/write, create, full mutex, with a 500 ms busy timeout.
  DD's dd_db_open then executes WAL, synchronous FULL and foreign_keys ON
  pragmas, closing on failure. Preserve the caller's file permissions.
  dd_db_checkpoint requests a TRUNCATE checkpoint on main.
* The scheduler lends a writer to one execution thread at a time, through
  transaction completion. sql_prepare returns a positive borrowed statement
  ID or a negative error. Reject empty, oversized (above INT_MAX) and
  NUL-containing SQL. The reference prepares the first statement using
  persistent mode. A 64-entry direct-mapped cache compares exact SQL and
  finalizes a colliding entry before replacement. Cache identity is internal.
  End each borrow exactly once via sql_finish even after bind or step failure.
  Finish resets the cursor and clears bindings. It does not close the database.
* sql_parameters is the bind count. Parameters are one-based. Bind tags
  0, 1, 2 encode NULL, signed integer and raw binary64 bits. Tags 3 and 4
  use copied UTF-8 text and blob bytes (empty differs from NULL). The stock
  implementation rejects lengths above INT_MAX. Caller buffers expire on
  return. sql_columns gives the column count, with zero-based indices.
  sql_next returns 1 for a row and 0 at DONE. sql_type uses those same
  five tags. sql_number returns integer or double bits. sql_size counts bytes.
  sql_copy requires the exact writable size and valid source. DD skips
  copying zero-length values. All row views expire on the next step or
  finish. sql_changes reads the connection's most recent DML change count.
* SQLite primary result codes map OK to 0, BUSY/LOCKED to −2,
  CONSTRAINT to −3 and other errors to −1. DD retries prepare/step
  conflicts up to eight total attempts with 5, 10, …, 35 ms sleeps.
  DD maps other failed prepares and bind failures to −1. It rolls back
  partial output to its starting offset on failure. Do not retry constraints.
  Query output starts with little-endian u32 row and column counts,
  then row-major u8 tags with 8-byte numeric payloads or u32-prefixed
  bytes. db_batch adds a u32 byte size per result and requires exactly
  one change from non-final write statements.

## Independent observer and scheduler

* The event loop opens sql_observer once per file-backed shard. It returns
  the same owner ID on success, −1 on failure. A distinct read-only full
  mutex connection owns a persistent PRAGMA data_version statement.
  Compare versions on this observer only. sql_version returns −1 when
  writes are registered, its try-lock fails, or stepping/resetting fails.
  Treat −1 as a cache miss. Never block a reader on the writer connection.
* Register sql_pending_write(+1) before scheduling a write and decrement
  after completion, including cancellation. The *separate* atomic Memory
  counter receives two times sql_memory_pending(delta) per registration.
  Its low bit is the local read pin. Only try_pin may change exactly 0 to
  1. It returns boolean success. The scheduler registers before testing
  sql_memory_pinned, preventing a reader from bypassing queued work.
  The pin owner calls sql_memory_unpin once. It subtracts one and returns
  whether queued users need notification (old value greater than one).
  A transferred pin belongs to the receiving scheduler. See
  [dd_scheduler.goose](https://github.com/mewhhaha/dd/blob/ca6dff2f2a5a09cafd2ce8e27f53ab5fccdcbeae/src/dd_scheduler.goose)
  and scriptw/storage.goose for the distinct release and notification paths.
* Join lanes, drain pending work and pins, end statement borrows, then
  dd_db_close finalizes cached statements and the version statement,
  closes observer and writer and invalidates the ID. Never put host
  pointers in process queues. Use one owning service with generation-checked
  references or a verified shared runtime. A copied descriptor alone cannot
  preserve transaction, cursor, observer or pin state.

## Next acceptance gate

Run the original db_run and db_batch on a disposable DD control schema
through a Goose-owned statement implementation. Compare typed binary
rows, schema changes, retry, constraint, reset/rebind, transaction rollback
and TRUNCATE against stock. Then interleave a second writer and a pinned
read with cancellation, comparing the observer miss and wake transitions.
Keep reservation ordering visible in these tests. L25–26 are immutable
backup gates. Neither exercises this live ABI. Use goose-linux for the
file, lock, shared mapping and poll layers. Keep SQL interpretation,
statement lifetime and data_version semantics in goose-sqlite.

## L36 — opt-in same-memory read owner

`GOOSEW_DAEMON=0 GOOSE_OPT=-O2 python3 integration/test_sql_owner.py ../goose-sqlite`
and the -O0 equivalent use SQLite
[2bb7bbe](https://github.com/mewhhaha/goose-sqlite/tree/2bb7bbe4db518ec5ca0e2b5360866fad23d6e736).
Our staged fixture removes all four write, three checkpoint and one control-init opt-ins. Its scripts/dd_link.py
supplies typed forwarding and the three memory64 address and copy
intrinsics. It consumes this project's current pager and runner. The
build compares the catalogs, checks provider and consumer signatures
before binding, rejects residual SQL imports in the scoped Wasm and
audits compiler inputs and ELF independently. The raw scoped entry uses
the real DD sqlite/host.goose and storage functions. There is no pointer
exchange between distinct linear memories.

On a stock WAL shard using DD's six DDL statements, test a 64-bit floor,
bound Memory versions including embedded NUL text, copied parameters,
a mutable stock writer under a pinned statement, 34 connections, invalid
statements, cross-owner and recycled handles, and descriptor and mapping
release before process exit. The stock oracle alone mutates rows. Also
compare main and WAL bytes around read/error calls and finish with stock
checkpoint and integrity checks.

The 22-function registration includes sql_observer, sql_pending_write
and sql_version. Run DD's actual sampling, capture and release paths
against a separate stock connection. Check rollback, overlapping pending
writes, cancellation, external commits, underflow and token retirement.
The guest remains read-only. No observer IDs or native addresses cross
process boundaries.

Use integration/sql_registration.py as the trusted boundary. Call
build(work, checkout, src) to check both artifacts against the pinned
provider and catalog. Call register(work, tree, elf) in the same staging
process for a fresh DD tree. Run link(work, tree) in the isolated builder
with that archive's scripts on the import path. The sibling owns the
typed forwarders, intrinsic lowering, import relocation and SQL behavior.
Linux supplies its audited runner and pager. L23 checks raw DD separately.

L36 additionally checks exclusive Memory pin acquisition, denial of a
second pin, two waiters, cancellation, release with a waiter, reacquisition
and release without a waiter. A checkpoint request must fail under the
read-only policy. Successful writes, quiescent state-shard checkpoints
and contention beyond this serialized model belong to the sibling's
own tests. The registered symbols do not imply arbitrary SQL support.

## L37 — remaining full-server imports

Run `python3 integration/full_dd_owner.py ../goose-sqlite` for the L37
control without the native guest driver. Use L48 for the composed gate. It currently exits nonzero. The paired CI diagnostic uses
`--check-blocker` and requires the precise failure below.

Stage the L36 forwarders in the full prepared Scriptw tree. Lower the
three memory64 intrinsics with the pinned sibling's relocator before
invoking wtime's Linux linker. Require all 22 typed providers, no residual
SQL, completion or memory helper imports and no ELF. L39 supplies both
notification functions. L41 handles fused math. L42 implements guest interruption and CPU affinity.
The next unresolved import is `env.dd_guest_reset(i64,i64,i64,i64) -> i64`. Any drift fails the diagnostic. DD's control
schema, publication transactions and recovery are tested separately in L40 and L43.
Full-service publication still needs a unified server and shared ownership.

## Control database handoff

L40 uses the L36 registration and the sibling's original control
operations with both grants enabled only in deployment and disposable-cut.
At 2bb7bbe the live control WAL opens, executes the mode pragma and
supports the pinned control statements including the ten-parameter save.
This supersedes the f47ab55 rejection. Reuse the provider's existing
typed functions and follow [its v1 ownership contract](https://github.com/mewhhaha/goose-sqlite/blob/2bb7bbe4db518ec5ca0e2b5360866fad23d6e736/LINUX_ABI.md).
Never copy handles across processes. Each new request uses a fresh
serialized owner. Verify committed identity on a new connection after
any interrupted reset. Only the original DD result frame crosses the
process boundary.

| DD entry | Required behavior |
|---|---|
| init_control_schema | Create or validate deployments, active_deployments and deploy_tokens |
| ctrl_save_deployment | Atomically insert deployment history and upsert its active pointer, with rollback on error |
| ctrl_rollback | Check the deployment ID and worker pair, then update only that worker's pointer |
| ctrl_load_active_deployments | Left join active pointers to history and deliver nine typed columns, including nulls |

Do not remove the active-ID check, substitute successful no-ops, or
route around the owner through the immutable backup reader. Full integration still needs cache and shard provisioning and
reconciliation across unacknowledged commits.
Full DD path resolution also needs a safe directory capability for
nested storage paths. L40 tests a single basename in a preopened directory.

L48 uses the same read-only registration and exact 22 signatures with
the private native driver. Local observer cache hits are disabled in the
staged process selector. The event loop remains responsible for SQL and
the worker must yield on reads. The registered worker test has no SQL
traffic. Bring a real KV lookup, Memory release and cancellation through
the scheduler before claiming cross-process observer parity.

L49 extends the original L48 probe with two completed Scriptw KV reads
and one expired continuation. The scheduler passes an observer token
to the submitter. Only the expected Memory revision survives encoding
of ScriptTask. The parent alone samples the observer and reads the
shard. See [the live WAL test](SPEC.md#l49--suspended-kv-reads-and-deadline-isolation).

## L50 — storage-aware owner registration

The current pin is b7a3c7bb77750ef1b9fb60545cf27a4fcdf778b9.
Archive scripts/dd_cache_stage.py and tests/dd/cache.goose with the
existing provider. Review the four explicit startup grants and remove
the disposable-storage entry together with its entire function before
building the read and control selectors. Reject capability count drift.
No L40 or worker path can inherit the combined storage grants. The DD
cache and shard provisioning tests belong to the SQLite project.

## L52 owner handoff to SQLite

In the registered probe only, integration/registry.py changes the
storage of the three 34-slot arrays in b7a3c7b. Goose serializes all
reachable globals at spawn. The empty fixed registry alone exceeds the
256 KiB startup limit. Keep pool, writes and results initially empty.
On first access to a new slot, append one of each during open before
borrowing any field. Keep LIMIT at 34 and search initialized slots only
for database and statement IDs. No change to the SQL plan, ABI, pager,
write grants or the separately built SQLite tool. Never fork a storage
worker from a parent with open registry entries. Prefer a sibling-owned
lazy registry once it has equivalent lifecycle and contention coverage.

The owner opens after spawn. The scheduler sends copied SqlJob bytes
with db zero and the four-part Ticket. A Delivery returns SqlDone with
the same ticket, a sampled version and an abort discriminator. The
observer, pin and active lease stay inside the process. Never infer
multi-shard commit, isolation across a concurrent writer during a batch,
or post-sync reconciliation from this read-only test.

## L55 scheduler handoff

Use the [0febbd8 owner](https://github.com/mewhhaha/goose-sqlite/tree/0febbd826e4d1073704b38f09e74f9db339af36f)
for stamped inboxes and reconciliation. One generation owns the queue
namespace. Match lane, serial and connection handle before delivery.
Disconnect after dispatch marks a draining lease. Only its completion
frees the lease. Discard cancelled data and retire the native wait, fuel
and scheduled read before reusing that slot. The independent Memory pin
must remain unavailable throughout cancellation until result retirement.
A dead process worker invalidates all queues in this generation, including
work on surviving shards. Reopen and compare both possible revisions
without retrying the write. See L55 for the limits of supervisor recovery.

L56 stages the pinned `dd_mutations.py` and `dd_stock.sh` from the
same SQLite archive as the owner. Linux replaces the trace's two
direct cancel calls with checked socket resets. Keep the provider's
group validation, WAL cuts and stock comparisons intact. In particular,
never treat unavailable evidence after sync as permission to retry.
See SPEC.md for the different live and first-owner expectations.

## L58 full-server rollback handoff

The pinned DD ca6dff2 function rt_rollback in src/dd_worker.goose
reads one deployment **before** ctrl_rollback. At SQLite 6a6615b
the following exact lookup is missing from sql_owner.goose plan().

```sql
SELECT worker_name, deployment_id, source, config_json, assets_json, server_modules_json, asset_headers, temporary, expires_at_ms FROM deployments WHERE deployment_id = ?
```

Preserve all nine fields in order, null headers and expiry, row absence,
worker identity and temporary expiry. The active list and detail projection
have different selection or column semantics. Linux exercises the actual
POST /v1/admin/rollback and requires the original deployment ID on success.
Test the subsequent ctrl_rollback write, public route and independent
stock reopen. Until then the endpoint returns HTTP 500 with
`failed to load deployment`. No database substitution or direct update
is used. Earlier ctrl_rollback coverage remains a narrower result.

L59 consumes SQLite 8fa7fe63c8d2020500cadd0c72423470145920b8 for the
exact historical lookup above. Require the actual authenticated endpoint,
durable active ID, preserved source records and restored public response.
Retire the temporary rollback-failure expectation.

## L60 process-local state directory

The DD server supervisor provisions `state/shard-12.db`. Its worker
must open that same existing file with no create, initialization or
checkpoint capability. Opening a bare leaf at the preopen root produced
HTTP 500 on the first public Memory read. The persistent test stages a
directory selector at SQLite's open boundary, uses the existing nofollow
relative directory primitive and retains the owner's normal attach and
close paths. The durable provider API should accept a validated shard
index and read/write mode for this existing-only open. Keep catalog
creation separate. No connection or statement ID may cross a process.

## L63 live writer evidence

L63 calls the pinned owner's `reconcile_group` from a new read-only
connection after joining the writer. The dispatching process retains
the exact request and its shard floor across the commit. It validates
the original JSON command key and result and supplies the same entity
identity DD used to route the job. An ambiguous or missing receipt
never authorizes a write retry. Grouped failures currently quarantine
the shard. Extending the contract requires individual saved receipts
for the exact admitted group, including rejected entries and replays.

L64 uses [SQLite's existing shard API and overflow handoff](https://github.com/mewhhaha/goose-sqlite/blob/e4ea4e3967176015a63e4f3bede4fece5210f8de/LINUX_ABI.md#control-overflow-handoff).
State opens pass the full state/shard-NN.db path under the matching
executor_shard grant. Only the supervisor provisions a new catalog.
The earlier SQL owner source rewrite is removed.

## L66 persistent SQL lane ownership

In the registered persistent test, a lane supervisor owns the exact
dispatched job and version floor until the child seals the result or
is reaped. The child consumes its own kernel queue and executes DD's
batch. It opens and closes each local owner in that process. Neither
the DD event loop nor any sibling ever receives its connection.
A fresh dispatcher inherits no live SQLite slots from its supervisor.

After loss use the same L64 pin and a new existing-only reader. L65
supersedes the original grouped quarantine policy for provable groups.
Supply ordered worker, binding, entity, idempotency key and serialized
result bytes for every admitted command. Only Prior permits reuse at
the old floor. Only Published permits advancing by the full group.
Fail the affected requests even then. Partial or unavailable evidence
quarantines that shard. This protocol does not resolve ambiguous KV
writes or distributed writers.

## L69 single-key handoff

The event loop retains the acknowledged tuple and proposed put before
DD consumes its pending input. After fencing the worker, open a fresh
read-only shard owner and call `ddsql::reconcile` with the exact key,
prior and proposed revisions. The event loop keeps its connection out
of the worker. The result controls floor advancement, never a fabricated
success. Close the new reader even on divergent evidence unless the owner
already invalidated it. See L69 for the bounded subset and fixtures.
Missing receipts, deletes and groups need independently validated
provider evidence before this can cover them.

## L74 Memory snapshot handoff

Use `integration/memory_contract.py --export /absolute/path/to/stock/dd_server /new/disposable/directory`
with the stock DD digest from integration/test_handoff.py and the
SQLite 3.46.1 environment from the pinned SQLite scripts/reference.sh.
The destination must be absent. The script generates synthetic data
locally. Do not publish generated catalogs. For the real paired check
use the README L73 command in both profiles. The generator and check
share the same fixture function. The read test pins 33 WAL frames in a
copy and releases all readers before stopping the server.

Read `compact/data/state/shard-12.db` and `default/data/state/shard-12.db`
with parameters ("w","M","73"). Stock integrity succeeds on both. They
have the same Memory roots, with one internal and 51 leaf table pages,
one internal and six leaf primary-key index pages. The compact file is
69 pages here, below the image cutoff. The large file adds unrelated
KV rows and occupies 230 pages. The compact Scriptw point request
requires successful ordinary open, schema and floor checks before the
existing point query. Do not special-case a leaf-only root.

The default runtime uses DD ca6dff2's synchronous js_bridge op 5 and
state_mem_load_snapshot_json projection (see the exact QUERY constant in
integration/memory_contract.py). Require the revision row with SQL NULL,
integer max_version and SQL NULL, followed by all 1000 live text keys in
BINARY order, original structured BLOBs and v1 encoding. Exclude the
tombstone. An absent entity yields only (NULL,0,NULL). Keep revision
and all rows under one snapshot. DD emits the revision as decimal text
and copies the rows before releasing the statement. The JS callback
materializes the complete Map. A capped Scriptw page cannot stand in
for this query.

The stock callback checks repeated k1000, two missing values including
the tombstone, reverse prefix listing, zero limit, full row count, expired
handles, synchronous-only callbacks, exception propagation and a second
read. Require the same result twice with the public listener healthy.
At 5ab7253 the default request reports memory snapshot load failed and
the compact point request reports Memory operation failed. Successful
stock controls and explicit candidate errors do not establish parity.
The SQLite owner owns both storage corrections. Update the expectations
only after the actual candidate returns the validated stock results.

## L78 signed Memory replies

SQLite 70ae376246e96d94dfb29328c77e045690e1e339 owns the split-tree
admission and full snapshot projection. No second pager or replacement
SQL is needed in Linux. The old snapshot call reached js_send_answer
with more than 64 KiB. A failed qput assertion closed the connection.
The disposable server now frames op 5 replies through the original typed
answer inbox. JS still receives exactly one owned string for each call
and sees the original null result on storage error.

The sender has one blocked consumer per slot. A request serial lives
in the worker and accompanies each chunk on that private inbox. The
consumer checks slot, serial, operation, declared size, offset, kind
and exact chunk length before publishing any JS value. Both sides must
belong to the same live isolate. A dead worker with stale queue state
still requires the existing process recovery policy. The serial does
not support live replacement of a JS process on a dirty inbox.

The SQLite allowance is 524288 projected text and BLOB bytes including
keys and encoding, with 1024 live entries. Escaping can expand one byte
into six ASCII bytes. Allow at most 32768 more bytes for object syntax,
separators and a decimal revision. One result therefore occupies at most
3178496 bytes across at most 52 chunks of 61440 bytes. This stays within
the depth of 64 and existing 65536-byte record limit including headers.
No mark or SQL statement is retained by the queue. Peak VM allocations
and mixed traffic at the theoretical upper bound remain unverified.

## L79 through L81 handoff

SQLite 80d881be842827508e49fe9587f4e00c6d9c0988 is installed without
the sibling's old integration patch. On the optional synchronous list
path only, the executor calls begin_reads_v1 with the positive JS slot
instance and pairs the issued token with that original instance in
end_reads_v1. Only 1 permits delivery. A zero result drops the answer.
Negative results are fatal to that executor. A snapshot uses DD's
ordinary statement lifetime and completes all storage work before
framing. No pager state, token or database handle crosses the queue.

In L81 explicit generation and origin fields replace L80's overloaded
kind and id. They carry the trusted worker instance and original stream
ID through the host RPC and every op 5 reply, including rejection. The
existing num field remains the RPC serial. A terminal null is empty and
identifies the next expected offset. The receiver drops the entire
prefix. Other requests retain their pins. A replacement may reuse the
inbox only after the old worker finishes and joins. A list must have
a live owner at scope release. No reader prefix survives unlock.
