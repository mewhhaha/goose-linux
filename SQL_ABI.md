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
[f47ab55](https://github.com/mewhhaha/goose-sqlite/tree/f47ab55020ef2db6bbd4a56a2eca4346291d6ba7).
Our staged fixture removes both write opt-ins and checkpoint authorization. Its scripts/dd_link.py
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

Run `python3 integration/full_dd_owner.py ../goose-sqlite` for the strict
release gate. It currently exits nonzero. The paired CI diagnostic uses
`--check-blocker` and requires the precise failure below.

Stage the L36 forwarders in the full prepared Scriptw tree. Lower the
three memory64 intrinsics with the pinned sibling's relocator before
invoking wtime's Linux linker. Require all 22 typed providers, no residual
SQL, completion or memory helper imports and no ELF. L39 supplies both
notification functions. L41 handles fused math. L42 implements guest interruption and CPU affinity.
The next unresolved import is `env.dd_guest_reset(i64,i64,i64,i64) -> i64`. Any drift fails the diagnostic. DD's control
schema, publication transactions and recovery still need behavioral
coverage with the same owner before enabling live persistent deployments.

## Control database handoff

L40 uses the same SQL registration as L36. The owner at f47ab55 opens
a live stock WAL through sql_open. DD's dd_db_open first executes
`PRAGMA journal_mode=WAL`. Prepare succeeds, but sql_next returns -1.
The Plan.Wal read path in sqlite/sql_owner.goose requires a state
shard layout. A DD control database has a different schema. Generalize
WAL-mode reporting for verified control images while retaining the
state-shard checks for Memory, floor, checkpoint and KV operations.

The following operations remain unsupported even after an isolated
raw open. The harness extracts their exact SQL from pinned dd_storage.
The consumer also needs a deployment insert with **ten** parameters.
Review the owner's seven-parameter storage before enabling this path.

| DD entry | Required behavior |
|---|---|
| init_control_schema | Create or validate deployments, active_deployments and deploy_tokens |
| ctrl_save_deployment | Atomically insert deployment history and upsert its active pointer, with rollback on error |
| ctrl_rollback | Check the deployment ID and worker pair, then update only that worker's pointer |
| ctrl_load_active_deployments | Left join active pointers to history and deliver nine typed columns, including nulls |

Do not remove the active-ID check, substitute successful no-ops, or
route around the owner through the immutable backup reader. The final
consumer must handle empty database creation, WAL recovery, interruption
before commit, commit before response and restart from committed state.
Full DD path resolution also needs a safe directory capability for
nested storage paths. L40 tests a single basename in a preopened directory.
