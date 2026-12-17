// Package records is the provider-record layer: the local capped,
// expiring record store a DHT node enforces on admission
// (TRANSPORT.md §4.2, port of ProviderRecordStore in transport.py),
// and the DHT publish/find interface the libp2p kad-dht wiring
// implements. Admission is fail-closed: unverifiable, expired,
// stale-seq, or over-cap records are refused, never stored. Caps are
// local policy, not consensus — a flooding peer's records are refused,
// the network's attention is not consumed.
package records

import (
	"bytes"
	"context"
	"errors"
	"fmt"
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

// Store is a concurrency-safe local view of provider records: what a
// DHT node stores for keys it is responsible for, and what a client
// caches from lookups.
type Store struct {
	mu         sync.Mutex
	maxPerKey  int
	maxPerPeer int
	byKey      map[string]map[ident]entry // dht key -> ident -> entry
	peerKeys   map[string]map[string]bool // peer -> set of dht keys occupied
	seq        map[ident]uint64           // highest seq admitted
	envelopes  map[ident][]byte           // admitted envelope per ident
}

func NewStore() *Store {
	return &Store{
		maxPerKey:  statement.MaxRecordsPerKey,
		maxPerPeer: statement.MaxRecordsPerPeer,
		byKey:      map[string]map[ident]entry{},
		peerKeys:   map[string]map[string]bool{},
		seq:        map[ident]uint64{},
		envelopes:  map[ident][]byte{},
	}
}

// Put verifies and admits an envelope under every key its statement
// claims, replacing any older statement from the same (peer, artifact)
// everywhere — including keys the new statement no longer claims.
func (s *Store) Put(envelope []byte, now time.Time) (*statement.Statement, error) {
	stmt, err := statement.Verify(envelope, now)
	if err != nil {
		return nil, err
	}
	id := ident{string(stmt.Peer), string(stmt.Artifact)}

	s.mu.Lock()
	defer s.mu.Unlock()
	if prev, ok := s.seq[id]; ok && stmt.Seq < prev {
		return nil, fmt.Errorf("%w: stale seq, newer statement already held", ErrRefused)
	}
	if prev, ok := s.seq[id]; ok && stmt.Seq == prev {
		// Equal-seq replay/equivocation (M2): admitted only if
		// byte-identical to what is already held (idempotent re-put).
		// A captured earlier equal-seq statement with different
		// ranges/payout must not roll the record back.
		if bytes.Equal(envelope, s.envelopes[id]) {
			return stmt, nil
		}
		return nil, fmt.Errorf("%w: equal-seq statement conflicts with held statement", ErrRefused)
	}
	// Count keys arithmetically before materializing any (H3).
	if stmt.KeyCount() > s.maxPerPeer {
		return nil, fmt.Errorf("%w: per-peer record cap exceeded", ErrRefused)
	}
	keys, err := stmt.Keys()
	if err != nil {
		return nil, err
	}
	occupied := s.peerKeys[id.peer]
	newKeys := 0
	for _, k := range keys {
		if !occupied[string(k)] {
			newKeys++
		}
	}
	if len(occupied)+newKeys > s.maxPerPeer {
		return nil, fmt.Errorf("%w: per-peer record cap exceeded", ErrRefused)
	}
	for _, k := range keys {
		bucket := s.byKey[string(k)]
		if _, present := bucket[id]; !present && len(bucket) >= s.maxPerKey {
			return nil, fmt.Errorf("%w: per-key record cap exceeded", ErrRefused)
		}
	}
	s.removeLocked(id)
	if s.peerKeys[id.peer] == nil {
		s.peerKeys[id.peer] = map[string]bool{}
	}
	for _, k := range keys {
		ks := string(k)
		if s.byKey[ks] == nil {
			s.byKey[ks] = map[ident]entry{}
		}
		s.byKey[ks][id] = entry{stmt, append([]byte(nil), envelope...)}
		s.peerKeys[id.peer][ks] = true
	}
	s.seq[id] = stmt.Seq
	s.envelopes[id] = append([]byte(nil), envelope...)
	return stmt, nil
}

func (s *Store) removeLocked(id ident) {
	for ks := range s.peerKeys[id.peer] {
		bucket := s.byKey[ks]
		delete(bucket, id)
		stillPresent := false
		for other := range bucket {
			if other.peer == id.peer {
				stillPresent = true
				break
			}
		}
		if !stillPresent {
			delete(s.peerKeys[id.peer], ks)
		}
		if len(bucket) == 0 {
			delete(s.byKey, ks)
		}
	}
}

// PruneExpired drops expired statements; returns how many idents died.
// Expired records are pruned, never served.
func (s *Store) PruneExpired(now time.Time) int {
	if now.IsZero() {
		now = time.Now()
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	dead := map[ident]bool{}
	for _, bucket := range s.byKey {
		for id, e := range bucket {
			if now.Unix() >= int64(e.stmt.Expires) {
				dead[id] = true
			}
		}
	}
	for id := range dead {
		s.removeLocked(id)
	}
	return len(dead)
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
	seen := map[ident]bool{}
	for _, bucket := range s.byKey {
		for id := range bucket {
			seen[id] = true
		}
	}
	return len(seen)
}

// DHT is the publish/find surface over the private Kademlia DHT
// (/modelnet/kad/1.0.0). The libp2p wiring implements it with kad-dht
// ADD_PROVIDER / GET_PROVIDERS / PUT_VALUE / GET_VALUE; the local
// Store above is what admission looks like on the receiving side.
//
// STUB STATUS: no implementation of this interface ships yet — see
// internal/node. The interface is the contract; LocalDHT below is an
// in-process stand-in for tests and single-node dev, NOT a network.
type DHT interface {
	// PublishStatement stores the envelope under every key the
	// (already verified) statement claims.
	PublishStatement(ctx context.Context, stmt *statement.Statement, envelope []byte) error
	// FindProviders returns verified statements for one DHT key.
	// Unverifiable records from the wire are dropped, never returned.
	FindProviders(ctx context.Context, key []byte) ([]*statement.Statement, error)
	// PutManifest stores small manifest bytes under the manifest key.
	// Callers must have hash-verified them (SHA-256 == artifactId).
	PutManifest(ctx context.Context, artifactID, manifestBytes []byte) error
	// GetManifest returns manifest bytes for artifactID, or nil.
	// Callers MUST hash-verify before use regardless of source.
	GetManifest(ctx context.Context, artifactID []byte) ([]byte, error)
}

// LocalDHT is an in-process DHT stand-in backed by Store. It exercises
// admission, keying, and lookup logic with zero networking; it must
// never be advertised as discovery.
type LocalDHT struct {
	Store     *Store
	mu        sync.Mutex
	manifests map[string][]byte
}

func NewLocalDHT() *LocalDHT {
	return &LocalDHT{Store: NewStore(), manifests: map[string][]byte{}}
}

func (d *LocalDHT) PublishStatement(_ context.Context, _ *statement.Statement, envelope []byte) error {
	_, err := d.Store.Put(envelope, time.Time{})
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
	if len(manifestBytes) > statement.MaxManifestDHTBytes {
		return fmt.Errorf("%w: manifest too large for DHT value", ErrRefused)
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	d.manifests[string(statement.ManifestKey(artifactID))] =
		append([]byte(nil), manifestBytes...)
	return nil
}

func (d *LocalDHT) GetManifest(_ context.Context, artifactID []byte) ([]byte, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	b := d.manifests[string(statement.ManifestKey(artifactID))]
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
