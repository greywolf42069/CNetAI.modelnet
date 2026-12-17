# Protocol changelog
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
