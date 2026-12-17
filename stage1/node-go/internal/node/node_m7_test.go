package node

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base32"
	"encoding/hex"
	"fmt"
	"strings"
	"testing"
	"time"

	ds "github.com/ipfs/go-datastore"
	dssync "github.com/ipfs/go-datastore/sync"
	pubsub "github.com/libp2p/go-libp2p-pubsub"
	recpb "github.com/libp2p/go-libp2p-record/pb"
	"github.com/libp2p/go-libp2p/core/network"
	"github.com/libp2p/go-libp2p/core/peer"
	"github.com/libp2p/go-libp2p/core/protocol"
	"google.golang.org/protobuf/proto"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/statement"
	"modelnet/node-go/internal/transport"
)

// LOW: default listen is loopback, mDNS opt-in (off by default),
// zero Config gets safe defaults.
func TestDefaultConfigLoopbackMDNSOff(t *testing.T) {
	cfg := DefaultConfig()
	if cfg.EnableMDNS {
		t.Fatal("mDNS enabled by default, want opt-in")
	}
	for _, a := range cfg.ListenAddrs {
		if strings.Contains(a, "0.0.0.0") || strings.Contains(a, "/ip6/::/") {
			t.Fatalf("default listen addr %s is all-interfaces", a)
		}
	}
	zero := Config{}.withDefaults()
	if len(zero.ListenAddrs) == 0 || zero.StreamReadTimeout <= 0 ||
		zero.StreamWriteTimeout <= 0 || zero.RequestTimeout <= 0 || zero.MaxConnections <= 0 {
		t.Fatalf("zero Config defaults incomplete: %+v", zero)
	}
	for _, a := range zero.ListenAddrs {
		if strings.Contains(a, "0.0.0.0") {
			t.Fatal("zero Config defaults to all-interfaces")
		}
	}
}

var b32 = base32.StdEncoding.WithPadding(base32.NoPadding)

// stmtDSKey mimics kad-dht's valueStore datastore key for a statement
// record: /modelnet/<base32("/modelnet/stmt/<hexKey>/<peerId>")>.
func stmtDSKey(dhtKey []byte, peerID string) (ds.Key, string) {
	recordKey := "/modelnet/stmt/" + hex.EncodeToString(dhtKey) + "/" + peerID
	return ds.NewKey("/modelnet/" + b32.EncodeToString([]byte(recordKey))), recordKey
}

func stmtRecordValue(t *testing.T, recordKey string, envelope []byte) []byte {
	t.Helper()
	b, err := proto.Marshal(&recpb.Record{Key: []byte(recordKey), Value: envelope})
	if err != nil {
		t.Fatal(err)
	}
	return b
}

// M3 wire path: capped datastore enforces per-key eviction,
// per-peer cap, manifest bound; honest 65th admitted.
func TestCappedDatastoreWireCaps(t *testing.T) {
	ctx := context.Background()
	capped := newCappedDatastore(dssync.MutexWrap(ds.NewMapDatastore()))
	artifact := bytes.Repeat([]byte{0xab}, 32)
	dhtKey := statement.ArtifactKey(artifact)

	putStmt := func(id *identity.Identity) error {
		env, err := statement.Build(id, artifact,
			[]statement.Range{{File: 0, Lo: 0, Hi: 10}}, nil, nil, 1, time.Hour, time.Time{})
		if err != nil {
			t.Fatal(err)
		}
		key, recordKey := stmtDSKey(dhtKey, id.PeerIDString())
		return capped.Put(ctx, key, stmtRecordValue(t, recordKey, env))
	}
	for i := 0; i < statement.MaxRecordsPerKey; i++ {
		id, _ := identity.Generate()
		if err := putStmt(id); err != nil {
			t.Fatalf("sybil %d refused before cap: %v", i, err)
		}
	}
	honest, _ := identity.Generate()
	if err := putStmt(honest); err != nil {
		t.Fatalf("honest 65th refused on wire path (eclipse): %v", err)
	}
	honestKey, _ := stmtDSKey(dhtKey, honest.PeerIDString())
	if ok, _ := capped.Has(ctx, honestKey); !ok {
		t.Fatal("honest statement not stored after eviction admission")
	}
	if got := len(capped.buckets["stmt:"+hex.EncodeToString(dhtKey)]); got != statement.MaxRecordsPerKey {
		t.Fatalf("bucket size %d, want %d", got, statement.MaxRecordsPerKey)
	}
	// Unverifiable statement record refused at datastore layer.
	badKey, badRecordKey := stmtDSKey(dhtKey, honest.PeerIDString())
	if err := capped.Put(ctx, badKey, stmtRecordValue(t, badRecordKey, []byte("garbage"))); err == nil {
		t.Fatal("unverifiable statement record stored")
	}

	// Per-peer provider cap: same peer, 513 distinct provider keys.
	peerID := honest.PeerIDBytes()
	for i := 0; i < statement.MaxRecordsPerPeer; i++ {
		k := sha256.Sum256([]byte(fmt.Sprintf("prov-key-%d", i)))
		key := ds.NewKey("/providers/" + b32.EncodeToString(k[:]) + "/" + b32.EncodeToString(peerID))
		if err := capped.Put(ctx, key, []byte{1}); err != nil {
			t.Fatalf("provider record %d refused before per-peer cap: %v", i, err)
		}
	}
	k := sha256.Sum256([]byte("prov-key-overflow"))
	key := ds.NewKey("/providers/" + b32.EncodeToString(k[:]) + "/" + b32.EncodeToString(peerID))
	if err := capped.Put(ctx, key, []byte{1}); err == nil {
		t.Fatal("provider record past per-peer cap accepted")
	}
	// Provider bucket eviction: 64 peers on one key, 65th admitted.
	provKey := sha256.Sum256([]byte("hot-key"))
	for i := 0; i < statement.MaxRecordsPerKey+1; i++ {
		id, _ := identity.Generate()
		key := ds.NewKey("/providers/" + b32.EncodeToString(provKey[:]) + "/" + b32.EncodeToString(id.PeerIDBytes()))
		if err := capped.Put(ctx, key, []byte{1}); err != nil {
			t.Fatalf("provider %d on hot key refused: %v", i, err)
		}
	}
	if got := len(capped.buckets["prov:"+b32.EncodeToString(provKey[:])]); got != statement.MaxRecordsPerKey {
		t.Fatalf("provider bucket %d, want %d", got, statement.MaxRecordsPerKey)
	}
	// Manifest value bound.
	manRecordKey := "/modelnet/manifest/" + hex.EncodeToString(artifact)
	manKey := ds.NewKey("/modelnet/" + b32.EncodeToString([]byte(manRecordKey)))
	big := stmtRecordValue(t, manRecordKey, make([]byte, statement.MaxManifestDHTBytes+1024))
	if err := capped.Put(ctx, manKey, big); err == nil {
		t.Fatal("oversized manifest record stored")
	}
	// Passthrough keys still work (routing-table persistence shape).
	if err := capped.Put(ctx, ds.NewKey("/rt/persistence"), []byte("state")); err != nil {
		t.Fatalf("passthrough put refused: %v", err)
	}
	// Batch goes through caps too.
	batch, err := capped.Batch(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if err := batch.Put(ctx, ds.NewKey("/providers/"+b32.EncodeToString(k[:])+"/"+b32.EncodeToString(peerID)), []byte{1}); err != nil {
		t.Fatal(err)
	}
	if err := batch.Commit(ctx); err == nil {
		t.Fatal("batched provider record past per-peer cap accepted")
	}
}

// M7/LOW: Kad manifest short-id errors (no panic), publish locality.
func TestKadManifestShortIDAndPublishLocality(t *testing.T) {
	ctx := context.Background()
	id, _ := identity.Generate()
	empty := testSource{}
	n, err := New(ctx, id, testConfig(), &transport.Handlers{Leaves: empty, Manifests: empty, Have: empty})
	if err != nil {
		t.Fatal(err)
	}
	defer n.Close()
	if err := n.DHT.PutManifest(ctx, []byte{1, 2}, []byte("x")); err == nil {
		t.Fatal("PutManifest short artifactId accepted")
	}
	if _, err := n.DHT.GetManifest(ctx, []byte{1}); err == nil {
		t.Fatal("GetManifest short artifactId accepted")
	}
	artifact := bytes.Repeat([]byte{0xab}, 32)
	other, _ := identity.Generate()
	env, err := statement.Build(other, artifact, []statement.Range{{File: 0, Lo: 0, Hi: 1}}, nil, nil, 1, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	stmt, _ := statement.Verify(env, time.Time{})
	if err := n.DHT.PublishStatement(ctx, stmt, env); err == nil {
		t.Fatal("published another peer's statement via KadDHT")
	}
	if err := n.Gossip.PublishHave(ctx, env); err == nil {
		t.Fatal("gossiped another peer's statement")
	}
}

// LOW: gossip /have replay + stale-seq + rate limit.
func TestHaveLimiterReplayAndRate(t *testing.T) {
	id, _ := identity.Generate()
	from, err := peer.Decode(id.PeerIDString())
	if err != nil {
		t.Fatal(err)
	}
	artifact := bytes.Repeat([]byte{0xab}, 32)
	now := time.Now()
	mk := func(seq uint64, art []byte) []byte {
		env, err := statement.Build(id, art, []statement.Range{{File: 0, Lo: 0, Hi: 1}}, nil, nil, seq, time.Hour, now)
		if err != nil {
			t.Fatal(err)
		}
		return env
	}
	l := newHaveLimiter()
	env5 := mk(5, artifact)
	if got := l.validate(from, env5, now); got != pubsub.ValidationAccept {
		t.Fatalf("first have: %v, want Accept", got)
	}
	if got := l.validate(from, env5, now); got != pubsub.ValidationIgnore {
		t.Fatalf("exact replay: %v, want Ignore", got)
	}
	if got := l.validate(from, mk(4, artifact), now); got != pubsub.ValidationIgnore {
		t.Fatalf("stale seq: %v, want Ignore", got)
	}
	if got := l.validate(from, mk(6, artifact), now); got != pubsub.ValidationAccept {
		t.Fatalf("newer seq: %v, want Accept", got)
	}
	// Rate limit: 30/min/peer accepted, then Ignore.
	l2 := newHaveLimiter()
	accepted := 0
	for i := 0; i < havePerPeerPerMinute+10; i++ {
		art := sha256.Sum256([]byte(fmt.Sprintf("art-%d", i)))
		if l2.validate(from, mk(1, art[:]), now) == pubsub.ValidationAccept {
			accepted++
		}
	}
	if accepted != havePerPeerPerMinute {
		t.Fatalf("accepted %d have msgs in a minute, want rate cap %d", accepted, havePerPeerPerMinute)
	}
	// Next minute window accepts again.
	art := sha256.Sum256([]byte("art-later"))
	if got := l2.validate(from, mk(1, art[:]), now.Add(61*time.Second)); got != pubsub.ValidationAccept {
		t.Fatalf("have after rate window: %v, want Accept", got)
	}
}

// M7: slow-loris stream is cut by read deadline; FetchManifest frame
// cap is the 1 MiB format bound, not 16 MiB.
func TestStreamDeadlineAndFetchManifestCap(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	empty := testSource{}
	serverCfg := testConfig()
	serverCfg.StreamReadTimeout = 300 * time.Millisecond
	serverCfg.RequestTimeout = 5 * time.Second
	serverID, _ := identity.Generate()
	server, err := New(ctx, serverID, serverCfg, &transport.Handlers{Leaves: empty, Manifests: empty, Have: empty})
	if err != nil {
		t.Fatal(err)
	}
	defer server.Close()
	clientID, _ := identity.Generate()
	client, err := New(ctx, clientID, testConfig(), &transport.Handlers{Leaves: empty, Manifests: empty, Have: empty})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	if err := client.Connect(ctx, server.Addrs()[0]); err != nil {
		t.Fatal(err)
	}

	// Slow-loris: open chunk stream, send a frame header promising
	// 100 bytes, then stall. Server read deadline must reset us.
	s, err := client.Host.NewStream(ctx, server.Host.ID(), protocol.ID(transport.ProtoChunk))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := s.Write([]byte{100, 0x01, 0x02}); err != nil {
		t.Fatal(err)
	}
	start := time.Now()
	buf := make([]byte, 16)
	_ = s.SetReadDeadline(time.Now().Add(10 * time.Second))
	_, readErr := s.Read(buf)
	elapsed := time.Since(start)
	s.Reset()
	if readErr == nil {
		t.Fatal("slow-loris stream not reset by server")
	}
	if elapsed > 5*time.Second {
		t.Fatalf("slow-loris reset took %v, want ~read deadline", elapsed)
	}

	// Malicious manifest server: frame far above 1 MiB bound.
	server.Host.SetStreamHandler(protocol.ID(transport.ProtoManifest), func(s network.Stream) {
		defer s.Close()
		_, _ = readFrame(s, transport.MaxRequestBytes)
		_ = s.SetWriteDeadline(time.Now().Add(5 * time.Second))
		_ = writeFrame(s, make([]byte, 2<<20))
	})
	artifact := bytes.Repeat([]byte{0xab}, 32)
	if _, _, err := client.FetchManifest(ctx, server.PeerID(), artifact); err == nil {
		t.Fatal("FetchManifest accepted >1MiB frame")
	} else if !strings.Contains(err.Error(), "exceeds cap") {
		t.Fatalf("FetchManifest error %v, want frame cap refusal", err)
	}
}
