# Standalone x64 runner reservations

The runner uses the 1024-byte prefix at the standalone program's R15. Globals
start at 1024. The private support frame has a different R15. Its SAVED_CTX
word at 256 points back to the program. The library ABI has a separate layout.

| Bytes, inclusive | Owner and meaning |
| --- | --- |
| 0–383 | wtime core, clocks, output and directory grants, including HW_CAPS_SLOT at 48 |
| 384–391 | wtime ENV_COUNT |
| 392–839 | 56 private-launcher environment pointers, last starting at 832 |
| 840–847 | gl_runtime shared scheduler mapping pointer |
| 848–855 | startup payload address, zero in parent |
| 856–863 | worker ID in low 32 bits and payload length in high 32 bits |
| 864–871 | worker index |
| 872–879 | optional HTTPS vDSO clock pointer |
| 880–887 | optional HTTPS dd_file_equal scratch pointer, 64 KiB out of line |
| 888–903 | reserved padding, including builds with no HTTPS bindings |
| 904–983 | wtime ENVP, PROGRAM, profile, written bytes, thread and owner control, host, fast dispatch, memory length, spare word |
| 984–991 | wtime root grant cache |
| 992–999 | wtime fork state |
| 1000–1007 | wtime retained file buffer pointer since c118bd54, protected on the older pin too |
| 1008–1015 | one feature mask, Linux bits 0–1 followed by HTTPS bits 2–5 |
| 1016–1023 | gl_slot mapping registry pointer, cleared at startup and child restart |

The stock launcher uses all 64 environment entries through byte 903. The
private launcher releases eight words before the first private store can
conflict with argument parsing. Check both the indexed store and its limit.
The wildcard fast path uses the first two words. The registry's active cache
is at offsets 8–31 in a separate mapping. The scheduler calls buffer_set
relative to gl_runtime, so moving a single worker field would break that ABI.

## Change procedure

Keep the archive SHA checks. On an upgrade, review changes under src/aot,
including indirect addresses, instruction bytes, copy lengths and new files.
The digest covers relative names and contents of every .goose file under
that directory. Even unrelated edits require approval of a new source digest.
Use build.context_digest(path) only after review. Keep the two legacy entries
as long as integration/native_build.py or other consumers require them.
The layout-v1 entries cover wtime 708acee, fc96bfa, 1b8ec286 (v0.18.61) and
571fafc5 (v0.18.64, the current archive). The second adds wt_lanes_renew without changing context
access. The third names the remaining literal offsets and can free R13 for
locals, which the installer refuses in modules with a support library. The fourth
adds a SHA bit to HW_CAPS_SLOT and an exception arena of up to 256 MiB behind the
globals. Its other new R15 uses belong to the library layout. The installer
checks the generator bytes for both the original and the indexed-writer checks.
The 56-grant limit stays unchanged.

Validate private emitter operands before writing. This includes the inline
startup and restart instructions, and the SAVED_CTX loads and pointer offsets
for gl_runtime and gl_slot. Keep all four scheduler words consecutive in the
order shown above. A swap with HTTPS scratch would still cover every byte
but would break the scheduler's relative stores.

A packed 32-bit load at GL_WORKER_LEN+4 is valid. A 64-bit load there would
reach into GL_WORKER_INDEX.
The approved operand list applies to the simple single-line private snippets.
It does not interpret arbitrary Goose, follow derived pointers or decode raw
machine instructions. Review these separately. A downstream installer runs
after install_runner_bindings. Its changes are outside the initial digest.
The HTTPS installer must check its emitter and clock hook with
`check_context_uses("https", source)` before writing. Use GL_HTTPS_VDSO,
GL_HTTPS_SCRATCH and GL_FEATURES. Only the integration probe for older
snapshots opts into the legacy numeric operands. Both modes reject 1000.
Run `python3 -B tests/test_context.py` without arguments for the pinned
installer and collision tests.

## Reproduce

Run from goose-linux. WTIME_PIN and WTIME_OLD are clean trees at c118bd54
and b7bbde58. WTIME_NEW is wtime 571fafc5 with the indexed-writer check. HTTPS is
goose-https at 9e1262e. Use trusted checkouts because the tests import their builders.

```sh
python3 -B tests/test_context.py "$WTIME_PIN" "$WTIME_OLD" "$WTIME_NEW"
for opt in -O0 -O2; do
    export GOOSE_OPT="$opt"
    python3 -B tests/context_elf.py
    python3 -B tests/context_elf.py --wtime "$WTIME_OLD"
    python3 -B tests/context_elf.py --wtime "$WTIME_NEW" --stock
    python3 -B tests/context_elf.py --https "$HTTPS"
    python3 -B tests/context_elf.py --wtime "$WTIME_NEW" --https "$HTTPS"
done
```

The native probe checks the last granted key, a denied key, overflow exit 2,
repeated reads larger than the 8192-byte inline buffer, and a worker round
trip in private builds with zero and 56 grants. A launch with 57 grants
must exit with status 2 and no worker output. With HTTPS it checks equality,
a difference in the second 64 KiB chunk and a trailing byte using a seekable
stdin file.
