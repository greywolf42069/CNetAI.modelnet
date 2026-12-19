# ModelNet protocol (v0.6)

Python 3 standard library only. Zero dependencies (developed and tested on Python 3.12).

**Before serving real bytes, read [`../PROVIDER_RISK.md`](../PROVIDER_RISK.md).** No rewards are live; serving earns nothing today.

## What this is

A minimal, verify-before-store content-addressed artifact exchange prototype:

- **Deterministic CBOR manifests** (RFC 8949 core deterministic encoding,
  subset: uint, bytes, text, array, map). `artifactId = SHA256(canonical
  manifest bytes)`. Schema v1: `version`, `createdAt`,
  `files[path, size, leafSize=262144, leafCount, merkleRoot]`, optional
  `predecessor` / `metadata`. Caps and path rules are fail-closed.
- **RFC 6962-style Merkle trees** over 256 KiB leaves:
  `leafHash = SHA256(0x00‖leaf)`, `node = SHA256(0x01‖l‖r)`, empty root
  `= SHA256("")`. Inclusion proofs generate + verify.
- **Slice store**: nodes hold leaf ranges per file; only proof-verified leaves
  are admitted. Deterministic possession challenges (seed → sampled leaves →
  leaf+proof responses). Claiming unheld ranges fails.
- **Peer exchange over HTTP (stdlib `http.server`)** — see honest label below.
  Endpoints: `/have`, `/manifest/<id>`, `/chunk/<id>/<file>/<leaf>`,
  `/hashes/<id>/<file>`, `/announce` (gossip stub). Hash lists and chunks are
  verified against the manifest root before storing.
- **Registry read**: read-only JSON-RPC `eth_getLogs` against the Sepolia
  SponsorshipVault `0xC485cF13B19eed31AA9170AAc56F4E2B794c95aD`, decoding
  `Sponsored` events into an artifact-hash floor list. Fails soft offline.
- **Transport record formats** (`transport.py`, design in
  `../TRANSPORT.md`): Ed25519 peer identity with libp2p-compatible PeerId
  derivation, signed provider/slice statements (deterministic CBOR,
  domain-separated signatures), Kademlia provider-record keying
  (per-artifact + per-range 1 GiB shard keys) with a capped, expiring,
  fail-closed record store, and chunk/manifest wire codecs for
  `/modelnet/chunk/1.0.0` etc. These pin the formats a go/rust-libp2p node
  must implement byte-identically; they are not a running libp2p node
  (no sockets, Noise, DHT RPC, or NAT traversal yet). Pure-Python Ed25519
  is RFC 8032-correct but not constant-time — prototype/vector use only.

## What this is NOT

- **Not the final transport.** libp2p is the Stage1 target. The HTTP layer here
  is a v0.1 transport stub preserving the same verify-before-store semantics.
  No encryption, no peer authentication, no NAT traversal — local/test use only.
- **Not the contracts.** Stage 0 contracts live elsewhere in this repo
  (`huff/`, `ref/`); this package only reads the SponsorshipVault.
  No writes, no keys, no secrets.
- **Not a full mesh.** Gossip is a TTL-limited fire-and-forget stub over an
  explicit peer list.
- **Not hardened.** No rate limiting, no Sybil resistance, no DoS protection.

## Spec basis

Implemented to [`../SPEC.md`](../SPEC.md) §2/§3.6/§5.3/§5.7.
Sponsored event signature verified against the reference contract.
Version history: [`../CHANGELOG.md`](../CHANGELOG.md).

## Run

All commands run from `stage1/` (the parent of this directory), not
from `protocol/` — the test command fails with `Start directory is
not importable` from anywhere else. Examples assume a POSIX shell
(`head`, `/dev/urandom`, `./demo.sh`); on Windows use WSL or
substitute any existing file for `somefile.bin`.

```bash
cd stage1   # from the repo root; skip if you are already in stage1/
python3 demo.py            # full kill-the-origin reconstruction demo
./demo.sh                  # same, shell wrapper
python3 -m unittest discover -s protocol/tests -v   # 242 tests at v0.6, ~1 min
head -c 1000000 /dev/urandom > somefile.bin         # any file works
python3 -m protocol.manifest create out.mf somefile.bin
python3 -m protocol.manifest verify out.mf
python3 -m protocol.manifest info out.mf
rm somefile.bin out.mf     # the two scratch files the lines above made
```

## Demo scenario

1. Deterministic 3 MiB artifact = 12 leaves.
2. Node A (origin) serves all.
3. Node B fetches leaves 0–5; node C fetches leaves 6–11 (both verify proofs
   before storing).
4. Origin A is killed.
5. Fresh node D fetches the manifest and both halves from B and C only.
6. Byte-identical SHA-256 check, plus negative control: claiming unheld ranges
   fails.

## Architecture

```
protocol/
  cbor_det.py   deterministic CBOR encode/decode (subset)
  merkle.py     RFC 6962 tree, proofs
  manifest.py   schema v1, caps/path validation, CLI
  slices.py     slice store, possession challenges
  diskstore.py  persistent on-disk slice store (restart-surviving, fail-closed)
  census.py     census/repair arithmetic prototype (../CENSUS.md)
  observer.py   live census observer + possession challenger (0.6 lane C):
                socket-measured IPs, signed-statement ingestion, fresh
                seed-bound /challenge transcripts feeding census custody
  epoch.py      epoch accounting prototype, no money live (../EPOCH.md)
  epoch_adapter.py registry records -> epoch events + carry-forward
                balances; recorded real Sepolia smoke fees pinned as
                fixture (../epoch_real_fees.py runs it live/fallback)
  transport.py  Lane 3 record formats: Ed25519 identity/PeerId, signed
                provider statements, DHT record keying/store, wire codecs
  peer.py       HTTP node + client + gossip stub (v0.1 transport)
  registry.py   Sepolia SponsorshipVault read-only client
  tests/        unittest suite
demo.py         end-to-end scenario
```

## Honest limits

- Leaf hash lists are transferred in full (`/hashes`) so partial nodes can
  serve proofs — fine at demo scale, needs a hash-tree/rsync-style structure
  at production scale.
- Slice-store challenges are deterministic per seed; the live challenger
  (`observer.py`) supplies fresh secret seed material per census round
  plus a per-challenge nonce, single-use assignments, and replay
  refusal. Economic slashing wired to the contract side does not exist.
- HTTP responses are unauthenticated; integrity comes solely from merkle
  verification, which is by design, but traffic is plaintext.
- `fetch_and_store` aborts mid-range on a bad chunk; partially fetched ranges
  remain (safe, since only verified leaves are stored, but no resume logic).

## DiskSliceStore (persistence)

`protocol/diskstore.py` adds a restart-surviving store rooted at a data
directory. artifactIds are keyed as lowercase hex strings (64 chars);
directory names are the artifactId hex. Layout per artifact:
`manifest.cbor`, `files/<fileIndex>/{meta.json,hashes.bin,leaves/<i>.leaf,
leaves/<i>.proof}` — the `.proof` file is a CBOR list of 32-byte sibling
hashes, the inclusion proof the leaf was verified with at store time.

- **Atomic writes**: every write is tmp-file-in-same-dir + fsync(file) +
  `os.replace` + fsync(directory). Stray `*.tmp` files are cleaned/ignored
  on load.
- **Verify-before-store is unchanged**: leaves are only persisted after
  proof verification; full hash lists are only persisted if their root
  matches the manifest root.
- **Restart re-verification, fail-closed**: on load the manifest must decode
  and sha256 to its directory name (else the whole artifact dir is moved to
  `quarantined-artifacts/`). Every leaf is verified against the manifest
  root: its persisted proof must re-verify (proof verification IS root
  verification — the leaf hash is recomputed, never trusted from disk).
  Only as a fallback, a leaf without a valid proof is trusted when the hash
  list is complete AND root-verified AND its entry matches the recomputed
  leaf hash. **Partial hash lists verify nothing** — they are self-asserted,
  so a leaf+hash-entry flipped consistently under a partial list is
  quarantined, never served. Corrupt proof files quarantine the leaf unless
  the complete-hash path verifies it. Counts are inspectable via
  `store.load_report` (`manifests`, `manifests_dropped`, `leaves_loaded`,
  `leaves_quarantined`, `hashes_dropped`, `tmp_cleaned`, ...).
- **Partial slices persist exactly**: holding leaves 3–8 of 12 (or
  non-contiguous ranges) survives restart — even without any persisted hash
  list, because proofs alone re-verify the leaves. Possession challenges
  after restart additionally need the complete hash list (proof generation
  requires all sibling hashes); without it `answer_challenge` fails
  even though the leaves are held and verified.
- **Path safety**: artifactIds, file and leaf index names are strictly
  validated (numeric, in-range); no traversal is possible through store
  inputs. Leaves over 256 KiB are refused/quarantined.

### Honest limits (persistence)

- Single-process: no locking across processes sharing one data dir.
- Hash lists are persisted in full per file; proofs are additionally
  persisted per leaf (32 bytes × tree depth each — small, but one file per
  leaf ×2; no packing/compaction at demo scale).
- Quarantine is move-aside, not deletion — operators must reap it.
- No encryption at rest; integrity only, confidentiality none.
