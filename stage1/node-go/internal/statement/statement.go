// Package statement implements the signed provider statement of
// TRANSPORT.md §4.1 — one record serving as provider statement, slice
// statement, DHT provider-record value, and /have census hint — plus
// the §4.2 Kademlia record keys. Byte-identical to
// stage1/protocol/transport.py (pinned by a cross-implementation test
// vector): deterministic CBOR map, envelope [1, statementBytes, sig],
// sig = Ed25519(peerKey, "modelnet/1/provider-statement\0" || stmtBytes).
//
// A statement is a claim, not proof of possession (challenges prove
// that, SPEC §5.3). Verification is fail-closed on every check.
package statement

import (
	"bytes"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/binary"
	"errors"
	"fmt"
	"math"
	"sort"
	"strings"
	"time"
	"unicode/utf8"

	"modelnet/node-go/internal/cbordet"
	"modelnet/node-go/internal/identity"
)

// Parameters PROPOSED in TRANSPORT.md §4 (local policy caps, not locks).
const (
	ShardLeaves       = 4096 // 4096 x 256 KiB = 1 GiB range-record shard
	RecordTTLSeconds  = 24 * 3600
	MaxRanges         = 1024
	MaxAddrs          = 16
	MaxStatementBytes = 64 * 1024
	MaxRecordsPerKey  = 64
	MaxRecordsPerPeer = 512
	// Range bounds (v0.3 gate H3), mirroring the manifest caps
	// (4096 files, 1 TiB/file at 256 KiB leaves): a statement range
	// must name a file and leaves that could exist, so key derivation
	// is bounded arithmetic, never attacker-sized materialization,
	// and file/shard indices can never truncate into uint32 key space.
	MaxFilesPerArtifact = 4096
	MaxLeavesPerFile    = (1 << 40) / (256 * 1024) // 2^22
	clockSkewTolerance  = 3600                     // seconds a statement may be "from the future"
	statementDomain     = "modelnet/1/provider-statement\x00"
	artifactKeyDomain   = "modelnet/1/provider/artifact"
	rangeKeyDomain      = "modelnet/1/provider/range"
	manifestKeyDomain   = "modelnet/1/manifest"
	MaxManifestDHTBytes = 64 * 1024 // PROPOSED small-manifest DHT value cap
)

var ErrInvalid = errors.New("statement: invalid provider statement")

// Range is a leaf range [Lo, Hi) within one file.
type Range struct {
	File uint64
	Lo   uint64
	Hi   uint64
}

type Statement struct {
	Peer     []byte // libp2p PeerId (multihash bytes)
	Pub      []byte // Ed25519 pubkey; must derive Peer
	Payout   []byte // 20-byte ETH address claim, or empty
	Artifact []byte // artifactId, 32 bytes
	Ranges   []Range
	Addrs    []string // multiaddr hints, incl. relay addrs
	Issued   uint64
	Expires  uint64
	Seq      uint64 // monotonic per (peer, artifact)
}

func normalizeRanges(ranges []Range) ([]Range, error) {
	out := append([]Range(nil), ranges...)
	for _, r := range out {
		if r.Hi <= r.Lo {
			return nil, fmt.Errorf("%w: range hi must exceed lo", ErrInvalid)
		}
		if r.File >= MaxFilesPerArtifact {
			return nil, fmt.Errorf("%w: range fileIndex out of bounds", ErrInvalid)
		}
		if r.Hi > MaxLeavesPerFile {
			return nil, fmt.Errorf("%w: range hi out of bounds", ErrInvalid)
		}
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].File != out[j].File {
			return out[i].File < out[j].File
		}
		if out[i].Lo != out[j].Lo {
			return out[i].Lo < out[j].Lo
		}
		return out[i].Hi < out[j].Hi
	})
	for i := 1; i < len(out); i++ {
		if out[i].File == out[i-1].File && out[i].Lo < out[i-1].Hi {
			return nil, fmt.Errorf("%w: ranges overlap", ErrInvalid)
		}
	}
	if len(out) > MaxRanges {
		return nil, fmt.Errorf("%w: too many ranges", ErrInvalid)
	}
	return out, nil
}

func checkAddrs(addrs []string) error {
	if len(addrs) > MaxAddrs {
		return fmt.Errorf("%w: too many addrs", ErrInvalid)
	}
	for _, a := range addrs {
		// Valid UTF-8 is part of the wire schema (CBOR text): Build
		// must not mint a statement its own Verify rejects as
		// malformed (gate LOW — invalid-UTF-8 addr "/\xff\xfe" used
		// to build, then fail Verify). checkAddrs is shared by
		// Build and Verify, so both refuse it identically.
		if !strings.HasPrefix(a, "/") || len(a) > 512 || !utf8.ValidString(a) {
			return fmt.Errorf("%w: addr must be a valid-UTF-8 multiaddr string <=512 bytes", ErrInvalid)
		}
	}
	return nil
}

// Build signs a provider statement for artifactID and returns the
// envelope bytes, ready to publish to the DHT / gossip / /have.
// now is injectable for tests; zero means time.Now.
func Build(id *identity.Identity, artifactID []byte, ranges []Range,
	addrs []string, payout []byte, seq uint64, ttl time.Duration, now time.Time) ([]byte, error) {
	if len(artifactID) != 32 {
		return nil, fmt.Errorf("%w: artifactId must be 32 bytes", ErrInvalid)
	}
	if len(payout) != 0 && len(payout) != 20 {
		return nil, fmt.Errorf("%w: payout must be 20 bytes or empty", ErrInvalid)
	}
	if err := checkAddrs(addrs); err != nil {
		return nil, err
	}
	norm, err := normalizeRanges(ranges)
	if err != nil {
		return nil, err
	}
	// TTL is whole seconds on the wire. Round UP so a sub-second (or
	// fractional-second) ttl never produces expires<=issued, which
	// Verify would reject — Build must not mint statements its own
	// Verify refuses (LOW). Reject out-of-cap ttls BEFORE any
	// arithmetic on them: ttl is a signed nanosecond count, so the
	// round-up addition wraps for ttl near math.MaxInt64 and the
	// wrapped (negative) quotient used to slip past the cap check,
	// minting a statement Verify then refused for its expiry
	// window (gate LOW, max-duration end of the sub-second class).
	// With ttl <= cap established first, the round-up cannot wrap
	// and the rounded value is in [1, RecordTTLSeconds] by
	// construction — every Build output verifies at build time.
	if ttl <= 0 || ttl > RecordTTLSeconds*time.Second {
		return nil, fmt.Errorf("%w: ttl out of bounds", ErrInvalid)
	}
	ttlSeconds := int64((ttl + time.Second - 1) / time.Second)
	if now.IsZero() {
		now = time.Now()
	}
	// Same always-verifies rule at the issued end: a pre-epoch or
	// near-MaxInt64 issued would wrap the uint64 wire fields (or
	// Verify's int64 expiry comparison) into a statement Verify
	// refuses as future-dated/expired. Reject instead of minting.
	if nowUnix := now.Unix(); nowUnix < 0 ||
		nowUnix > math.MaxInt64-RecordTTLSeconds-clockSkewTolerance {
		return nil, fmt.Errorf("%w: issued time out of bounds", ErrInvalid)
	}
	issued := uint64(now.Unix())
	rangesCBOR := make([]any, len(norm))
	for i, r := range norm {
		rangesCBOR[i] = []any{r.File, r.Lo, r.Hi}
	}
	addrsCBOR := make([]any, len(addrs))
	for i, a := range addrs {
		addrsCBOR[i] = a
	}
	if payout == nil {
		payout = []byte{}
	}
	stmtBytes, err := cbordet.Encode(map[string]any{
		"v": uint64(1), "peer": id.PeerIDBytes(), "pub": []byte(id.Pub()),
		"payout": payout, "artifact": artifactID, "ranges": rangesCBOR,
		"addrs": addrsCBOR, "issued": issued,
		"expires": issued + uint64(ttlSeconds), "seq": seq,
	})
	if err != nil {
		return nil, err
	}
	sig := id.Sign(append([]byte(statementDomain), stmtBytes...))
	envelope, err := cbordet.Encode([]any{uint64(1), stmtBytes, sig})
	if err != nil {
		return nil, err
	}
	if len(envelope) > MaxStatementBytes {
		return nil, fmt.Errorf("%w: statement too large", ErrInvalid)
	}
	return envelope, nil
}

// Verify checks signature (over statement bytes as received — never
// re-encoded), peer/pubkey binding, schema, ranges, addrs, and expiry.
// now zero means time.Now.
func Verify(envelope []byte, now time.Time) (*Statement, error) {
	if len(envelope) > MaxStatementBytes {
		return nil, fmt.Errorf("%w: statement too large", ErrInvalid)
	}
	obj, err := cbordet.Decode(envelope)
	if err != nil {
		return nil, fmt.Errorf("%w: malformed envelope", ErrInvalid)
	}
	arr, ok := obj.([]any)
	if !ok || len(arr) != 3 || arr[0] != uint64(1) {
		return nil, fmt.Errorf("%w: malformed envelope", ErrInvalid)
	}
	stmtBytes, ok1 := arr[1].([]byte)
	sig, ok2 := arr[2].([]byte)
	if !ok1 || !ok2 {
		return nil, fmt.Errorf("%w: malformed envelope", ErrInvalid)
	}
	raw, err := cbordet.Decode(stmtBytes)
	if err != nil {
		return nil, fmt.Errorf("%w: malformed statement", ErrInvalid)
	}
	m, ok := raw.(map[string]any)
	if !ok || len(m) != 10 {
		return nil, fmt.Errorf("%w: statement schema mismatch", ErrInvalid)
	}
	for _, k := range []string{"v", "peer", "pub", "payout", "artifact",
		"ranges", "addrs", "issued", "expires", "seq"} {
		if _, present := m[k]; !present {
			return nil, fmt.Errorf("%w: statement schema mismatch", ErrInvalid)
		}
	}
	if m["v"] != uint64(1) {
		return nil, fmt.Errorf("%w: unknown statement version", ErrInvalid)
	}
	pub, ok := m["pub"].([]byte)
	if !ok || len(pub) != ed25519.PublicKeySize {
		return nil, fmt.Errorf("%w: bad pubkey", ErrInvalid)
	}
	peer, ok := m["peer"].([]byte)
	derived, derr := identity.PeerIDBytes(pub)
	if !ok || derr != nil || !bytes.Equal(peer, derived) {
		return nil, fmt.Errorf("%w: peer id does not derive from pubkey", ErrInvalid)
	}
	artifact, ok := m["artifact"].([]byte)
	if !ok || len(artifact) != 32 {
		return nil, fmt.Errorf("%w: bad artifactId", ErrInvalid)
	}
	payout, ok := m["payout"].([]byte)
	if !ok || (len(payout) != 0 && len(payout) != 20) {
		return nil, fmt.Errorf("%w: bad payout", ErrInvalid)
	}
	rawRanges, ok := m["ranges"].([]any)
	if !ok {
		return nil, fmt.Errorf("%w: bad ranges", ErrInvalid)
	}
	ranges := make([]Range, 0, len(rawRanges))
	for _, rr := range rawRanges {
		triple, ok := rr.([]any)
		if !ok || len(triple) != 3 {
			return nil, fmt.Errorf("%w: bad range", ErrInvalid)
		}
		f, ok1 := triple[0].(uint64)
		lo, ok2 := triple[1].(uint64)
		hi, ok3 := triple[2].(uint64)
		if !ok1 || !ok2 || !ok3 {
			return nil, fmt.Errorf("%w: bad range", ErrInvalid)
		}
		ranges = append(ranges, Range{f, lo, hi})
	}
	ranges, err = normalizeRanges(ranges)
	if err != nil {
		return nil, err
	}
	rawAddrs, ok := m["addrs"].([]any)
	if !ok {
		return nil, fmt.Errorf("%w: bad addrs", ErrInvalid)
	}
	addrs := make([]string, 0, len(rawAddrs))
	for _, ra := range rawAddrs {
		s, ok := ra.(string)
		if !ok {
			return nil, fmt.Errorf("%w: bad addrs", ErrInvalid)
		}
		addrs = append(addrs, s)
	}
	if err := checkAddrs(addrs); err != nil {
		return nil, err
	}
	issued, ok1 := m["issued"].(uint64)
	expires, ok2 := m["expires"].(uint64)
	seq, ok3 := m["seq"].(uint64)
	if !ok1 || !ok2 || !ok3 {
		return nil, fmt.Errorf("%w: bad issued/expires/seq", ErrInvalid)
	}
	if expires <= issued || expires-issued > RecordTTLSeconds {
		return nil, fmt.Errorf("%w: expiry window out of bounds", ErrInvalid)
	}
	if now.IsZero() {
		now = time.Now()
	}
	nowUnix := now.Unix()
	if nowUnix >= int64(expires) {
		return nil, fmt.Errorf("%w: statement expired", ErrInvalid)
	}
	if int64(issued) > nowUnix+clockSkewTolerance {
		return nil, fmt.Errorf("%w: statement issued in the future", ErrInvalid)
	}
	// Go's ed25519.Verify rejects small-order keys and non-canonical S.
	if !ed25519.Verify(ed25519.PublicKey(pub),
		append([]byte(statementDomain), stmtBytes...), sig) {
		return nil, fmt.Errorf("%w: bad signature", ErrInvalid)
	}
	return &Statement{
		Peer: peer, Pub: pub, Payout: payout, Artifact: artifact,
		Ranges: ranges, Addrs: addrs, Issued: issued, Expires: expires, Seq: seq,
	}, nil
}

// Covers reports whether the statement claims leafIndex of fileIndex.
func (s *Statement) Covers(fileIndex, leafIndex uint64) bool {
	for _, r := range s.Ranges {
		if r.File == fileIndex && r.Lo <= leafIndex && leafIndex < r.Hi {
			return true
		}
	}
	return false
}

// --- DHT record keys (TRANSPORT.md §4.2) ---

func ArtifactKey(artifactID []byte) []byte {
	h := sha256.Sum256(append([]byte(artifactKeyDomain), artifactID...))
	return h[:]
}

func RangeKey(artifactID []byte, fileIndex, shardIndex uint32) []byte {
	buf := append([]byte(rangeKeyDomain), artifactID...)
	buf = binary.BigEndian.AppendUint32(buf, fileIndex)
	buf = binary.BigEndian.AppendUint32(buf, shardIndex)
	h := sha256.Sum256(buf)
	return h[:]
}

func ManifestKey(artifactID []byte) []byte {
	h := sha256.Sum256(append([]byte(manifestKeyDomain), artifactID...))
	return h[:]
}

// validateRangesForKeys re-checks the normalizeRanges bounds on a
// possibly directly-constructed Statement (not via Verify/Build), so
// Keys/KeyCount can never truncate a huge file/shard index into
// uint32 key space or materialize attacker-sized key sets (M3).
func (s *Statement) validateRangesForKeys() error {
	if len(s.Artifact) != 32 {
		return fmt.Errorf("%w: artifactId must be 32 bytes", ErrInvalid)
	}
	if len(s.Ranges) > MaxRanges {
		return fmt.Errorf("%w: too many ranges", ErrInvalid)
	}
	for _, r := range s.Ranges {
		if r.Hi <= r.Lo || r.File >= MaxFilesPerArtifact || r.Hi > MaxLeavesPerFile {
			return fmt.Errorf("%w: range out of bounds", ErrInvalid)
		}
	}
	return nil
}

// KeyCount returns how many DHT keys Keys would materialize, computed
// arithmetically (merged shard intervals per file) WITHOUT building
// any key. Admission checks this against the per-peer cap first, so a
// statement spanning many shards is refused by counting, not by
// allocating (H3). A statement with out-of-bounds ranges (only
// possible if directly constructed, bypassing Verify) reports
// MaxRecordsPerPeer+1 — over every admission cap — instead of a
// truncated/overflowed count.
func (s *Statement) KeyCount() int {
	if err := s.validateRangesForKeys(); err != nil {
		return MaxRecordsPerPeer + 1
	}
	intervals := map[uint64][][2]uint64{} // file -> [firstShard, lastShard]
	for _, r := range s.Ranges {
		intervals[r.File] = append(intervals[r.File],
			[2]uint64{r.Lo / ShardLeaves, (r.Hi - 1) / ShardLeaves})
	}
	count := 1 // the artifact key
	for _, spans := range intervals {
		sort.Slice(spans, func(i, j int) bool { return spans[i][0] < spans[j][0] })
		curLo, curHi := spans[0][0], spans[0][1]
		for _, sp := range spans[1:] {
			if sp[0] <= curHi+1 {
				if sp[1] > curHi {
					curHi = sp[1]
				}
			} else {
				count += int(curHi-curLo) + 1
				curLo, curHi = sp[0], sp[1]
			}
		}
		count += int(curHi-curLo) + 1
	}
	return count
}

// Keys returns every DHT key the statement is published under: the
// artifact key plus each range-shard key its ranges overlap. It
// refuses (rather than materializing) a statement whose key count
// exceeds the per-peer record cap, and refuses out-of-bounds ranges
// outright — such a statement can never be admitted to a record
// store or published to the DHT (H3/M3). Range bounds keep
// file/shard indices inside uint32, so conversions cannot truncate,
// including for directly-constructed Statement structs.
func (s *Statement) Keys() ([][]byte, error) {
	if err := s.validateRangesForKeys(); err != nil {
		return nil, err
	}
	if s.KeyCount() > MaxRecordsPerPeer {
		return nil, fmt.Errorf("%w: statement spans too many record keys", ErrInvalid)
	}
	seen := map[string]bool{}
	var keys [][]byte
	add := func(k []byte) {
		if !seen[string(k)] {
			seen[string(k)] = true
			keys = append(keys, k)
		}
	}
	add(ArtifactKey(s.Artifact))
	for _, r := range s.Ranges {
		for shard := r.Lo / ShardLeaves; shard <= (r.Hi-1)/ShardLeaves; shard++ {
			add(RangeKey(s.Artifact, uint32(r.File), uint32(shard)))
		}
	}
	return keys, nil
}

// DHTNodeID is the Kademlia keyspace ID: SHA-256(PeerId), per libp2p
// kad-dht convention (TRANSPORT.md §4.2).
func DHTNodeID(peerID []byte) []byte {
	h := sha256.Sum256(peerID)
	return h[:]
}
