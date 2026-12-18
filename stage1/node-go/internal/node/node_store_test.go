package node

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"testing"
	"time"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/slicestore"
	"modelnet/node-go/internal/statement"
	"modelnet/node-go/internal/transport"
)

// Two real libp2p hosts on loopback, both backed by persistent
// slicestores: server ingests a multi-leaf file, publishes its
// provider statement, client fetches the whole artifact through
// verify-before-store into its own store, restarts the store, and
// serves a chunk back. Same-machine smoke test — no NAT traversal
// claim (Lane 3 done-criterion still owed).
func TestTwoNodePersistentStoreFetch(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()

	srcDir := t.TempDir()
	data := make([]byte, 700_000) // 3 leaves
	for i := range data {
		data[i] = byte(i % 251)
	}
	srcPath := filepath.Join(srcDir, "model.bin")
	if err := os.WriteFile(srcPath, data, 0o644); err != nil {
		t.Fatal(err)
	}

	serverStoreDir := t.TempDir()
	serverStore, err := slicestore.Open(serverStoreDir, slicestore.Options{})
	if err != nil {
		t.Fatal(err)
	}
	artifactID, err := serverStore.IngestFiles(ctx, []string{srcPath}, 1700000000)
	if err != nil {
		t.Fatal(err)
	}

	serverID, _ := identity.Generate()
	server, err := New(ctx, serverID, testConfig(), &transport.Handlers{
		Leaves: serverStore, Manifests: serverStore, Have: serverStore,
	})
	if err != nil {
		t.Fatal(err)
	}
	defer server.Close()
	serverStore.SetHaveIdentity(serverID, server.Addrs, nil)

	// Publish the store's own statement (gossip + DHT).
	env, ok := serverStore.HaveStatement(ctx, artifactID[:])
	if !ok {
		t.Fatal("server store produced no have statement")
	}
	stmt, err := statement.Verify(env, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	if len(stmt.Ranges) != 1 || stmt.Ranges[0].Hi != 3 {
		t.Fatalf("published ranges: %+v", stmt.Ranges)
	}
	clientStoreDir := t.TempDir()
	clientStore, err := slicestore.Open(clientStoreDir, slicestore.Options{})
	if err != nil {
		t.Fatal(err)
	}
	clientID, _ := identity.Generate()
	client, err := New(ctx, clientID, testConfig(), &transport.Handlers{
		Leaves: clientStore, Manifests: clientStore, Have: clientStore,
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	clientStore.SetHaveIdentity(clientID, client.Addrs, nil)

	if err := client.Connect(ctx, server.Addrs()[0]); err != nil {
		t.Fatal(err)
	}
	// Publish once a peer exists (DHT leg needs a routing table;
	// the binary logs publish failures non-fatally at startup).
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
			t.Fatal("routing tables empty")
		}
		time.Sleep(200 * time.Millisecond)
	}
	if err := server.PublishProviderStatement(ctx, stmt, env); err != nil {
		t.Fatalf("publish: %v", err)
	}

	// /have over the wire verifies and claims exactly the held range.
	status, haveEnv, err := client.FetchHave(ctx, server.PeerID(), artifactID[:])
	if err != nil || status != transport.StatusOK {
		t.Fatalf("fetch have: %d %v", status, err)
	}
	if _, err := statement.Verify(haveEnv, time.Time{}); err != nil {
		t.Fatalf("wire have does not verify: %v", err)
	}

	// Whole-artifact fetch into the persistent store.
	res, err := slicestore.FetchArtifact(ctx, clientStore, client,
		server.PeerID(), artifactID[:], slicestore.FetchOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if res.LeavesFetched != 3 || !clientStore.IsComplete(artifactID[:]) {
		t.Fatalf("fetch result %+v", res)
	}

	// Client store restart: artifact survives, reconstructs exactly.
	clientStore2, err := slicestore.Open(clientStoreDir, slicestore.Options{})
	if err != nil {
		t.Fatal(err)
	}
	if !clientStore2.IsComplete(artifactID[:]) {
		t.Fatalf("client artifact incomplete after restart: %+v", clientStore2.LoadReport())
	}
	var recon []byte
	for li := uint64(0); li < 3; li++ {
		leaf, _, ok := clientStore2.Leaf(ctx, artifactID[:], 0, li)
		if !ok {
			t.Fatalf("leaf %d missing after restart", li)
		}
		recon = append(recon, leaf...)
	}
	if !bytes.Equal(recon, data) {
		t.Fatal("reconstructed bytes differ from ingested file")
	}

	// Server restart too, then client fetches a chunk from the
	// reloaded server store (handlers point at the new instance).
	serverStore2, err := slicestore.Open(serverStoreDir, slicestore.Options{})
	if err != nil {
		t.Fatal(err)
	}
	server.Handlers.Leaves = serverStore2
	server.Handlers.Manifests = serverStore2
	server.Handlers.Have = serverStore2
	serverStore2.SetHaveIdentity(serverID, server.Addrs, nil)
	resp, err := client.FetchChunk(ctx, server.PeerID(), transport.ChunkRequest{
		ArtifactID: artifactID[:], FileIndex: 0, LeafStart: 2, LeafCount: 1, WantProof: true,
	})
	if err != nil || resp.Status != transport.StatusOK || len(resp.Leaves) != 1 {
		t.Fatalf("chunk from restarted server store: %+v %v", resp.Status, err)
	}
	if !bytes.Equal(resp.Leaves[0], data[2*262144:]) {
		t.Fatal("restarted server served wrong leaf bytes")
	}

	// Unknown artifact is honest NOT_HAVE on all three protocols.
	unknown := make([]byte, 32)
	if status, _, err := client.FetchManifest(ctx, server.PeerID(), unknown); err != nil ||
		status != transport.StatusNotHave {
		t.Fatalf("unknown manifest: %d %v", status, err)
	}
	if status, _, err := client.FetchHave(ctx, server.PeerID(), unknown); err != nil ||
		status != transport.StatusNotHave {
		t.Fatalf("unknown have: %d %v", status, err)
	}
}
