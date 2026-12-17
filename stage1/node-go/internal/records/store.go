// Package records is the provider-record layer: the local capped,
// expiring record store a DHT node enforces on admission
// (TRANSPORT.md §4.2, port of ProviderRecordStore in transport.py),
// and the DHT publish/find interface the libp2p kad-dht wiring
// implements. Admission is fail-closed: unverifiable, expired,
// stale-seq, or over-cap records are refused, never stored. Caps are
// local policy, not consensus — a flooding peer's records are refused
// or evicted, the network's attention is not consumed.
//
// Anti-flood (M3): per-key buckets are NOT first-come-forever. When a
// bucket is full, a newcomer is admitted by evicting one incumbent
// from that bucket: the oldest entry of the most-represented
// diversity group (payout, else one addr prefix, else peer-unique —
// the census single-key rule, so a statement cannot bridge groups).
// A Sybil flood therefore cannot permanently eclipse an honest
// provider who arrives 65th, and a same-payout//24 flood is evicted
// first. Evictions per bucket are rate-limited (default 8/minute) so
// a continuous flood churns honest records out only slowly, and an
// honest provider's periodic republish (newer seq) refreshes its
// tenure. Free PeerIds mean no admission policy can fully distinguish
// honest from Sybil; this bounds the eclipse window instead of
// pretending otherwise. Global caps bound total idents/buckets, and
// seq tombstones are bounded and pruned after expiry+grace so the
// seq map cannot leak per (peer, artifact) ever seen.
package records

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"sort"
	"strings"
	"sync"
	"time"

	"modelnet/node-go/internal/statement"
)

var ErrRefused = errors.New("records: record refused")

type ident struct{ peer, artifact string }

type entry struct {
	stmt     *statement.Statement
	envelope []byte
}

// seqState is the per-ident seq discipline record. It outlives the
// live record as a bounded tombstone (equal-seq replay protection)
// until statement expiry + tombstoneGrace, then is pruned so a peer
// can reset seq after expiry and the map cannot grow unboundedly.
type seqState struct {
	seq      uint64
	envelope []byte
	expires  uint64 // unix seconds, from the admitted statement
}

const tombstoneGraceSeconds = 3600

// StoreOptions bounds a Store. Zero fields take defaults.
type StoreOptions struct {
	MaxPerKey     int // providers per DHT key bucket (default statement.MaxRecordsPerKey)
	MaxPerPeer    int // DHT keys one peer may occupy (default statement.MaxRecordsPerPeer)
	MaxIdents     int // live (peer, artifact) records total (default 8192)
	MaxBuckets    int // distinct DHT keys total (default 65536)
	MaxTombstones int // seq-state entries incl. live (default 16384)
	// EvictionsPerMinutePerKey rate-limits bucket evictions; 0 = default 8,
	// negative = unlimited (tests/dev only).
	EvictionsPerMinutePerKey int
}

func (o StoreOptions) withDefaults() StoreOptions {
	if o.MaxPerKey <= 0 {
		o.MaxPerKey = statement.MaxRecordsPerKey
	}
	if o.MaxPerPeer <= 0 {
		o.MaxPerPeer = statement.MaxRecordsPerPeer
	}
	if o.MaxIdents <= 0 {
		o.MaxIdents = 8192
	}
	if o.MaxBuckets <= 0 {
		o.MaxBuckets = 65536
	}
	if o.MaxTombstones <= 0 {
		o.MaxTombstones = 16384
	}
	if o.EvictionsPerMinutePerKey == 0 {
		o.EvictionsPerMinutePerKey = 8
	}
	return o
}

type evictWindow struct {
	start time.Time
	count int
}

// Store is a concurrency-safe local view of provider records: what a
// DHT node stores for keys it is responsible for, and what a client
// caches from lookups.
type Store struct {
	mu   sync.Mutex
	opts StoreOptions

	byKey      map[string]map[ident]entry // dht key -> ident -> entry
	identKeys  map[ident]map[string]bool  // ident -> bucket keys it occupies
	peerKeys   map[string]map[string]int  // peer -> dht key -> refcount across idents
	seq        map[ident]*seqState        // live + tombstone seq discipline
	admittedAt map[ident]time.Time        // last admission/republish, for eviction tenure
	group      map[ident]string           // diversity group of live ident
	evictions  map[string]*evictWindow    // per-bucket eviction rate limit
	lastPrune  time.Time
}

func NewStore() *Store { return NewStoreWithOptions(StoreOptions{}) }

func NewStoreWithOptions(opts StoreOptions) *Store {
	return &Store{
		opts:       opts.withDefaults(),
		byKey:      map[string]map[ident]entry{},
		identKeys:  map[ident]map[string]bool{},
		peerKeys:   map[string]map[string]int{},
		seq:        map[ident]*seqState{},
		admittedAt: map[ident]time.Time{},
		group:      map[ident]string{},
		evictions:  map[string]*evictWindow{},
	}
}

// DiversityGroup is the single anti-flood/census diversity key for a
// statement: payout if present, else the prefix (/24 v4, /64 v6) of
// the first parseable IP addr, else peer-unique. At most one key per
// peer — a statement listing addrs in many prefixes cannot bridge
// groups (census H1 rule). Exported for the kad datastore wrapper,
// which applies the same grouping on the wire path.
func DiversityGroup(stmt *statement.Statement) string {
	if len(stmt.Payout) == 20 {
		return "payout:" + hex.EncodeToString(stmt.Payout)
	}
	for _, a := range stmt.Addrs {
		if g, ok := addrPrefixGroup(a); ok {
			return g
		}
	}
	return "peer:" + string(stmt.Peer)
}

func addrPrefixGroup(addr string) (string, bool) {
	parts := strings.Split(addr, "/")
	for i := 0; i+1 < len(parts); i++ {
		switch parts[i] {
		case "ip4":
			ip := net.ParseIP(parts[i+1])
			if ip == nil || ip.To4() == nil {
				return "", false
			}
			return "ip4:" + ip.Mask(net.CIDRMask(24, 32)).String() + "/24", true
		case "ip6":
			ip := net.ParseIP(parts[i+1])
			if ip == nil || ip.To4() != nil {
				return "", false
			}
			return "ip6:" + ip.Mask(net.CIDRMask(64, 128)).String() + "/64", true
		}
	}
	return "", false
}

// Put verifies and admits an envelope under every key its statement
// claims, replacing any older statement from the same (peer, artifact)
// everywhere — including keys the new statement no longer claims.
// Full buckets admit by diversity-aware eviction (see package doc);
// admission is all-or-nothing: if any bucket cannot admit (eviction
// budget exhausted, global caps), nothing is stored and no incumbent
// is evicted.
func (s *Store) Put(envelope []byte, now time.Time) (*statement.Statement, error) {
	stmt, err := statement.Verify(envelope, now)
	if err != nil {
		return nil, err
	}
	if now.IsZero() {
		now = time.Now()
	}
	id := ident{string(stmt.Peer), string(stmt.Artifact)}

	s.mu.Lock()
	defer s.mu.Unlock()
	s.pruneExpiredLocked(now, false)

	if prev, ok := s.seq[id]; ok && stmt.Seq < prev.seq {
		return nil, fmt.Errorf("%w: stale seq, newer statement already held", ErrRefused)
	}
	if prev, ok := s.seq[id]; ok && stmt.Seq == prev.seq {
		// Equal-seq replay/equivocation (M2): admitted only if
		// byte-identical to what is already held (idempotent re-put).
		// A captured earlier equal-seq statement with different
		// ranges/payout must not roll the record back. A byte-identical
		// re-put of a fully-evicted/expired-but-tombstoned record
		// re-admits it below (it is the same statement, not a rollback).
		if !bytes.Equal(envelope, prev.envelope) {
			return nil, fmt.Errorf("%w: equal-seq statement conflicts with held statement", ErrRefused)
		}
		if len(s.identKeys[id]) > 0 {
			s.admittedAt[id] = now // republish refreshes tenure
			return stmt, nil
		}
	}
	// Count keys arithmetically before materializing any (H3).
	if stmt.KeyCount() > s.opts.MaxPerPeer {
		return nil, fmt.Errorf("%w: per-peer record cap exceeded", ErrRefused)
	}
	keys, err := stmt.Keys()
	if err != nil {
		return nil, err
	}
	// Per-peer key occupancy after replacing this ident's old keys.
	peerKeySet := map[string]bool{}
	for ks, n := range s.peerKeys[id.peer] {
		extra := 0
		if s.identKeys[id][ks] {
			extra = 1
		}
		if n-extra > 0 {
			peerKeySet[ks] = true
		}
	}
	for _, k := range keys {
		peerKeySet[string(k)] = true
	}
	if len(peerKeySet) > s.opts.MaxPerPeer {
		return nil, fmt.Errorf("%w: per-peer record cap exceeded", ErrRefused)
	}
	// Global caps (new ident / new buckets only).
	if len(s.identKeys[id]) == 0 && len(s.identKeys) >= s.opts.MaxIdents {
		return nil, fmt.Errorf("%w: store ident cap exceeded", ErrRefused)
	}
	newBuckets := 0
	for _, k := range keys {
		if _, ok := s.byKey[string(k)]; !ok {
			newBuckets++
		}
	}
	if len(s.byKey)+newBuckets > s.opts.MaxBuckets {
		return nil, fmt.Errorf("%w: store bucket cap exceeded", ErrRefused)
	}
	// Plan evictions for full buckets before mutating anything.
	type eviction struct {
		key    string
		victim ident
	}
	var plan []eviction
	newGroup := DiversityGroup(stmt)
	for _, k := range keys {
		ks := string(k)
		bucket := s.byKey[ks]
		if _, present := bucket[id]; present || len(bucket) < s.opts.MaxPerKey {
			continue
		}
		if !s.evictionBudgetLocked(ks, now) {
			return nil, fmt.Errorf("%w: per-key record cap exceeded (eviction budget exhausted)", ErrRefused)
		}
		victim, ok := s.pickVictimLocked(bucket, id, newGroup)
		if !ok {
			return nil, fmt.Errorf("%w: per-key record cap exceeded", ErrRefused)
		}
		plan = append(plan, eviction{ks, victim})
	}
	// Apply: evict, replace own old record, insert.
	for _, ev := range plan {
		s.removeFromBucketLocked(ev.key, ev.victim)
		s.noteEvictionLocked(ev.key, now)
	}
	s.removeIdentLocked(id)
	if s.identKeys[id] == nil {
		s.identKeys[id] = map[string]bool{}
	}
	if s.peerKeys[id.peer] == nil {
		s.peerKeys[id.peer] = map[string]int{}
	}
	for _, k := range keys {
		ks := string(k)
		if s.byKey[ks] == nil {
			s.byKey[ks] = map[ident]entry{}
		}
		s.byKey[ks][id] = entry{stmt, append([]byte(nil), envelope...)}
		if !s.identKeys[id][ks] {
			s.identKeys[id][ks] = true
			s.peerKeys[id.peer][ks]++
		}
	}
	s.seq[id] = &seqState{seq: stmt.Seq, envelope: append([]byte(nil), envelope...), expires: stmt.Expires}
	s.admittedAt[id] = now
	s.group[id] = newGroup
	s.pruneTombstonesLocked(now)
	return stmt, nil
}

// pickVictimLocked chooses the eviction victim in a full bucket: an
// entry from the most-represented diversity group (preferring a group
// larger than the newcomer's, so a flood group sheds before a diverse
// newcomer is turned away), oldest admission first, deterministic
// tie-break on peer/artifact bytes. The newcomer itself is never a
// victim.
func (s *Store) pickVictimLocked(bucket map[ident]entry, newcomer ident, newcomerGroup string) (ident, bool) {
	groupSize := map[string]int{}
	for id := range bucket {
		groupSize[s.group[id]]++
	}
	var best ident
	found := false
	for id := range bucket {
		if id == newcomer {
			continue
		}
		if !found || s.victimLessLocked(id, best, groupSize, newcomerGroup) {
			best, found = id, true
		}
	}
	return best, found
}

// victimLessLocked reports whether a is a better victim than b.
func (s *Store) victimLessLocked(a, b ident, groupSize map[string]int, newcomerGroup string) bool {
	ga, gb := groupSize[s.group[a]], groupSize[s.group[b]]
	// Groups strictly larger than the newcomer's shed first.
	aBig, bBig := ga > groupSize[newcomerGroup], gb > groupSize[newcomerGroup]
	if aBig != bBig {
		return aBig
	}
	if ga != gb {
		return ga > gb
	}
	ta, tb := s.admittedAt[a], s.admittedAt[b]
	if !ta.Equal(tb) {
		return ta.Before(tb)
	}
	if a.peer != b.peer {
		return a.peer < b.peer
	}
	return a.artifact < b.artifact
}

func (s *Store) evictionBudgetLocked(key string, now time.Time) bool {
	if s.opts.EvictionsPerMinutePerKey < 0 {
		return true
	}
	w := s.evictions[key]
	if w == nil || now.Sub(w.start) >= time.Minute {
		return true
	}
	return w.count < s.opts.EvictionsPerMinutePerKey
}

func (s *Store) noteEvictionLocked(key string, now time.Time) {
	w := s.evictions[key]
	if w == nil || now.Sub(w.start) >= time.Minute {
		s.evictions[key] = &evictWindow{start: now, count: 1}
		return
	}
	w.count++
}

func (s *Store) removeFromBucketLocked(key string, id ident) {
	bucket := s.byKey[key]
	if _, ok := bucket[id]; !ok {
		return
	}
	delete(bucket, id)
	if len(bucket) == 0 {
		delete(s.byKey, key)
		delete(s.evictions, key)
	}
	if s.identKeys[id][key] {
		delete(s.identKeys[id], key)
		if s.peerKeys[id.peer] != nil {
			s.peerKeys[id.peer][key]--
			if s.peerKeys[id.peer][key] <= 0 {
				delete(s.peerKeys[id.peer], key)
			}
			if len(s.peerKeys[id.peer]) == 0 {
				delete(s.peerKeys, id.peer)
			}
		}
	}
	if len(s.identKeys[id]) == 0 {
		// Fully evicted/expired: live state goes, seq tombstone stays
		// (bounded, pruned after expiry+grace).
		delete(s.identKeys, id)
		delete(s.admittedAt, id)
		delete(s.group, id)
	}
}

func (s *Store) removeIdentLocked(id ident) {
	for ks := range s.identKeys[id] {
		s.removeFromBucketLocked(ks, id)
	}
}

// PruneExpired drops expired statements; returns how many idents died.
// Expired records are pruned, never served. Seq tombstones are pruned
// once expiry+grace passes (see seqState).
func (s *Store) PruneExpired(now time.Time) int {
	if now.IsZero() {
		now = time.Now()
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.pruneExpiredLocked(now, true)
}

func (s *Store) pruneExpiredLocked(now time.Time, force bool) int {
	// Put-path pruning is throttled: a full scan per Put would be its
	// own DoS. Read paths force it so expired records are never served.
	if !force && now.Sub(s.lastPrune) < time.Minute && !s.lastPrune.IsZero() {
		return 0
	}
	s.lastPrune = now
	dead := map[ident]bool{}
	for _, bucket := range s.byKey {
		for id, e := range bucket {
			if now.Unix() >= int64(e.stmt.Expires) {
				dead[id] = true
			}
		}
	}
	for id := range dead {
		s.removeIdentLocked(id)
	}
	s.pruneTombstonesLocked(now)
	return len(dead)
}

// pruneTombstonesLocked deletes seq state for non-live idents past
// expiry+grace, and enforces the tombstone cap by evicting the
// earliest-expiring non-live tombstones in batches. Live idents'
// seq state is never evicted here (bounded by MaxIdents instead).
func (s *Store) pruneTombstonesLocked(now time.Time) {
	nowUnix := now.Unix()
	for id, st := range s.seq {
		if len(s.identKeys[id]) == 0 && nowUnix >= int64(st.expires)+tombstoneGraceSeconds {
			delete(s.seq, id)
		}
	}
	if len(s.seq) <= s.opts.MaxTombstones {
		return
	}
	type cand struct {
		id      ident
		expires uint64
	}
	var cands []cand
	for id, st := range s.seq {
		if len(s.identKeys[id]) == 0 {
			cands = append(cands, cand{id, st.expires})
		}
	}
	// Evict down to cap with headroom so the scan is amortized.
	target := s.opts.MaxTombstones - 1024
	if target < 0 {
		target = 0
	}
	sort.Slice(cands, func(i, j int) bool { return cands[i].expires < cands[j].expires })
	for _, c := range cands {
		if len(s.seq) <= target {
			break
		}
		delete(s.seq, c.id)
	}
}

// ProvidersForArtifact returns live statements under the artifact key
// (the census view). Claims, not proof — verify chunks.
func (s *Store) ProvidersForArtifact(artifactID []byte, now time.Time) []*statement.Statement {
	s.PruneExpired(now)
	s.mu.Lock()
	defer s.mu.Unlock()
	var out []*statement.Statement
	for _, e := range s.byKey[string(statement.ArtifactKey(artifactID))] {
		out = append(out, e.stmt)
	}
	return out
}

// ProvidersForLeaf returns statements claiming the shard containing
// this leaf, filtered to those actually covering it.
func (s *Store) ProvidersForLeaf(artifactID []byte, fileIndex, leafIndex uint64, now time.Time) []*statement.Statement {
	if fileIndex >= statement.MaxFilesPerArtifact ||
		leafIndex >= statement.MaxLeavesPerFile {
		return nil // out of bounds; never truncate into another key (H3)
	}
	s.PruneExpired(now)
	key := statement.RangeKey(artifactID, uint32(fileIndex),
		uint32(leafIndex/statement.ShardLeaves))
	s.mu.Lock()
	defer s.mu.Unlock()
	var out []*statement.Statement
	for _, e := range s.byKey[string(key)] {
		if e.stmt.Covers(fileIndex, leafIndex) {
			out = append(out, e.stmt)
		}
	}
	return out
}

// ProvidersForKey returns live statements under one §4.2 DHT key
// (artifact or range-shard key) — the gossip-index lookup side of
// merged discovery (TRANSPORT.md §6 fallback). Statements were
// verified on Put and expired ones are pruned here, never served;
// callers merging sources still re-verify envelopes (see
// EnvelopesForKey) so no path trusts stored bytes blindly.
func (s *Store) ProvidersForKey(key []byte, now time.Time) []*statement.Statement {
	s.PruneExpired(now)
	s.mu.Lock()
	defer s.mu.Unlock()
	var out []*statement.Statement
	for _, e := range s.byKey[string(key)] {
		out = append(out, e.stmt)
	}
	return out
}

// EnvelopesForKey returns the raw envelopes stored under one DHT key —
// what a kad-dht GET_PROVIDERS responder would serve.
func (s *Store) EnvelopesForKey(key []byte, now time.Time) [][]byte {
	s.PruneExpired(now)
	s.mu.Lock()
	defer s.mu.Unlock()
	var out [][]byte
	for _, e := range s.byKey[string(key)] {
		out = append(out, append([]byte(nil), e.envelope...))
	}
	return out
}

func (s *Store) Len() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.identKeys)
}

// Tombstones reports retained seq-state entries (live + tombstoned);
// exposed for tests/monitoring of the M3 bound.
func (s *Store) Tombstones() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.seq)
}

// DHT is the publish/find surface over the private Kademlia DHT
// (/modelnet/kad/1.0.0). The libp2p wiring implements it with kad-dht
// ADD_PROVIDER / GET_PROVIDERS / PUT_VALUE / GET_VALUE; the local
// Store above is what admission looks like on the receiving side.
type DHT interface {
	// PublishStatement stores the envelope under every key the
	// (already verified) statement claims. The statement MUST be the
	// local peer's own — publishing someone else's statement as a
	// provider record for ourselves is refused (LOW).
	PublishStatement(ctx context.Context, stmt *statement.Statement, envelope []byte) error
	// FindProviders returns verified statements for one DHT key.
	// Unverifiable records from the wire are dropped, never returned.
	FindProviders(ctx context.Context, key []byte) ([]*statement.Statement, error)
	// PutManifest stores small manifest bytes under the manifest key.
	// Implementations MUST hash-verify (SHA-256 == artifactId) and
	// enforce the size cap themselves, not trust the caller.
	PutManifest(ctx context.Context, artifactID, manifestBytes []byte) error
	// GetManifest returns manifest bytes for artifactID, or nil.
	// Implementations MUST hash-verify before returning.
	GetManifest(ctx context.Context, artifactID []byte) ([]byte, error)
}

// VerifyManifestBytes is the shared manifest admission check: 32-byte
// artifactId, DHT size cap, SHA-256(bytes) == artifactId.
func VerifyManifestBytes(artifactID, manifestBytes []byte) error {
	if len(artifactID) != 32 {
		return fmt.Errorf("%w: artifactId must be 32 bytes", ErrRefused)
	}
	if len(manifestBytes) > statement.MaxManifestDHTBytes {
		return fmt.Errorf("%w: manifest too large for DHT value", ErrRefused)
	}
	if sha256.Sum256(manifestBytes) != [32]byte(artifactID) {
		return fmt.Errorf("%w: manifest bytes do not hash to artifactId", ErrRefused)
	}
	return nil
}

// LocalDHT is an in-process DHT stand-in backed by Store. It exercises
// admission, keying, and lookup logic with zero networking; it must
// never be advertised as discovery.
type LocalDHT struct {
	Store *Store
	// LocalPeer is this node's PeerId bytes. When set, PublishStatement
	// refuses statements for any other peer. When nil (tests/dev),
	// PublishStatement still verifies the envelope and that stmt
	// matches it, but cannot enforce locality.
	LocalPeer []byte

	mu        sync.Mutex
	manifests map[string][]byte
}

func NewLocalDHT() *LocalDHT {
	return &LocalDHT{Store: NewStore(), manifests: map[string][]byte{}}
}

// NewLocalDHTForPeer is NewLocalDHT bound to a local peer identity.
func NewLocalDHTForPeer(localPeer []byte) *LocalDHT {
	d := NewLocalDHT()
	d.LocalPeer = append([]byte(nil), localPeer...)
	return d
}

func (d *LocalDHT) PublishStatement(_ context.Context, stmt *statement.Statement, envelope []byte) error {
	verified, err := statement.Verify(envelope, time.Time{})
	if err != nil {
		return err
	}
	if stmt == nil || !bytes.Equal(verified.Peer, stmt.Peer) ||
		!bytes.Equal(verified.Artifact, stmt.Artifact) || verified.Seq != stmt.Seq {
		return fmt.Errorf("%w: statement does not match envelope", ErrRefused)
	}
	if d.LocalPeer != nil && !bytes.Equal(verified.Peer, d.LocalPeer) {
		return fmt.Errorf("%w: refusing to publish another peer's statement", ErrRefused)
	}
	_, err = d.Store.Put(envelope, time.Time{})
	return err
}

func (d *LocalDHT) FindProviders(_ context.Context, key []byte) ([]*statement.Statement, error) {
	var out []*statement.Statement
	for _, env := range d.Store.EnvelopesForKey(key, time.Time{}) {
		if stmt, err := statement.Verify(env, time.Time{}); err == nil {
			out = append(out, stmt)
		}
	}
	return out, nil
}

func (d *LocalDHT) PutManifest(_ context.Context, artifactID, manifestBytes []byte) error {
	if err := VerifyManifestBytes(artifactID, manifestBytes); err != nil {
		return err
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	// Bounded manifest cache: evict an arbitrary (oldest-inserted is
	// not tracked; map order) entry when full. Manifests are
	// hash-pinned and re-fetchable, so eviction is safe.
	const maxLocalManifests = 512
	key := string(statement.ManifestKey(artifactID))
	if _, ok := d.manifests[key]; !ok && len(d.manifests) >= maxLocalManifests {
		for k := range d.manifests {
			delete(d.manifests, k)
			break
		}
	}
	d.manifests[key] = append([]byte(nil), manifestBytes...)
	return nil
}

func (d *LocalDHT) GetManifest(_ context.Context, artifactID []byte) ([]byte, error) {
	if len(artifactID) != 32 {
		return nil, fmt.Errorf("%w: artifactId must be 32 bytes", ErrRefused)
	}
	d.mu.Lock()
	b := d.manifests[string(statement.ManifestKey(artifactID))]
	d.mu.Unlock()
	if b == nil {
		return nil, nil
	}
	// Verify on the way out too: stored bytes are never trusted
	// (LOW: LocalDHT previously returned unchecked garbage).
	if err := VerifyManifestBytes(artifactID, b); err != nil {
		d.mu.Lock()
		delete(d.manifests, string(statement.ManifestKey(artifactID)))
		d.mu.Unlock()
		return nil, err
	}
	return append([]byte(nil), b...), nil
}

// FindProvidersForLeaf is the fetcher's one-lookup path: range key for
// the needed leaf, filtered to statements actually covering it.
func FindProvidersForLeaf(ctx context.Context, dht DHT, artifactID []byte,
	fileIndex, leafIndex uint64) ([]*statement.Statement, error) {
	if fileIndex >= statement.MaxFilesPerArtifact ||
		leafIndex >= statement.MaxLeavesPerFile {
		return nil, fmt.Errorf("%w: file/leaf index out of bounds", ErrRefused)
	}
	key := statement.RangeKey(artifactID, uint32(fileIndex),
		uint32(leafIndex/statement.ShardLeaves))
	stmts, err := dht.FindProviders(ctx, key)
	if err != nil {
		return nil, err
	}
	out := stmts[:0]
	for _, s := range stmts {
		if s.Covers(fileIndex, leafIndex) {
			out = append(out, s)
		}
	}
	return out, nil
}
