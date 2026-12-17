package records

import (
	"bytes"
	"context"
	"testing"
	"time"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/statement"
)

func TestStoreAdmissionAndStaleSeq(t *testing.T) {
	now := time.Unix(1700000001, 0)
	id, _ := identity.Generate()
	artifact := bytes.Repeat([]byte{0xab}, 32)
	mk := func(seq uint64) []byte {
		env, err := statement.Build(id, artifact,
			[]statement.Range{{File: 0, Lo: 0, Hi: 100}}, nil, nil, seq, time.Hour, time.Unix(1700000000, 0))
		if err != nil {
			t.Fatal(err)
		}
		return env
	}
	s := NewStore()
	if _, err := s.Put(mk(5), now); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Put(mk(4), now); err == nil {
		t.Fatal("stale seq admitted")
	}
	if _, err := s.Put(mk(6), now); err != nil {
		t.Fatalf("newer seq refused: %v", err)
	}
	if got := s.ProvidersForLeaf(artifact, 0, 50, now); len(got) != 1 || got[0].Seq != 6 {
		t.Fatalf("providers for leaf: %+v", got)
	}
	if got := s.ProvidersForLeaf(artifact, 0, 500, now); len(got) != 0 {
		t.Fatal("provider returned for uncovered leaf")
	}
	// Expiry prunes, never serves.
	if got := s.ProvidersForArtifact(artifact, time.Unix(1700000000+3601, 0)); len(got) != 0 {
		t.Fatal("expired record served")
	}
	// Garbage refused.
	if _, err := s.Put([]byte{0x01, 0x02}, now); err == nil {
		t.Fatal("garbage envelope admitted")
	}
}

// M2 + H3 regression: equal-seq replay refused (byte-identical
// re-put idempotent), wide statement refused by arithmetic key count,
// out-of-bounds leaf lookup never truncates onto another key.
func TestEqualSeqReplayAndWideStatementRefused(t *testing.T) {
	now := time.Unix(1700000001, 0)
	id, _ := identity.Generate()
	artifact := bytes.Repeat([]byte{0xab}, 32)
	mk := func(ranges []statement.Range, payout []byte, seq uint64) []byte {
		env, err := statement.Build(id, artifact, ranges, nil, payout,
			seq, time.Hour, time.Unix(1700000000, 0))
		if err != nil {
			t.Fatal(err)
		}
		return env
	}
	s := NewStore()
	held := mk([]statement.Range{{File: 0, Lo: 0, Hi: 10}},
		bytes.Repeat([]byte{0xbb}, 20), 5)
	if _, err := s.Put(held, now); err != nil {
		t.Fatal(err)
	}
	replay := mk([]statement.Range{{File: 0, Lo: 0, Hi: 5}},
		bytes.Repeat([]byte{0xaa}, 20), 5)
	if _, err := s.Put(replay, now); err == nil {
		t.Fatal("equal-seq replay admitted (rollback)")
	}
	got := s.ProvidersForArtifact(artifact, now)
	if len(got) != 1 || got[0].Ranges[0].Hi != 10 ||
		!bytes.Equal(got[0].Payout, bytes.Repeat([]byte{0xbb}, 20)) {
		t.Fatalf("held record rolled back: %+v", got)
	}
	if _, err := s.Put(held, now); err != nil {
		t.Fatalf("byte-identical re-put refused: %v", err)
	}
	// Wide statement: 1025 keys > 512 cap, refused by counting.
	wide := mk([]statement.Range{{File: 0, Lo: 0, Hi: statement.MaxLeavesPerFile}},
		nil, 6)
	if _, err := s.Put(wide, now); err == nil {
		t.Fatal("wide statement admitted over per-peer key cap")
	}
	// fileIndex 2^32 / leaf 2^32 must not truncate onto file0/shard0.
	if got := s.ProvidersForLeaf(artifact, 1<<32, 5, now); len(got) != 0 {
		t.Fatal("truncated fileIndex matched file 0")
	}
	if got := s.ProvidersForLeaf(artifact, 0, 1<<32, now); len(got) != 0 {
		t.Fatal("truncated leafIndex matched shard 0")
	}
}

func TestLocalDHTRoundTrip(t *testing.T) {
	dht := NewLocalDHT()
	id, _ := identity.Generate()
	artifact := bytes.Repeat([]byte{0xcd}, 32)
	env, err := statement.Build(id, artifact, []statement.Range{{File: 0, Lo: 0, Hi: 10}},
		nil, nil, 1, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	stmt, err := statement.Verify(env, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	if err := dht.PublishStatement(context.Background(), stmt, env); err != nil {
		t.Fatal(err)
	}
	found, err := FindProvidersForLeaf(context.Background(), dht, artifact, 0, 5)
	if err != nil || len(found) != 1 {
		t.Fatalf("find providers: %v %v", found, err)
	}
}
