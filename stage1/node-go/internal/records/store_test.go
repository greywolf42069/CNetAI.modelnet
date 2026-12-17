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
