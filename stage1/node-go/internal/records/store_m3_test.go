package records

import (
	"bytes"
	"context"
	"crypto/sha256"
	"fmt"
	"testing"
	"time"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/statement"
)

func mkEnv(t *testing.T, id *identity.Identity, artifact, payout []byte, addrs []string, seq uint64, now time.Time) []byte {
	t.Helper()
	env, err := statement.Build(id, artifact,
		[]statement.Range{{File: 0, Lo: 0, Hi: 100}}, addrs, payout, seq, time.Hour, now)
	if err != nil {
		t.Fatal(err)
	}
	return env
}

// M3 audit replay: 64 Sybils fill the artifact bucket; the honest
// 65th provider must be admitted (evicting a Sybil), not refused.
func TestStoreFloodDoesNotEclipseHonest65th(t *testing.T) {
	now := time.Unix(1700000000, 0)
	artifact := bytes.Repeat([]byte{0xab}, 32)
	s := NewStore()
	for i := 0; i < statement.MaxRecordsPerKey; i++ {
		id, _ := identity.Generate()
		if _, err := s.Put(mkEnv(t, id, artifact, nil, nil, 1, now), now); err != nil {
			t.Fatalf("sybil %d refused before bucket full: %v", i, err)
		}
	}
	honest, _ := identity.Generate()
	if _, err := s.Put(mkEnv(t, honest, artifact, bytes.Repeat([]byte{0x11}, 20), nil, 1, now), now); err != nil {
		t.Fatalf("honest 65th provider refused (eclipse): %v", err)
	}
	providers := s.ProvidersForArtifact(artifact, now)
	if len(providers) != statement.MaxRecordsPerKey {
		t.Fatalf("bucket size %d, want cap %d", len(providers), statement.MaxRecordsPerKey)
	}
	found := false
	for _, p := range providers {
		if bytes.Equal(p.Peer, honest.PeerIDBytes()) {
			found = true
		}
	}
	if !found {
		t.Fatal("honest provider not in bucket after admission")
	}
}

// Diversity: a same-payout flood group sheds before a diverse
// incumbent when a newcomer arrives at a full bucket.
func TestStoreDiversityEviction(t *testing.T) {
	now := time.Unix(1700000000, 0)
	artifact := bytes.Repeat([]byte{0xab}, 32)
	s := NewStoreWithOptions(StoreOptions{MaxPerKey: 4})
	floodPayout := bytes.Repeat([]byte{0xaa}, 20)
	var floodIDs []*identity.Identity
	for i := 0; i < 3; i++ {
		id, _ := identity.Generate()
		floodIDs = append(floodIDs, id)
		if _, err := s.Put(mkEnv(t, id, artifact, floodPayout, nil, 1, now.Add(time.Duration(i)*time.Second)), now.Add(time.Duration(i)*time.Second)); err != nil {
			t.Fatal(err)
		}
	}
	diverse, _ := identity.Generate()
	if _, err := s.Put(mkEnv(t, diverse, artifact, bytes.Repeat([]byte{0xbb}, 20), nil, 1, now), now); err != nil {
		t.Fatal(err)
	}
	// Bucket full (3 flood + 1 diverse). Newcomer with its own payout
	// must evict the oldest flood entry, not the diverse incumbent.
	newcomer, _ := identity.Generate()
	if _, err := s.Put(mkEnv(t, newcomer, artifact, bytes.Repeat([]byte{0xcc}, 20), nil, 1, now), now); err != nil {
		t.Fatal(err)
	}
	present := map[string]bool{}
	for _, p := range s.ProvidersForArtifact(artifact, now) {
		present[string(p.Peer)] = true
	}
	if !present[string(diverse.PeerIDBytes())] {
		t.Fatal("diverse incumbent evicted instead of flood group member")
	}
	if present[string(floodIDs[0].PeerIDBytes())] {
		t.Fatal("oldest flood entry not evicted")
	}
	if !present[string(newcomer.PeerIDBytes())] {
		t.Fatal("newcomer not admitted")
	}
}

// Eviction rate limit: churn is bounded per bucket per minute.
func TestStoreEvictionBudget(t *testing.T) {
	now := time.Unix(1700000000, 0)
	artifact := bytes.Repeat([]byte{0xab}, 32)
	s := NewStoreWithOptions(StoreOptions{MaxPerKey: 2, EvictionsPerMinutePerKey: 1})
	for i := 0; i < 2; i++ {
		id, _ := identity.Generate()
		if _, err := s.Put(mkEnv(t, id, artifact, nil, nil, 1, now), now); err != nil {
			t.Fatal(err)
		}
	}
	id3, _ := identity.Generate()
	if _, err := s.Put(mkEnv(t, id3, artifact, nil, nil, 1, now), now); err != nil {
		t.Fatalf("first eviction refused: %v", err)
	}
	id4, _ := identity.Generate()
	if _, err := s.Put(mkEnv(t, id4, artifact, nil, nil, 1, now), now); err == nil {
		t.Fatal("second eviction within a minute admitted over budget")
	}
	// After the window, admission works again. Statement issued at
	// the later time so it is not expired.
	later := now.Add(61 * time.Second)
	if _, err := s.Put(mkEnv(t, id4, artifact, nil, nil, 1, later), later); err != nil {
		t.Fatalf("eviction after budget window refused: %v", err)
	}
}

// M3: seq tombstones are pruned after expiry+grace (seq can reset),
// retained within grace (replay still refused), and capped.
func TestSeqTombstonePruningAndCap(t *testing.T) {
	t0 := time.Unix(1700000000, 0)
	artifact := bytes.Repeat([]byte{0xab}, 32)
	s := NewStore()
	id, _ := identity.Generate()
	if _, err := s.Put(mkEnv(t, id, artifact, nil, nil, 5, t0), t0); err != nil {
		t.Fatal(err)
	}
	// Expired but within grace: record gone, tombstone retained,
	// stale-seq replay (issued fresh, seq 4) still refused.
	within := t0.Add(time.Hour + time.Minute)
	if got := s.ProvidersForArtifact(artifact, within); len(got) != 0 {
		t.Fatal("expired record served")
	}
	if s.Tombstones() != 1 {
		t.Fatalf("tombstones %d, want 1 retained within grace", s.Tombstones())
	}
	if _, err := s.Put(mkEnv(t, id, artifact, nil, nil, 4, within), within); err == nil {
		t.Fatal("stale seq admitted within tombstone grace")
	}
	// Past expiry+grace: tombstone pruned, seq may reset.
	after := t0.Add(2*time.Hour + time.Minute)
	s.PruneExpired(after)
	if s.Tombstones() != 0 {
		t.Fatalf("tombstones %d after expiry+grace, want 0 (seq map leak)", s.Tombstones())
	}
	if _, err := s.Put(mkEnv(t, id, artifact, nil, nil, 1, after), after); err != nil {
		t.Fatalf("seq reset after tombstone prune refused: %v", err)
	}

	// Cap: many expired idents' tombstones cannot exceed the bound.
	s2 := NewStoreWithOptions(StoreOptions{MaxTombstones: 10, MaxIdents: 1000})
	for i := 0; i < 20; i++ {
		sid, _ := identity.Generate()
		art := sha256.Sum256([]byte(fmt.Sprintf("art-%d", i)))
		if _, err := s2.Put(mkEnv(t, sid, art[:], nil, nil, 1, t0), t0); err != nil {
			t.Fatal(err)
		}
	}
	s2.PruneExpired(t0.Add(time.Hour + time.Minute)) // expired, within grace
	if got := s2.Tombstones(); got > 10 {
		t.Fatalf("tombstones %d exceeds cap 10", got)
	}
}

// LOW: LocalDHT manifest validation + publish locality.
func TestLocalDHTManifestValidationAndPublishLocality(t *testing.T) {
	ctx := context.Background()
	local, _ := identity.Generate()
	dht := NewLocalDHTForPeer(local.PeerIDBytes())
	manifest := []byte("real-manifest")
	artifact := sha256.Sum256(manifest)

	// Garbage under a manifest key refused; short artifactId no panic.
	if err := dht.PutManifest(ctx, artifact[:], []byte("garbage")); err == nil {
		t.Fatal("garbage manifest accepted by LocalDHT")
	}
	if err := dht.PutManifest(ctx, []byte{1, 2}, manifest); err == nil {
		t.Fatal("short artifactId accepted")
	}
	if _, err := dht.GetManifest(ctx, []byte{1}); err == nil {
		t.Fatal("short artifactId GetManifest accepted")
	}
	if err := dht.PutManifest(ctx, artifact[:], manifest); err != nil {
		t.Fatal(err)
	}
	got, err := dht.GetManifest(ctx, artifact[:])
	if err != nil || !bytes.Equal(got, manifest) {
		t.Fatalf("get manifest: %q %v", got, err)
	}
	// Corrupt the stored bytes behind the API: Get must verify+refuse.
	dht.mu.Lock()
	dht.manifests[string(statement.ManifestKey(artifact[:]))] = []byte("evil")
	dht.mu.Unlock()
	if _, err := dht.GetManifest(ctx, artifact[:]); err == nil {
		t.Fatal("corrupted stored manifest returned unchecked")
	}

	// PublishStatement: only the local peer's statement.
	other, _ := identity.Generate()
	envOther := mkEnv(t, other, artifact[:], nil, nil, 1, time.Now())
	stmtOther, _ := statement.Verify(envOther, time.Time{})
	if err := dht.PublishStatement(ctx, stmtOther, envOther); err == nil {
		t.Fatal("published another peer's statement via LocalDHT")
	}
	envLocal := mkEnv(t, local, artifact[:], nil, nil, 1, time.Now())
	stmtLocal, _ := statement.Verify(envLocal, time.Time{})
	if err := dht.PublishStatement(ctx, stmtLocal, envLocal); err != nil {
		t.Fatalf("local publish refused: %v", err)
	}
	// stmt/envelope mismatch refused.
	if err := dht.PublishStatement(ctx, stmtOther, envLocal); err == nil {
		t.Fatal("stmt/envelope mismatch accepted")
	}
}
