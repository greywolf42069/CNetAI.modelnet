package node

import (
	"bytes"
	"context"
	"crypto/sha256"
	"testing"
	"time"

	pubsub "github.com/libp2p/go-libp2p-pubsub"
	"github.com/libp2p/go-libp2p/core/peer"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/merkle"
	"modelnet/node-go/internal/statement"
	"modelnet/node-go/internal/transport"
)

// Two real libp2p hosts on loopback: connect, fetch a chunk over
// /modelnet/chunk/1.0.0, verify-before-store admit it, fetch have +
// manifest, and round-trip a provider statement through the private
// Kademlia DHT. This is a same-machine smoke test — it does NOT
// exercise NAT traversal (Lane 3 done-criterion needs two real
// machines behind real NATs).

type testSource struct {
	leaves   [][]byte
	proofs   [][][]byte
	manifest []byte
	envelope []byte
}

func (s testSource) Leaf(_ context.Context, _ []byte, _, i uint64) ([]byte, [][]byte, bool) {
	if i >= uint64(len(s.leaves)) {
		return nil, nil, false
	}
	return s.leaves[i], s.proofs[i], true
}
func (s testSource) Manifest(context.Context, []byte) ([]byte, bool) {
	return s.manifest, s.manifest != nil
}
func (s testSource) HaveStatement(context.Context, []byte) ([]byte, bool) {
	return s.envelope, s.envelope != nil
}

type memStore struct{ stored int }

func (s *memStore) StoreVerifiedLeaf(context.Context, []byte, uint64, uint64, []byte, [][]byte) error {
	s.stored++
	return nil
}

func testConfig() Config {
	cfg := DefaultConfig()
	cfg.ListenAddrs = []string{"/ip4/127.0.0.1/tcp/0", "/ip4/127.0.0.1/udp/0/quic-v1"}
	cfg.EnableMDNS = false
	cfg.DHTServerMode = true
	cfg.NAT.EnableRelayClient = false
	cfg.NAT.EnableHolePunching = false
	return cfg
}

func TestTwoNodeChunkFetchAndDHT(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()

	leaves := [][]byte{[]byte("leaf-zero"), []byte("leaf-one")}
	root := merkle.NodeHash(merkle.LeafHash(leaves[0]), merkle.LeafHash(leaves[1]))
	proofs := [][][]byte{{merkle.LeafHash(leaves[1])}, {merkle.LeafHash(leaves[0])}}
	manifest := []byte("test-manifest-bytes")
	artifact := sha256.Sum256(manifest)

	serverID, _ := identity.Generate()
	envelope, err := statement.Build(serverID, artifact[:],
		[]statement.Range{{File: 0, Lo: 0, Hi: 2}},
		[]string{"/ip4/127.0.0.1/tcp/4001"}, nil, 1, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	src := testSource{leaves, proofs, manifest, envelope}
	server, err := New(ctx, serverID, testConfig(),
		&transport.Handlers{Leaves: src, Manifests: src, Have: src})
	if err != nil {
		t.Fatal(err)
	}
	defer server.Close()

	clientID, _ := identity.Generate()
	empty := testSource{}
	client, err := New(ctx, clientID, testConfig(),
		&transport.Handlers{Leaves: empty, Manifests: empty, Have: empty})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()

	if err := client.Connect(ctx, server.Addrs()[0]); err != nil {
		t.Fatal(err)
	}

	// Chunk fetch + verify-before-store.
	resp, err := client.FetchChunk(ctx, server.PeerID(),
		transport.ChunkRequest{ArtifactID: artifact[:], FileIndex: 0, LeafStart: 0, LeafCount: 2, WantProof: true})
	if err != nil {
		t.Fatal(err)
	}
	if resp.Status != transport.StatusOK || len(resp.Leaves) != 2 {
		t.Fatalf("chunk response: %+v", resp)
	}
	store := &memStore{}
	for i := range resp.Leaves {
		if err := transport.AdmitChunk(ctx, store, nil, artifact[:], root, 2, 0,
			uint64(i), resp.Leaves[i], resp.Proofs[i]); err != nil {
			t.Fatalf("admit leaf %d: %v", i, err)
		}
	}
	if store.stored != 2 {
		t.Fatalf("stored %d leaves, want 2", store.stored)
	}

	// Manifest + have.
	status, body, err := client.FetchManifest(ctx, server.PeerID(), artifact[:])
	if err != nil || status != transport.StatusOK || !bytes.Equal(body, manifest) {
		t.Fatalf("manifest fetch: %d %q %v", status, body, err)
	}
	status, env, err := client.FetchHave(ctx, server.PeerID(), artifact[:])
	if err != nil || status != transport.StatusOK {
		t.Fatalf("have fetch: %d %v", status, err)
	}
	if _, err := statement.Verify(env, time.Time{}); err != nil {
		t.Fatalf("have envelope does not verify: %v", err)
	}

	// DHT: bootstrap after connect so routing tables populate, then
	// server publishes and client finds via range key.
	for _, n := range []*Node{server, client} {
		if err := n.DHT.Bootstrap(ctx); err != nil {
			t.Fatal(err)
		}
	}
	for deadline := time.Now().Add(15 * time.Second); ; {
		if server.DHT.RoutingTableSize() > 0 && client.DHT.RoutingTableSize() > 0 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("routing tables empty: server=%d client=%d",
				server.DHT.RoutingTableSize(), client.DHT.RoutingTableSize())
		}
		time.Sleep(200 * time.Millisecond)
	}
	stmt, _ := statement.Verify(envelope, time.Time{})
	if err := server.DHT.PublishStatement(ctx, stmt, envelope); err != nil {
		t.Fatalf("publish statement: %v", err)
	}
	// Small DHT: give provider records a moment to settle, retry.
	var found []*statement.Statement
	for deadline := time.Now().Add(20 * time.Second); time.Now().Before(deadline); {
		found, err = client.DHT.FindProviders(ctx,
			statement.RangeKey(artifact[:], 0, 0))
		if err == nil && len(found) == 1 {
			break
		}
		time.Sleep(500 * time.Millisecond)
	}
	if len(found) != 1 || found[0].Seq != 1 {
		t.Fatalf("DHT find providers: %v (err %v)", found, err)
	}

	// Manifest via DHT value.
	if err := server.DHT.PutManifest(ctx, artifact[:], manifest); err != nil {
		t.Fatalf("put manifest: %v", err)
	}
	got, err := client.DHT.GetManifest(ctx, artifact[:])
	if err != nil || !bytes.Equal(got, manifest) {
		t.Fatalf("get manifest: %q %v", got, err)
	}
}

// Default NAT config (relay client + hole punching on, no static
// relays) must construct without panicking — regression test for
// go-libp2p AutoRelay requiring a peer source.
func TestDefaultNATConfigConstructs(t *testing.T) {
	cfg := DefaultConfig()
	cfg.ListenAddrs = []string{"/ip4/127.0.0.1/tcp/0"}
	cfg.EnableMDNS = false
	id, _ := identity.Generate()
	empty := testSource{}
	n, err := New(context.Background(), id, cfg,
		&transport.Handlers{Leaves: empty, Manifests: empty, Have: empty})
	if err != nil {
		t.Fatal(err)
	}
	defer n.Close()
	if n.PeerID() != id.PeerIDString() {
		t.Fatalf("peer id %s != identity %s", n.PeerID(), id.PeerIDString())
	}
}

func TestHaveValidator(t *testing.T) {
	id, _ := identity.Generate()
	artifact := bytes.Repeat([]byte{0xab}, 32)
	env, err := statement.Build(id, artifact, []statement.Range{{File: 0, Lo: 0, Hi: 1}},
		nil, nil, 1, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	from, err := peer.Decode(id.PeerIDString())
	if err != nil {
		t.Fatal(err)
	}
	if got := ValidateHaveMessage(from, env); got != pubsub.ValidationAccept {
		t.Fatalf("valid have rejected: %v", got)
	}
	other, _ := identity.Generate()
	otherID, _ := peer.Decode(other.PeerIDString())
	if got := ValidateHaveMessage(otherID, env); got != pubsub.ValidationReject {
		t.Fatal("have gossiping someone else's statement accepted")
	}
	if got := ValidateHaveMessage(from, []byte("garbage")); got != pubsub.ValidationReject {
		t.Fatal("garbage have accepted")
	}
}

// M2 regression: DHT Select equal-seq ties break by envelope bytes,
// never arrival order — both orderings select the same record.
func TestValidatorSelectEqualSeqDeterministic(t *testing.T) {
	id, _ := identity.Generate()
	artifact := bytes.Repeat([]byte{0xab}, 32)
	mk := func(hi uint64) []byte {
		env, err := statement.Build(id, artifact,
			[]statement.Range{{File: 0, Lo: 0, Hi: hi}},
			nil, nil, 5, time.Hour, time.Time{})
		if err != nil {
			t.Fatal(err)
		}
		return env
	}
	a, b := mk(10), mk(5)
	v := modelnetValidator{}
	i1, err := v.Select("/modelnet/stmt/x/y", [][]byte{a, b})
	if err != nil {
		t.Fatal(err)
	}
	i2, err := v.Select("/modelnet/stmt/x/y", [][]byte{b, a})
	if err != nil {
		t.Fatal(err)
	}
	picked1 := [][]byte{a, b}[i1]
	picked2 := [][]byte{b, a}[i2]
	if !bytes.Equal(picked1, picked2) {
		t.Fatal("equal-seq Select depends on arrival order")
	}
	// Higher seq wins regardless of order.
	newer, err := statement.Build(id, artifact,
		[]statement.Range{{File: 0, Lo: 0, Hi: 3}},
		nil, nil, 6, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	i3, err := v.Select("/modelnet/stmt/x/y", [][]byte{a, newer})
	if err != nil || i3 != 1 {
		t.Fatalf("higher seq not selected: %d %v", i3, err)
	}
}
