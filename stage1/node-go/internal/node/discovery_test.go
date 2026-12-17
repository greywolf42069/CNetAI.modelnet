package node

import (
	"bytes"
	"context"
	"fmt"
	"testing"
	"time"

	"github.com/libp2p/go-libp2p/core/peer"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/statement"
	"modelnet/node-go/internal/transport"
)

// GO-2024-3218 fallback (TRANSPORT.md §6): passive /have index into
// the capped store + merged lookup + bounded solicitation, so DHT
// censorship/emptiness alone cannot hide a provider.

func discoveryPair(t *testing.T, serverHave testSource, mutate func(*Config)) (*Node, *Node, *identity.Identity) {
	t.Helper()
	ctx := context.Background()
	serverID, _ := identity.Generate()
	cfg := testConfig()
	if mutate != nil {
		mutate(&cfg)
	}
	empty := testSource{}
	server, err := New(ctx, serverID, cfg,
		&transport.Handlers{Leaves: empty, Manifests: empty, Have: serverHave})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { server.Close() })
	clientID, _ := identity.Generate()
	client, err := New(ctx, clientID, cfg,
		&transport.Handlers{Leaves: empty, Manifests: empty, Have: empty})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { client.Close() })
	if err := client.Connect(ctx, server.Addrs()[0]); err != nil {
		t.Fatal(err)
	}
	return server, client, serverID
}

// Two-node, DHT DISABLED on both, solicitation disabled on the
// client, server's /have handler serves NOT_HAVE: the provider is
// found purely from the passive gossip index via merged lookup.
func TestDiscoveryGossipIndexDHTDisabled(t *testing.T) {
	artifact := bytes.Repeat([]byte{0x42}, 32)
	server, client, serverID := discoveryPair(t, testSource{}, func(cfg *Config) {
		cfg.DisableDHT = true
		cfg.SolicitationFanout = -1 // passive only: prove the index leg
	})
	if server.DHT != nil || client.DHT != nil {
		t.Fatal("DHT constructed despite DisableDHT")
	}
	env, err := statement.Build(serverID, artifact,
		[]statement.Range{{File: 0, Lo: 0, Hi: 10}},
		[]string{server.Addrs()[0]}, nil, 1, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	// Gossip mesh forms asynchronously; providers republish
	// periodically in production. Republish until indexed.
	deadline := time.Now().Add(20 * time.Second)
	for {
		if err := server.Gossip.PublishHave(ctx, env); err != nil {
			t.Fatal(err)
		}
		found, err := client.FindProvidersForArtifact(ctx, artifact)
		if err == nil && len(found) == 1 {
			if !bytes.Equal(found[0].Peer, serverID.PeerIDBytes()) || found[0].Seq != 1 {
				t.Fatalf("merged lookup found wrong provider: %+v", found[0])
			}
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("provider not found via gossip index (found=%v err=%v, indexed=%d)",
				found, err, len(client.Gossip.IndexedProviders(statement.ArtifactKey(artifact))))
		}
		time.Sleep(500 * time.Millisecond)
	}
	// Range-key merged lookup and leaf lookup see it too.
	if found, err := client.FindProviders(ctx, statement.RangeKey(artifact, 0, 0)); err != nil || len(found) != 1 {
		t.Fatalf("range-key merged lookup: %v %v", found, err)
	}
	if found, err := client.FindProvidersForLeaf(ctx, artifact, 0, 5); err != nil || len(found) != 1 {
		t.Fatalf("leaf merged lookup: %v %v", found, err)
	}
	if found, err := client.FindProvidersForLeaf(ctx, artifact, 0, 500); err != nil || len(found) != 0 {
		t.Fatalf("leaf outside ranges: %v %v, want empty", found, err)
	}
}

// Two-node, DHT enabled but EMPTY (nothing ever published to it —
// the censorship shape), solicitation disabled: merged lookup
// still finds the gossiping provider, and the DHT leg is bounded.
func TestDiscoveryGossipIndexDHTEmpty(t *testing.T) {
	artifact := bytes.Repeat([]byte{0x43}, 32)
	server, client, serverID := discoveryPair(t, testSource{}, func(cfg *Config) {
		cfg.SolicitationFanout = -1
		cfg.DiscoveryDHTTimeout = 3 * time.Second
	})
	if client.DHT == nil {
		t.Fatal("DHT unexpectedly disabled")
	}
	env, err := statement.Build(serverID, artifact,
		[]statement.Range{{File: 0, Lo: 0, Hi: 10}},
		[]string{server.Addrs()[0]}, nil, 7, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	deadline := time.Now().Add(30 * time.Second)
	for {
		if err := server.Gossip.PublishHave(ctx, env); err != nil {
			t.Fatal(err)
		}
		found, err := client.FindProvidersForArtifact(ctx, artifact)
		if err == nil && len(found) == 1 && found[0].Seq == 7 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("provider not found with empty DHT (found=%v err=%v)", found, err)
		}
		time.Sleep(500 * time.Millisecond)
	}
}

// Solicitation last resort: DHT disabled, nothing gossiped (index
// empty), server answers /have directly. Merged lookup solicits
// the known peer, verifies + binds the answer, and indexes it.
func TestDiscoverySolicitationLastResort(t *testing.T) {
	artifact := bytes.Repeat([]byte{0x44}, 32)
	// Envelope needs the server identity, which discoveryPair
	// generates; use a placeholder source swapped after build via
	// a second pair is awkward — build pair with empty have, then
	// point handlers at the envelope (same package, test only).
	server, client, serverID := discoveryPair(t, testSource{}, func(cfg *Config) {
		cfg.DisableDHT = true
	})
	env, err := statement.Build(serverID, artifact,
		[]statement.Range{{File: 0, Lo: 0, Hi: 10}},
		[]string{server.Addrs()[0]}, nil, 3, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	server.Handlers.Have = testSource{envelope: env}
	if got := client.Gossip.IndexedProviders(statement.ArtifactKey(artifact)); len(got) != 0 {
		t.Fatalf("index not empty before solicitation: %d", len(got))
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	found, err := client.FindProvidersForArtifact(ctx, artifact)
	if err != nil || len(found) != 1 || found[0].Seq != 3 {
		t.Fatalf("solicitation lookup: %v %v", found, err)
	}
	if got := client.Gossip.IndexedProviders(statement.ArtifactKey(artifact)); len(got) != 1 {
		t.Fatalf("solicited statement not indexed: %d", len(got))
	}
	// Unknown artifact: solicitation gets NOT_HAVE, empty, no error.
	other := bytes.Repeat([]byte{0x45}, 32)
	if found, err := client.FindProvidersForArtifact(ctx, other); err != nil || len(found) != 0 {
		t.Fatalf("unknown artifact lookup: %v %v, want empty nil", found, err)
	}
}

// Index admission: unverifiable and third-party statements never
// enter the passive index.
func TestGossipIndexRejectsUnverifiedAndThirdParty(t *testing.T) {
	artifact := bytes.Repeat([]byte{0x46}, 32)
	_, client, _ := discoveryPair(t, testSource{}, func(cfg *Config) {
		cfg.DisableDHT = true
	})
	provider, _ := identity.Generate()
	env, err := statement.Build(provider, artifact,
		[]statement.Range{{File: 0, Lo: 0, Hi: 1}}, nil, nil, 1, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	providerFrom, _ := peer.Decode(provider.PeerIDString())
	other, _ := identity.Generate()
	otherFrom, _ := peer.Decode(other.PeerIDString())
	client.Gossip.indexHave(otherFrom, env) // third-party gossip
	client.Gossip.indexHave(providerFrom, []byte("garbage"))
	if got := client.Gossip.IndexedProviders(statement.ArtifactKey(artifact)); len(got) != 0 {
		t.Fatalf("unverified/third-party statement indexed: %d", len(got))
	}
	client.Gossip.indexHave(providerFrom, env)
	if got := client.Gossip.IndexedProviders(statement.ArtifactKey(artifact)); len(got) != 1 {
		t.Fatalf("verified originator statement not indexed: %d", len(got))
	}
}

// Merge semantics: highest seq wins across legs, equal-seq ties
// break by smallest envelope, diversity cap keeps minority groups.
func TestMergeProviderEnvelopes(t *testing.T) {
	artifact := bytes.Repeat([]byte{0x47}, 32)
	id, _ := identity.Generate()
	mk := func(seq uint64, hi uint64, payout []byte) providerEnvelope {
		env, err := statement.Build(id, artifact,
			[]statement.Range{{File: 0, Lo: 0, Hi: hi}}, nil, payout, seq, time.Hour, time.Time{})
		if err != nil {
			t.Fatal(err)
		}
		stmt, err := statement.Verify(env, time.Time{})
		if err != nil {
			t.Fatal(err)
		}
		return providerEnvelope{stmt, env}
	}
	old, newer := mk(1, 10, nil), mk(2, 10, nil)
	if got := mergeProviderEnvelopes(nil, []providerEnvelope{old}, []providerEnvelope{newer}); len(got) != 1 || got[0].Seq != 2 {
		t.Fatalf("highest seq did not win: %+v", got)
	}
	a, b := mk(5, 10, nil), mk(5, 3, nil)
	want := a
	if bytes.Compare(b.envelope, a.envelope) < 0 {
		want = b
	}
	for _, lists := range [][2][]providerEnvelope{
		{{a}, {b}}, {{b}, {a}},
	} {
		got := mergeProviderEnvelopes(nil, lists[0], lists[1])
		if len(got) != 1 || got[0].Ranges[0].Hi != want.stmt.Ranges[0].Hi {
			t.Fatalf("equal-seq tie not smallest-envelope: %+v want hi=%d", got, want.stmt.Ranges[0].Hi)
		}
	}
	// Diversity cap: 64 same-payout + 1 diverse -> diverse kept.
	payout := bytes.Repeat([]byte{0xaa}, 20)
	var flood []providerEnvelope
	for i := 0; i < statement.MaxRecordsPerKey; i++ {
		sid, _ := identity.Generate()
		env, err := statement.Build(sid, artifact,
			[]statement.Range{{File: 0, Lo: 0, Hi: 1}}, nil, payout, 1, time.Hour, time.Time{})
		if err != nil {
			t.Fatal(err)
		}
		stmt, _ := statement.Verify(env, time.Time{})
		flood = append(flood, providerEnvelope{stmt, env})
	}
	diverse := mk(1, 1, bytes.Repeat([]byte{0xbb}, 20))
	got := mergeProviderEnvelopes(nil, flood, []providerEnvelope{diverse})
	if len(got) != statement.MaxRecordsPerKey {
		t.Fatalf("merged cap: %d, want %d", len(got), statement.MaxRecordsPerKey)
	}
	kept := false
	for _, stmt := range got {
		if bytes.Equal(stmt.Peer, id.PeerIDBytes()) {
			kept = true
		}
	}
	if !kept {
		t.Fatal("diversity cap dropped the minority-group provider")
	}
}

// Gate LOW: FindProviders selection is hard-bounded on an
// all-invalid flood — seen-set/fetch count capped, duplicates
// fetch once, valid records past the cap are not examined.
func TestFindProvidersSelectionBounded(t *testing.T) {
	artifact := bytes.Repeat([]byte{0x48}, 32)
	key := statement.ArtifactKey(artifact)
	ctx := context.Background()
	mkInfos := func(n int) []peer.AddrInfo {
		infos := make([]peer.AddrInfo, n)
		for i := range infos {
			infos[i] = peer.AddrInfo{ID: peer.ID(fmt.Sprintf("peer-%d", i))}
		}
		return infos
	}
	fetches := 0
	garbage := func(context.Context, peer.ID) ([]byte, error) {
		fetches++
		return []byte("garbage"), nil
	}
	out, err := selectProviderEnvelopes(ctx, mkInfos(2000), key, garbage)
	if err != nil || len(out) != 0 {
		t.Fatalf("invalid flood: out=%d err=%v", len(out), err)
	}
	if fetches != maxFindProvidersExamined {
		t.Fatalf("fetches %d, want hard cap %d", fetches, maxFindProvidersExamined)
	}
	// Duplicates fetch once.
	fetches = 0
	dup := mkInfos(1)
	dups := make([]peer.AddrInfo, 0, 100)
	for i := 0; i < 100; i++ {
		dups = append(dups, dup[0])
	}
	if _, err := selectProviderEnvelopes(ctx, dups, key, garbage); err != nil {
		t.Fatal(err)
	}
	if fetches != 1 {
		t.Fatalf("duplicate infos fetched %d times, want 1", fetches)
	}
	// A valid record after the examination cap is not reached;
	// within the cap it is returned.
	id, _ := identity.Generate()
	env, err := statement.Build(id, artifact,
		[]statement.Range{{File: 0, Lo: 0, Hi: 1}}, nil, nil, 1, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	validID, _ := peer.Decode(id.PeerIDString())
	fetchValid := func(_ context.Context, pid peer.ID) ([]byte, error) {
		if pid == validID {
			return env, nil
		}
		return []byte("garbage"), nil
	}
	late := append(mkInfos(maxFindProvidersExamined), peer.AddrInfo{ID: validID})
	if out, _ := selectProviderEnvelopes(ctx, late, key, fetchValid); len(out) != 0 {
		t.Fatalf("valid record past cap examined: %d", len(out))
	}
	early := append(mkInfos(10), peer.AddrInfo{ID: validID})
	if out, _ := selectProviderEnvelopes(ctx, early, key, fetchValid); len(out) != 1 {
		t.Fatalf("valid record within cap not returned: %d", len(out))
	}
}

// Solicitation rate limits: per-(peer,artifact) interval + global.
func TestSolicitationLimiter(t *testing.T) {
	l := newSolicitationLimiter()
	now := time.Now()
	art := bytes.Repeat([]byte{0x49}, 32)
	otherArt := bytes.Repeat([]byte{0x4a}, 32)
	p := peer.ID("peer-a")
	if !l.allow(p, art, now) {
		t.Fatal("first solicitation denied")
	}
	if l.allow(p, art, now.Add(time.Second)) {
		t.Fatal("re-solicitation within interval allowed")
	}
	if !l.allow(p, otherArt, now.Add(time.Second)) {
		t.Fatal("different artifact denied")
	}
	if !l.allow(p, art, now.Add(61*time.Second)) {
		t.Fatal("solicitation after interval denied")
	}
}
