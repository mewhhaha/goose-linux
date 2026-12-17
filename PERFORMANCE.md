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
