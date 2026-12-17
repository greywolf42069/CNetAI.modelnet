package node

import (
	"context"
	"encoding/base32"
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
	"sync"
	"time"

	ds "github.com/ipfs/go-datastore"
	dsq "github.com/ipfs/go-datastore/query"
	recpb "github.com/libp2p/go-libp2p-record/pb"
	"google.golang.org/protobuf/proto"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/records"
	"modelnet/node-go/internal/statement"
)

// cappedDatastore enforces the TRANSPORT.md §4.2 record caps on the
// kad-dht wire path (M3), which the stock kad record store has no
// hook for. It wraps the DHT's datastore (values + provider records
// + routing-table persistence share it) and intercepts the two
// record families by their datastore key shapes:
//
//   - statement values: /modelnet/<base32("/modelnet/stmt/<hexKey>/<peerId>")>
//     (kad-dht valueStore key encoding; the record key is recoverable)
//   - manifest values:  /modelnet/<base32("/modelnet/manifest/<hexArtifact>")>
//   - provider records: /providers/<base32(key)>/<base32(peerId)>
//
// Caps mirror records.Store: per-key bucket 64 with diversity-aware
// eviction (statement payout/addr-prefix group; provider records
// group by peer), per-peer 512 buckets per family, global entry /
// bucket / manifest bounds, value-size bounds, per-bucket eviction
// rate limit. Unknown keys (routing-table persistence, future kad
// internals) pass through with a coarse size/count bound so an
// upstream key-format change degrades to "caps not enforced for that
// family" rather than breaking the DHT — the validator still gates
// admission, and the unit tests pin the current key shapes.
//
// The wrapper owns a fresh in-memory datastore; its index is built
// from Puts it sees, so it must not wrap a pre-populated store.
type cappedDatastore struct {
	child ds.Batching
	now   func() time.Time

	mu        sync.Mutex
	entries   map[string]*dsEntry        // ds key -> entry (stmt/provider/manifest)
	buckets   map[string]map[string]bool // bucket -> set of ds keys
	peerKeys  map[string]map[string]bool // family|peer -> set of buckets
	evictions map[string]*dsEvictWindow  // bucket -> eviction rate limit
	counts    map[dsKind]int             // entries per kind
	otherKeys map[string]bool            // passthrough keys seen (bounded)
}

type dsKind int

const (
	dsOther dsKind = iota
	dsStmt
	dsProvider
	dsManifest
)

type dsEntry struct {
	kind       dsKind
	bucket     string
	peer       string // family-scoped peer identity for per-peer caps
	group      string
	admittedAt time.Time
}

type dsEvictWindow struct {
	start time.Time
	count int
}

const (
	maxStmtEntries     = 32768
	maxProviderEntries = 32768
	maxManifestEntries = 512
	maxBucketsTotal    = 65536
	maxOtherKeys       = 1024
	maxOtherValueBytes = 16 << 20
	// Protobuf record framing overhead above the value caps.
	recordFramingSlack = 256
	evictionsPerMinute = 8
)

// kad-dht encodes datastore key segments with multiformats
// base32 RawStdEncoding (RFC 4648, no padding, uppercase) — the
// stdlib equivalent decodes it identically.
var base32NoPad = base32.StdEncoding.WithPadding(base32.NoPadding)

var errDatastoreCap = errors.New("node: DHT datastore cap exceeded")

func newCappedDatastore(child ds.Batching) *cappedDatastore {
	return &cappedDatastore{
		child:     child,
		now:       time.Now,
		entries:   map[string]*dsEntry{},
		buckets:   map[string]map[string]bool{},
		peerKeys:  map[string]map[string]bool{},
		evictions: map[string]*dsEvictWindow{},
		counts:    map[dsKind]int{},
		otherKeys: map[string]bool{},
	}
}

var _ ds.Batching = (*cappedDatastore)(nil)

// classify parses a datastore key into (kind, bucket, peer).
func classifyDSKey(key string) (dsKind, string, string) {
	if strings.HasPrefix(key, "/providers/") {
		parts := strings.Split(strings.TrimPrefix(key, "/providers/"), "/")
		if len(parts) == 2 {
			peerBytes, err := base32NoPad.DecodeString(parts[1])
			if err == nil {
				return dsProvider, "prov:" + parts[0], "prov|" + identity.B58Encode(peerBytes)
			}
		}
		return dsOther, "", ""
	}
	if strings.HasPrefix(key, "/modelnet/") {
		enc := strings.TrimPrefix(key, "/modelnet/")
		raw, err := base32NoPad.DecodeString(enc)
		if err != nil {
			return dsOther, "", ""
		}
		parts := strings.Split(strings.TrimPrefix(string(raw), "/"), "/")
		// ["modelnet","stmt",hexKey,peerId] | ["modelnet","manifest",hexArtifact]
		// The hex segment is bucket-normalized to lowercase (gate
		// LOW): hex.DecodeString accepts uppercase, and bucketing
		// on the raw segment split one record key into two cap
		// namespaces (lowercase + UPPERCASE), each with its own
		// 64-entry bucket — a direct Put could double-consume the
		// global caps with records FindProviders can never find
		// (it only ever builds the lowercase key). The validator
		// refuses non-canonical uppercase keys on the wire path
		// (dht.go); this normalization is the datastore-layer
		// defense in depth so caps hold even for direct Puts.
		if len(parts) == 4 && parts[0] == "modelnet" && parts[1] == "stmt" {
			if _, err := hex.DecodeString(parts[2]); err == nil && len(parts[2]) == 64 {
				return dsStmt, "stmt:" + strings.ToLower(parts[2]), "stmt|" + parts[3]
			}
		}
		if len(parts) == 3 && parts[0] == "modelnet" && parts[1] == "manifest" {
			if _, err := hex.DecodeString(parts[2]); err == nil && len(parts[2]) == 64 {
				// Manifest bucket is the single global manifest
				// bucket (cap + oldest-eviction), so hex case
				// cannot split its namespace; the validator
				// still refuses uppercase manifest keys.
				return dsManifest, "manifest", ""
			}
		}
	}
	return dsOther, "", ""
}

// stmtGroup extracts the diversity group from a stored statement
// record value (protobuf Record wrapping the signed envelope) and
// checks the statement's peer against the peer segment of the
// datastore key (wantPeer is the classifyDSKey peer, "stmt|<peerId>").
// Unparseable/unverifiable values and peer-segment mismatches are
// refused at the datastore too — the validator should already have
// refused them (defense in depth, gate LOW: a direct Put could
// otherwise file one peer's statement under another peer's segment
// and consume that peer's per-peer cap).
func stmtGroup(value []byte, wantPeer string) (string, error) {
	rec := new(recpb.Record)
	if err := proto.Unmarshal(value, rec); err != nil {
		return "", fmt.Errorf("%w: malformed statement record", errDatastoreCap)
	}
	stmt, err := statement.Verify(rec.GetValue(), time.Time{})
	if err != nil {
		return "", fmt.Errorf("%w: unverifiable statement record", errDatastoreCap)
	}
	if "stmt|"+identity.B58Encode(stmt.Peer) != wantPeer {
		return "", fmt.Errorf("%w: statement peer does not match record key segment", errDatastoreCap)
	}
	return records.DiversityGroup(stmt), nil
}

func (c *cappedDatastore) Put(ctx context.Context, key ds.Key, value []byte) error {
	ks := key.String()
	kind, bucket, peer := classifyDSKey(ks)

	c.mu.Lock()
	defer c.mu.Unlock()
	now := c.now()

	switch kind {
	case dsOther:
		if len(value) > maxOtherValueBytes {
			return fmt.Errorf("%w: passthrough value too large", errDatastoreCap)
		}
		if !c.otherKeys[ks] && len(c.otherKeys) >= maxOtherKeys {
			return fmt.Errorf("%w: passthrough key cap", errDatastoreCap)
		}
		if err := c.child.Put(ctx, key, value); err != nil {
			return err
		}
		c.otherKeys[ks] = true
		return nil
	case dsStmt:
		if len(value) > statement.MaxStatementBytes+recordFramingSlack {
			return fmt.Errorf("%w: statement record too large", errDatastoreCap)
		}
	case dsManifest:
		if len(value) > statement.MaxManifestDHTBytes+recordFramingSlack {
			return fmt.Errorf("%w: manifest record too large", errDatastoreCap)
		}
	case dsProvider:
		if len(value) > 1024 {
			return fmt.Errorf("%w: provider record too large", errDatastoreCap)
		}
	}

	group := peer // provider/manifest: peer-unique group
	if kind == dsStmt {
		g, err := stmtGroup(value, peer)
		if err != nil {
			return err
		}
		group = g
	}

	existing := c.entries[ks]
	if existing != nil {
		// Refresh tenure/group on republish of the same record.
		if err := c.child.Put(ctx, key, value); err != nil {
			return err
		}
		existing.admittedAt = now
		existing.group = group
		return nil
	}

	// Global bounds.
	switch kind {
	case dsStmt:
		if c.counts[dsStmt] >= maxStmtEntries {
			return fmt.Errorf("%w: statement entry cap", errDatastoreCap)
		}
	case dsProvider:
		if c.counts[dsProvider] >= maxProviderEntries {
			return fmt.Errorf("%w: provider entry cap", errDatastoreCap)
		}
	case dsManifest:
		if c.counts[dsManifest] >= maxManifestEntries {
			// Evict oldest manifest (hash-pinned, re-fetchable).
			if err := c.evictOldestLocked(ctx, "manifest"); err != nil {
				return err
			}
		}
	}
	if kind != dsManifest {
		if _, ok := c.buckets[bucket]; !ok && len(c.buckets) >= maxBucketsTotal {
			return fmt.Errorf("%w: bucket cap", errDatastoreCap)
		}
		// Per-peer bucket cap.
		if !c.peerKeys[peer][bucket] && len(c.peerKeys[peer]) >= statement.MaxRecordsPerPeer {
			return fmt.Errorf("%w: per-peer record cap", errDatastoreCap)
		}
		// Per-key bucket cap: admit by diversity-aware eviction.
		if len(c.buckets[bucket]) >= statement.MaxRecordsPerKey {
			if !c.evictionBudgetLocked(bucket, now) {
				return fmt.Errorf("%w: per-key cap (eviction budget exhausted)", errDatastoreCap)
			}
			victim := c.pickVictimLocked(bucket, group)
			if victim == "" {
				return fmt.Errorf("%w: per-key cap", errDatastoreCap)
			}
			if err := c.deleteLocked(ctx, victim); err != nil {
				return err
			}
			c.noteEvictionLocked(bucket, now)
		}
	}

	if err := c.child.Put(ctx, key, value); err != nil {
		return err
	}
	c.entries[ks] = &dsEntry{kind: kind, bucket: bucket, peer: peer, group: group, admittedAt: now}
	if c.buckets[bucket] == nil {
		c.buckets[bucket] = map[string]bool{}
	}
	c.buckets[bucket][ks] = true
	if peer != "" {
		if c.peerKeys[peer] == nil {
			c.peerKeys[peer] = map[string]bool{}
		}
		c.peerKeys[peer][bucket] = true
	}
	c.counts[kind]++
	return nil
}

func (c *cappedDatastore) pickVictimLocked(bucket, newcomerGroup string) string {
	groupSize := map[string]int{}
	for ks := range c.buckets[bucket] {
		groupSize[c.entries[ks].group]++
	}
	best := ""
	for ks := range c.buckets[bucket] {
		e := c.entries[ks]
		if best == "" {
			best = ks
			continue
		}
		b := c.entries[best]
		ga, gb := groupSize[e.group], groupSize[b.group]
		aBig, bBig := ga > groupSize[newcomerGroup], gb > groupSize[newcomerGroup]
		switch {
		case aBig != bBig:
			if aBig {
				best = ks
			}
		case ga != gb:
			if ga > gb {
				best = ks
			}
		case !e.admittedAt.Equal(b.admittedAt):
			if e.admittedAt.Before(b.admittedAt) {
				best = ks
			}
		case ks < best:
			best = ks
		}
	}
	return best
}

func (c *cappedDatastore) evictOldestLocked(ctx context.Context, bucket string) error {
	oldest := ""
	for ks := range c.buckets[bucket] {
		if oldest == "" || c.entries[ks].admittedAt.Before(c.entries[oldest].admittedAt) {
			oldest = ks
		}
	}
	if oldest == "" {
		return fmt.Errorf("%w: manifest entry cap", errDatastoreCap)
	}
	return c.deleteLocked(ctx, oldest)
}

func (c *cappedDatastore) evictionBudgetLocked(bucket string, now time.Time) bool {
	w := c.evictions[bucket]
	return w == nil || now.Sub(w.start) >= time.Minute || w.count < evictionsPerMinute
}

func (c *cappedDatastore) noteEvictionLocked(bucket string, now time.Time) {
	w := c.evictions[bucket]
	if w == nil || now.Sub(w.start) >= time.Minute {
		c.evictions[bucket] = &dsEvictWindow{start: now, count: 1}
		return
	}
	w.count++
}

func (c *cappedDatastore) deleteLocked(ctx context.Context, ks string) error {
	if err := c.child.Delete(ctx, ds.NewKey(ks)); err != nil {
		return err
	}
	c.indexDeleteLocked(ks)
	return nil
}

func (c *cappedDatastore) indexDeleteLocked(ks string) {
	e := c.entries[ks]
	if e == nil {
		delete(c.otherKeys, ks)
		return
	}
	delete(c.entries, ks)
	c.counts[e.kind]--
	delete(c.buckets[e.bucket], ks)
	if len(c.buckets[e.bucket]) == 0 {
		delete(c.buckets, e.bucket)
		delete(c.evictions, e.bucket)
	}
	if e.peer != "" {
		// Drop the peer->bucket link if no entry of this peer remains
		// in the bucket.
		still := false
		for other := range c.buckets[e.bucket] {
			if c.entries[other].peer == e.peer {
				still = true
				break
			}
		}
		if !still {
			delete(c.peerKeys[e.peer], e.bucket)
			if len(c.peerKeys[e.peer]) == 0 {
				delete(c.peerKeys, e.peer)
			}
		}
	}
}

func (c *cappedDatastore) Delete(ctx context.Context, key ds.Key) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.deleteLocked(ctx, key.String())
}

func (c *cappedDatastore) Get(ctx context.Context, key ds.Key) ([]byte, error) {
	return c.child.Get(ctx, key)
}
func (c *cappedDatastore) Has(ctx context.Context, key ds.Key) (bool, error) {
	return c.child.Has(ctx, key)
}
func (c *cappedDatastore) GetSize(ctx context.Context, key ds.Key) (int, error) {
	return c.child.GetSize(ctx, key)
}
func (c *cappedDatastore) Query(ctx context.Context, q dsq.Query) (dsq.Results, error) {
	return c.child.Query(ctx, q)
}
func (c *cappedDatastore) Sync(ctx context.Context, prefix ds.Key) error {
	return c.child.Sync(ctx, prefix)
}
func (c *cappedDatastore) Close() error { return c.child.Close() }

// Batch routes through the wrapper's Put/Delete so caps apply to
// batched provider-record commits too.
func (c *cappedDatastore) Batch(ctx context.Context) (ds.Batch, error) {
	return ds.NewBasicBatch(c), nil
}
