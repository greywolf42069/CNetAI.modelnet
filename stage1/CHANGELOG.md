# Protocol changelog
## v0.6 (2026-12-17) — gate: persistent serving node; NAT unmeasured, blocks 0.9
Gate criteria published in GATES.md (0.3/0.6/0.9/1.0; no skipping).
Persistent Go slice store wired into the node (ingest/fetch/serve
real bytes, restart re-verify fail-closed, quarantine; two-node
loopback fetch proven). PROVIDER_RISK.md disclosure + stranger
test. NAT two-machine measurement attempted and BLOCKED by egress
proxies on both available machines — evidence in
NAT_MEASUREMENT_0.6.md; relay/DCUtR configured, NAT traversal
between real machines is unmeasured and blocks 0.9, not claimed.
Audit fixes (Go serving path): M1 quota charges metadata/layout
inodes (4 KiB/inode) checked before materializing, admission caps
files per manifest (default 1024), fetch size cap checked before
admission; M2 serve/quarantine walk dirfds with O_NOFOLLOW, never
follow symlinked dirs or move files outside the store root,
generation check vs concurrent repair; M4 have-statements
verify claimed leaves on disk before signing and drop corrupt
leaves from the held index; M5 proof tree built once O(n),
per-leaf proofs O(log n) (ingest no longer O(n^2)); L4 fetch
resume is a held-bitmap check, not a full leaf re-read.
Bandwidth cap shipped: -max-serve-bytes-per-sec token bucket on
chunk serving (0 = unlimited, documented default), making the
PROVIDER_RISK.md operator-hygiene prescription true.
Audit fixes (Python census/observer/peer): H1 transcripts
holder-bound (signature+nonce+window carried, census verifies
under PeerId, verified_at inside signed window, seed not public
API and revealable only post-expiry, TTL cap 24h->15min; known
seed + public leaves forge nothing for never-challenged
identities); H2 fetch-on-demand bounds (window 60s->10s default
measured, TTL default 15min, census_round challenges simultaneous
under one shared seed window, residual stated in CENSUS.md §6);
H3 /challenge DoS (duplicate indices + count>range refused,
per-IP rate limit, per-IP/global concurrency, response size
bound, fair per-IP replay registry); M3 observer total deadline
per endpoint (slow-drip killed) + bounded parallelism; L1
multi-range transcript union coverage; L2 zero/weak/reused
explicit seed refused.
Re-audit fixes (Python): F1 header slow-drip (raw deadline
reader re-arming every recv, watchdog socket shutdown at the
deadline, DNS on a deadline-joined thread — total wall-clock
bound across connect/TLS/send/headers/body, census_round future
timeouts with named abandonment, header-drip regression test);
F4 seed lifecycle (census_round claims/pins/retires one seed
generation per round, reveal forces retirement, no assignments
under a revealed seed, in-flight assignments block reveal);
F5 /challenge byte-rate (charged response bytes 8 MiB/min/IP +
64 MiB/min global defaults, reserved pre-proof, settled exact,
429 with replay key unburned); F6 registry scans (challenger
_register and peer replay registry heap/counter based,
amortized O(log n), no O(n^2) fill).
Final re-audit fixes (Python): F1 parser escapes (exactly three
ASCII status digits, Content-Length/chunk-size digits bounded
before int(), IDNA host encoding, encode/getpeername/wrap_socket
failures named as ObserverError, census_round catches per-peer
exceptions of any type into failures — one bad peer never aborts
a round); F4 generation pruning (reveal-not-before tombstone per
pruned seed, CensusInputs fallback measured_at + max holder
window + max transcript TTL when the generation record is gone,
revealed-hash checks block assignments/evidence under a pruned
revealed seed).
242 python tests + 102 go tests.
## v0.3 (2026-12-16) — gate: audit + Virtual Wolf
Census+repair prototype (Sybil sqrt discount), epoch accounting
design+prototype (no money live), go-libp2p node skeleton
(loopback verified, NAT unmeasured), Qwen first-citizen manifest.
Gate audit fixes (2026-12-16): census anti-bridging + arithmetic-only
custody claim discipline, statement range bounds + arithmetic key cap
(py+Go), simulate_clock same-peer dedupe, canonical CBOR decoders,
equal-seq byte-identical replay rule, epoch slice duplicate/
live_replicas validation + payout-split concavity honest limit,
payout-proof never-raise contract.
183 python tests + 53 go tests. Residuals fixed (no accepted residuals): observer+transcript custody, structural split pricing, provenance allowlists, record-store anti-flood py+Go, diskstore serving/meta/quarantine, Go deadlines/BUSY/keystore, govulncheck 21->1 (GO-2024-3218 upstream N/A, gossip discovery fallback shipped), NOTICES bundle.
## v0.2 (2026-12-16)
Persistence, transport formats, first-citizen scoring/manifests.
## v0.1 (2026-12-16)
Manifest/Merkle/slice/peer/registry, kill-origin demo, 22 tests.
