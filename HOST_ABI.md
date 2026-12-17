# DD native provider boundary

Pinned DD ca6dff2f2a5a09cafd2ce8e27f53ab5fccdcbeae. See SQL_ABI.md
for storage. The table covers all 14 remaining L48 imports in env.
Each input word is i64. A slice takes two words, address then byte count.
I32 is a Goose boolean. An output slice is caller-owned. No raw address,
local handle or observed plaintext may escape its owner process. The
full_dd_native.py test checks the signatures before and after registration.

| Import | Words | Result | Responsibility |
| --- | ---: | --- | --- |
| dd_encoder_new | 1 | i64 | encoding worker creates a codec stream |
| dd_encoder_write | 6 | i64 | handle, input, destination, finish flag, returns size or failure |
| dd_encoder_drop | 1 | void | route cancellation to the stream owner |
| http_perform | 11 | i64 | outbound worker takes method, URL, headers, body, timeout ms, redirect cap, slot |
| http_size | 1 | i64 | size of one worker-local result |
| http_take | 3 | void | index and exact destination, consume once |
| http_authority | 4 | i64 | policy parser takes URL and output, returns size or -1 |
| http_cancel_set | 2 | void | scheduler publishes slot and flag to transport |
| http_close | 0 | void | worker releases its reusable client |
| evp_digest | 5 | i32 | algorithm, input, digest |
| evp_hmac | 7 | i32 | algorithm, key, input, MAC |
| evp_gcm | 12 | i32 | encrypt, tag size, key, IV, AAD, data, output |
| evp_pbkdf2 | 8 | i32 | algorithm, rounds, key, salt, output |
| evp_hkdf | 9 | i32 | algorithm, key, salt, info, output |

## Encoding registered in L51

goose-codecs C48 replaces the three externs at their call sites in
dd_encoding and dd_js_http. The scheduler owns reservation and delivery.
It assigns a rotating integer token tied to connection, TCP handle, slot,
JS stream and coding. Each of two workers owns eight independent codec
states. A single credit in each direction bounds transfers to 48 KiB per
packet. Each job has a 16 MiB ceiling. Only the worker touches the codec
state. Finish and failure retire the state. A stale reply cannot address
the next operation. See C48 for slot exhaustion and cancellation tests.
The staged JS call site compiles. End-to-end JS HTTP service remains open.

## Outbound transport and trust remain unavailable

Match src/platform/http.goose, dd_outbound.goose and host/native/curl.c.
The Linux scheduler must convey cancellation across processes for the 16
slots, wake the blocked transport and wait for result retirement before
reuse. Negative slots have no cancellation callback. The worker owns the
client until close. Return status or -1, then drain slots 0 effective URL
or error, 1 raw headers and 2 decoded body even on errors. No borrowed
slices survive the transfer. The authority check must use the same parser
as the transfer, reject userinfo, malformed input and short destinations,
and include the effective port. Enforce HTTP/S only, redirect policy,
body bounds and timeout through completion.

Handoff to goose-https at 990557104a487c7556cdee3bd8a992030bf999f7
requires a cancellable outbound client with DNS, certificate chain and
hostname verification, deadlines and content decoding. Its existing
session interface alone cannot provide this contract. Fail the link
until independently tested. Never downgrade or disable verification.

## WebCrypto remains unavailable

Match src/platform/crypto.goose and host/native/crypto.c. The calling
executor owns each synchronous operation. Require exact digest and MAC
lengths for IDs 1 SHA-1, 2 SHA-256, 3 SHA-384 and 4 SHA-512. Reject
unknown IDs. Retain native signed-int length and iteration bounds and
positive PBKDF2 rounds. HKDF requires extract and expand. AES-GCM needs
16 or 32 byte keys, 12 byte IV, 4 through 16 tag bytes appended to
ciphertext, exact output size and verified decryption before release.
Reject invalid inputs and wipe temporary unauthenticated output.
TLS record helpers alone do not establish DD's algorithm and tag
coverage. No EVP or curl fallback is linked.

## Joint ownership with goose-https

[HTTPS D27](https://github.com/mewhhaha/goose-https/blob/6d0edcd1cd9a41ae5496d13fb62e2dd403cea5c2/DD_ABI.md)
cross-checks this table at Linux 15dd7e9. HTTPS owns the typed outbound
adapter and trust review. Linux owns spawn, per-slot wakeups, retirement
and the full link. Stage the reviewed adapter in the disposable tree
before full_guest.install. Verify six HTTP removals separately from the
five EVP failures. Require a live scheduler receipt, cancellation in a
blocked transfer, stale-slot rejection, worker close and join. Keep
the managed 61,440-byte reply bound. Do not expand egress, use test
trust roots outside fixtures or assume managed HTTPS covers curl parity.

The WebCrypto provider remains separate. In addition to the native ABI
above, the DD wrapper restricts GCM tags to 4, 8 and 12–16 bytes and
derived outputs to 1 through 1,048,576 bytes. HKDF rejects SHA-1 and
outputs over 255 digest lengths. Require independent negative and
known-answer tests before introducing a binding.

## L54 integration and algorithm inventory

[HTTPS D28](https://github.com/mewhhaha/goose-https/blob/f9ab9f535a07d5db67a6a62ceaa2c7eb476a925d/DD_ABI.md)
now removes all six HTTP imports in the opt-in full link. The typed
worker owns response sinks and transport shutdown. The approved
supervisor must arm the fixture, enforce policy and provide slot events
and generation watch. The full selector never arms it. The separate D28
JS test has its own policy, DNS and TLS fixtures. Keep it separate from
claims of live service.

| Remaining call | Existing source at D28 | Missing DD evidence |
| --- | --- | --- |
| evp_digest | DD dd_crypto SHA-1 and SHA-256, bigmongoose SHA-1 and SHA-2 including 384 and 512 | All four IDs, exact outputs and rejected IDs through WebCrypto |
| evp_hmac | DD HMAC-SHA256, bigmongoose hmac with 160, 256, 384 and 512 bit selectors | DD ID translation, empty and long keys, exact lengths |
| evp_pbkdf2 | bigmongoose kdf.pbkdf2 | All digests, rounds, resource limits and multi-block output |
| evp_hkdf | bigmongoose hmac.hkdf_extract and expand | General info, salt, length and invalid requests outside TLS key derivation |
| evp_gcm | bigmongoose gcm_encrypt and gcm_decrypt, D28 tests/crypto.goose AES-256-GCM vector | General DD inputs and truncated tags. Its decrypt routine requires exactly 16 bytes |

The reviewed bigmongoose source is 2ce0e03cbd2322657769d9fa361d95b899f60367.
This is an inventory, not validation of a WebCrypto provider. Keep
key material and scratch on the calling executor. No substitution
for required tag lengths, no unauthenticated plaintext and no success
for an unsupported operation. Require an independent oracle before binding.

L55 pins [the HTTPS registration and stock WebCrypto inventory](https://github.com/mewhhaha/goose-https/blob/a8d46e9d831c6124d798c6377eb02ffaaefc8994/DD_ABI.md).
HTTPS owns all five pending provider adapters. Linux checks their exact
missing signatures until the provider and DD failure semantics are tested.
The six HTTP bindings remain unarmed in the full server selector.

## L57 provider boundary

[HTTPS D33](https://github.com/mewhhaha/goose-https/blob/3042625254846eb3784cf3823b240fa482407457/DD_ABI.md)
supersedes the L54–55 missing-provider inventory. Require its pinned
registration scripts and their strict signature gates. The ordinary
full link uses register_evp.py. Only --exercise-js selects full_js.py,
the fixture observer and the externally supervised admission tests.
No fixture root, authority, test observer or DNS service belongs in
a release. Keep the provider's resource restrictions and unsupported
operations explicit. Independent security review remains outstanding.
