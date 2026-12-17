package node

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"strings"
	"testing"
	"time"

	ds "github.com/ipfs/go-datastore"
	dssync "github.com/ipfs/go-datastore/sync"
	pubsub "github.com/libp2p/go-libp2p-pubsub"
	"github.com/libp2p/go-libp2p/core/peer"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/statement"
)

// Gate F4: one peer flooding /have past its per-peer limit must not
// exhaust the global window with Ignored messages. The per-peer
// check runs before the global check and the global window counts
// accepted messages only, so an honest peer's first /have in the
// same minute is still Accepted.
func TestHaveLimiterPerPeerBeforeGlobal(t *testing.T) {
	attacker, _ := identity.Generate()
	attackerFrom, err := peer.Decode(attacker.PeerIDString())
	if err != nil {
		t.Fatal(err)
	}
	honest, _ := identity.Generate()
	honestFrom, err := peer.Decode(honest.PeerIDString())
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	mk := func(id *identity.Identity, art []byte) []byte {
		env, err := statement.Build(id, art, []statement.Range{{File: 0, Lo: 0, Hi: 1}}, nil, nil, 1, time.Hour, now)
		if err != nil {
			t.Fatal(err)
		}
		return env
	}

	l := newHaveLimiter()
	accepted, ignored := 0, 0
	// 700 valid distinct-artifact statements from one PeerId in one
	// minute: the audit's exact probe.
	for i := 0; i < 700; i++ {
		art := sha256.Sum256([]byte(fmt.Sprintf("flood-art-%d", i)))
		switch l.validate(attackerFrom, mk(attacker, art[:]), now) {
		case pubsub.ValidationAccept:
			accepted++
		case pubsub.ValidationIgnore:
			ignored++
		default:
			t.Fatalf("flood message %d: unexpected validation result", i)
		}
	}
	if accepted != havePerPeerPerMinute || ignored != 700-havePerPeerPerMinute {
		t.Fatalf("attacker accepted %d ignored %d, want %d/%d",
			accepted, ignored, havePerPeerPerMinute, 700-havePerPeerPerMinute)
	}
	if l.global.count != havePerPeerPerMinute {
		t.Fatalf("global window charged %d, want accepted-only %d", l.global.count, havePerPeerPerMinute)
	}
	// The honest peer's first /have in the same minute is Accepted,
	// not silenced by the attacker's Ignored flood.
	honestArt := sha256.Sum256([]byte("honest-art"))
	if got := l.validate(honestFrom, mk(honest, honestArt[:]), now); got != pubsub.ValidationAccept {
		t.Fatalf("honest have after flood: %v, want Accept", got)
	}
	if l.global.count != havePerPeerPerMinute+1 {
		t.Fatalf("global window %d after honest accept, want %d", l.global.count, havePerPeerPerMinute+1)
	}

	// The global cap still binds when genuinely reached by accepted
	// messages, and a message Ignored for the global cap is not
	// charged against its sender's per-peer window either
	// (check-then-charge both ways).
	l2 := newHaveLimiter()
	l2.global = rateWindow{start: now, count: haveGlobalPerMinute - 1}
	art1 := sha256.Sum256([]byte("global-1"))
	if got := l2.validate(honestFrom, mk(honest, art1[:]), now); got != pubsub.ValidationAccept {
		t.Fatalf("last global slot: %v, want Accept", got)
	}
	third, _ := identity.Generate()
	thirdFrom, err := peer.Decode(third.PeerIDString())
	if err != nil {
		t.Fatal(err)
	}
	art2 := sha256.Sum256([]byte("global-2"))
	if got := l2.validate(thirdFrom, mk(third, art2[:]), now); got != pubsub.ValidationIgnore {
		t.Fatalf("past global cap: %v, want Ignore", got)
	}
	if w := l2.perPeer[thirdFrom]; w == nil || w.count != 0 {
		t.Fatalf("global-ignored message charged per-peer window: %+v", w)
	}
	if l2.global.count != haveGlobalPerMinute {
		t.Fatalf("global window %d, want capped %d", l2.global.count, haveGlobalPerMinute)
	}
	// Next minute the same peer is admitted.
	if got := l2.validate(thirdFrom, mk(third, art2[:]), now.Add(61*time.Second)); got != pubsub.ValidationAccept {
		t.Fatalf("have after global window rolls: %v, want Accept", got)
	}
}

// Gate LOW: uppercase-hex statement record keys must not split the
// datastore cap namespace. The bucket is normalized to lowercase,
// the validator refuses non-canonical keys outright, and a direct
// Put under an uppercase key shares the lowercase bucket's 64 cap
// (admitted only by the same diversity eviction, never as a 65th
// entry in a parallel bucket).
func TestDatastoreUppercaseHexBucketNormalization(t *testing.T) {
	ctx := context.Background()
	artifact := bytes.Repeat([]byte{0xab}, 32)
	dhtKey := statement.ArtifactKey(artifact)
	lowerHex := hex.EncodeToString(dhtKey)
	upperHex := strings.ToUpper(lowerHex)
	if upperHex == lowerHex {
		t.Fatal("test key hex has no letters; pick another artifact")
	}

	// classifyDSKey: uppercase and lowercase land in one bucket.
	dsKeyFor := func(hexSeg, peerID string) (ds.Key, string) {
		recordKey := "/modelnet/stmt/" + hexSeg + "/" + peerID
		return ds.NewKey("/modelnet/" + b32.EncodeToString([]byte(recordKey))), recordKey
	}
	probe, _ := identity.Generate()
	lowerDS, _ := dsKeyFor(lowerHex, probe.PeerIDString())
	upperDS, _ := dsKeyFor(upperHex, probe.PeerIDString())
	kindL, bucketL, _ := classifyDSKey(lowerDS.String())
	kindU, bucketU, _ := classifyDSKey(upperDS.String())
	if kindL != dsStmt || kindU != dsStmt || bucketL != bucketU || bucketL != "stmt:"+lowerHex {
		t.Fatalf("classify lower=(%v,%q) upper=(%v,%q), want one lowercase stmt bucket",
			kindL, bucketL, kindU, bucketU)
	}

	// Validator: canonical lowercase accepted, uppercase refused
	// (statement and manifest namespaces).
	env, err := statement.Build(probe, artifact, []statement.Range{{File: 0, Lo: 0, Hi: 10}}, nil, nil, 1, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	v := modelnetValidator{}
	if err := v.Validate(stmtRecordKey(dhtKey, probe.PeerIDString()), env); err != nil {
		t.Fatalf("validator refused canonical lowercase stmt key: %v", err)
	}
	if err := v.Validate("/modelnet/stmt/"+upperHex+"/"+probe.PeerIDString(), env); err == nil {
		t.Fatal("validator accepted uppercase-hex stmt key")
	}
	if err := v.Validate("/modelnet/manifest/"+strings.ToUpper(hex.EncodeToString(artifact)), []byte("x")); err == nil {
		t.Fatal("validator accepted uppercase-hex manifest key")
	}

	// Datastore defense in depth: fill the lowercase bucket to cap,
	// then a direct Put under the UPPERCASE key is admitted only by
	// eviction from the same bucket — entry count stays at cap.
	capped := newCappedDatastore(dssync.MutexWrap(ds.NewMapDatastore()))
	put := func(id *identity.Identity, hexSeg string) error {
		env, err := statement.Build(id, artifact, []statement.Range{{File: 0, Lo: 0, Hi: 10}}, nil, nil, 1, time.Hour, time.Time{})
		if err != nil {
			t.Fatal(err)
		}
		key, recordKey := dsKeyFor(hexSeg, id.PeerIDString())
		return capped.Put(ctx, key, stmtRecordValue(t, recordKey, env))
	}
	for i := 0; i < statement.MaxRecordsPerKey; i++ {
		id, _ := identity.Generate()
		if err := put(id, lowerHex); err != nil {
			t.Fatalf("lowercase put %d refused before cap: %v", i, err)
		}
	}
	honest, _ := identity.Generate()
	if err := put(honest, upperHex); err != nil {
		t.Fatalf("uppercase-key 65th refused instead of eviction-admitted: %v", err)
	}
	if got := len(capped.buckets["stmt:"+lowerHex]); got != statement.MaxRecordsPerKey {
		t.Fatalf("normalized bucket size %d, want %d", got, statement.MaxRecordsPerKey)
	}
	if _, split := capped.buckets["stmt:"+upperHex]; split {
		t.Fatal("uppercase hex created a split bucket namespace")
	}
	if got := capped.counts[dsStmt]; got != statement.MaxRecordsPerKey {
		t.Fatalf("statement entries %d, want cap %d (uppercase must not double-consume)", got, statement.MaxRecordsPerKey)
	}

	// Peer-segment mismatch refused at the datastore layer: one
	// peer's statement filed under another peer's segment.
	other, _ := identity.Generate()
	mismatchKey, mismatchRecordKey := dsKeyFor(lowerHex, other.PeerIDString())
	honestEnv, err := statement.Build(honest, artifact, []statement.Range{{File: 0, Lo: 0, Hi: 10}}, nil, nil, 2, time.Hour, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	if err := capped.Put(ctx, mismatchKey, stmtRecordValue(t, mismatchRecordKey, honestEnv)); err == nil {
		t.Fatal("datastore accepted statement under another peer's key segment")
	}
}
