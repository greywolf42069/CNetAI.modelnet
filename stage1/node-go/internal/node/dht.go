package node

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/ipfs/go-cid"
	dht "github.com/libp2p/go-libp2p-kad-dht"
	"github.com/libp2p/go-libp2p/core/host"
	"github.com/libp2p/go-libp2p/core/protocol"
	mh "github.com/multiformats/go-multihash"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/records"
	"modelnet/node-go/internal/statement"
)

// KadDHT is records.DHT over stock go-libp2p kad-dht on the private
// protocol ID /modelnet/kad/1.0.0 (ProtocolPrefix "/modelnet"), so
// ModelNet records never pollute or depend on the IPFS DHT.
//
// Mapping of TRANSPORT.md §4 onto stock kad-dht — a skeleton decision
// to flag, not a lock:
//   - Provider discovery: ADD_PROVIDER/GET_PROVIDERS (Provide /
//     FindProviders) keyed by CIDv1(raw, sha2-256(§4.2 key)). Stock
//     kad-dht re-hashes keys into its keyspace, so the §4.2 keys are
//     the domain-separated pre-images, not literal keyspace keys.
//     Literal keyspace placement would need a custom provider store.
//   - Statement bytes: PUT_VALUE/GET_VALUE under
//     /modelnet/stmt/<hex §4.2 key>/<peerId>, admitted by the
//     namespaced validator below (signature/expiry/schema/key-binding
//     checked store-side on every PUT). FindProviders then fetches
//     each discovered peer's statement and re-verifies it — the DHT
//     is hints only, integrity never depends on trusting it.
//   - Small manifests: PUT_VALUE under /modelnet/manifest/<hex
//     artifactId>, validator enforces SHA-256(value) == artifactId.
//
// NOT yet enforced on the wire path: per-key/per-peer record caps
// (TRANSPORT.md §4.2). records.Store enforces them locally; the stock
// kad record store has no cap hook, so caps need a datastore wrapper
// — an open item, listed in README. Validator admission (the
// fail-closed part) is real.
type KadDHT struct {
	dht *dht.IpfsDHT
}

var _ records.DHT = (*KadDHT)(nil)

func NewKadDHT(ctx context.Context, h host.Host, serverMode bool) (*KadDHT, error) {
	mode := dht.ModeAuto // AutoNAT reachability drives client/server
	if serverMode {
		mode = dht.ModeServer
	}
	kd, err := dht.New(h,
		dht.ProtocolPrefix(protocol.ID("/modelnet")), // -> /modelnet/kad/1.0.0
		dht.Mode(mode),
		dht.BucketSize(DHTBucketSize),
		dht.Concurrency(DHTConcurrency),
		dht.NamespacedValidator("modelnet", modelnetValidator{}),
	)
	if err != nil {
		return nil, fmt.Errorf("node: kad-dht: %w", err)
	}
	return &KadDHT{dht: kd}, nil
}

func (k *KadDHT) Bootstrap(ctx context.Context) error { return k.dht.Bootstrap(ctx) }
func (k *KadDHT) Close() error                        { return k.dht.Close() }

// RoutingTableSize is a liveness signal for operators/tests.
func (k *KadDHT) RoutingTableSize() int { return k.dht.RoutingTable().Size() }

func providerCID(key []byte) (cid.Cid, error) {
	sum := sha256.Sum256(key)
	mhash, err := mh.Encode(sum[:], mh.SHA2_256)
	if err != nil {
		return cid.Undef, err
	}
	return cid.NewCidV1(cid.Raw, mhash), nil
}

func stmtRecordKey(key []byte, peerID string) string {
	return "/modelnet/stmt/" + hex.EncodeToString(key) + "/" + peerID
}

func manifestRecordKey(artifactID []byte) string {
	return "/modelnet/manifest/" + hex.EncodeToString(artifactID)
}

// PublishStatement announces this node as provider under every key
// the statement claims and stores the envelope as a DHT value under
// each key, so finders get the signed record, not just an address.
// The statement must already verify and must be ours to publish
// (Provide announces the local peer).
func (k *KadDHT) PublishStatement(ctx context.Context, stmt *statement.Statement, envelope []byte) error {
	verified, err := statement.Verify(envelope, time.Time{})
	if err != nil {
		return err
	}
	if string(verified.Peer) != string(stmt.Peer) {
		return errors.New("node: statement/envelope peer mismatch")
	}
	peerID := identity.B58Encode(stmt.Peer)
	keys, err := stmt.Keys()
	if err != nil {
		return err // spans too many record keys; refuse, don't publish (H3)
	}
	var errs []error
	for _, key := range keys {
		c, err := providerCID(key)
		if err != nil {
			return err
		}
		if err := k.dht.Provide(ctx, c, true); err != nil {
			errs = append(errs, fmt.Errorf("provide %x: %w", key[:8], err))
		}
		if err := k.dht.PutValue(ctx, stmtRecordKey(key, peerID), envelope); err != nil {
			errs = append(errs, fmt.Errorf("put statement %x: %w", key[:8], err))
		}
	}
	return errors.Join(errs...)
}

// FindProviders discovers provider peers for one §4.2 key, fetches
// each one's statement envelope, and returns only statements that
// verify and actually claim this key. Unverifiable records from the
// wire are dropped, never returned.
func (k *KadDHT) FindProviders(ctx context.Context, key []byte) ([]*statement.Statement, error) {
	c, err := providerCID(key)
	if err != nil {
		return nil, err
	}
	infos, err := k.dht.FindProviders(ctx, c)
	if err != nil {
		return nil, err
	}
	var out []*statement.Statement
	for _, info := range infos {
		env, err := k.dht.GetValue(ctx, stmtRecordKey(key, info.ID.String()))
		if err != nil {
			continue // provider without a fetchable statement: skip, don't fail the lookup
		}
		stmt, err := statement.Verify(env, time.Time{})
		if err != nil {
			continue
		}
		if !statementClaimsKey(stmt, key) {
			continue
		}
		out = append(out, stmt)
	}
	return out, nil
}

func statementClaimsKey(stmt *statement.Statement, key []byte) bool {
	keys, err := stmt.Keys()
	if err != nil {
		return false // over key cap: claims nothing admissible (H3)
	}
	for _, k := range keys {
		if string(k) == string(key) {
			return true
		}
	}
	return false
}

func (k *KadDHT) PutManifest(ctx context.Context, artifactID, manifestBytes []byte) error {
	if len(manifestBytes) > statement.MaxManifestDHTBytes {
		return fmt.Errorf("node: manifest %d bytes exceeds DHT cap %d",
			len(manifestBytes), statement.MaxManifestDHTBytes)
	}
	if sha256.Sum256(manifestBytes) != [32]byte(artifactID) {
		return errors.New("node: manifest bytes do not hash to artifactId, refusing to publish")
	}
	return k.dht.PutValue(ctx, manifestRecordKey(artifactID), manifestBytes)
}

func (k *KadDHT) GetManifest(ctx context.Context, artifactID []byte) ([]byte, error) {
	b, err := k.dht.GetValue(ctx, manifestRecordKey(artifactID))
	if err != nil {
		return nil, err
	}
	// Hash is truth regardless of source (SPEC §2.6).
	if sha256.Sum256(b) != [32]byte(artifactID) {
		return nil, errors.New("node: DHT manifest bytes do not hash to artifactId")
	}
	return b, nil
}

// modelnetValidator is the store-side admission gate for PUT_VALUE
// records (TRANSPORT.md §4.2): every node that stores a record checks
// it first, fail-closed. Select prefers the highest-seq statement
// (newer replaces older everywhere); equal-seq ties break by envelope
// bytes (lexicographically smallest), never by arrival order, so every
// observer holding the same value set selects the same record (M2).
type modelnetValidator struct{}

func (modelnetValidator) Validate(key string, value []byte) error {
	parts := strings.Split(strings.TrimPrefix(key, "/"), "/")
	// ["modelnet", "stmt", hexKey, peerId] | ["modelnet", "manifest", hexArtifact]
	if len(parts) < 2 || parts[0] != "modelnet" {
		return fmt.Errorf("node: unknown record key %q", key)
	}
	switch parts[1] {
	case "stmt":
		if len(parts) != 4 {
			return fmt.Errorf("node: malformed statement record key %q", key)
		}
		dhtKey, err := hex.DecodeString(parts[2])
		if err != nil || len(dhtKey) != 32 {
			return fmt.Errorf("node: malformed statement record key %q", key)
		}
		stmt, err := statement.Verify(value, time.Time{})
		if err != nil {
			return err
		}
		if identity.B58Encode(stmt.Peer) != parts[3] {
			return errors.New("node: statement peer does not match record key")
		}
		if !statementClaimsKey(stmt, dhtKey) {
			return errors.New("node: statement does not claim record key")
		}
		return nil
	case "manifest":
		if len(parts) != 3 {
			return fmt.Errorf("node: malformed manifest record key %q", key)
		}
		artifactID, err := hex.DecodeString(parts[2])
		if err != nil || len(artifactID) != 32 {
			return fmt.Errorf("node: malformed manifest record key %q", key)
		}
		if len(value) > statement.MaxManifestDHTBytes {
			return errors.New("node: manifest record too large")
		}
		if sha256.Sum256(value) != [32]byte(artifactID) {
			return errors.New("node: manifest record does not hash to artifactId")
		}
		return nil
	default:
		return fmt.Errorf("node: unknown record namespace %q", parts[1])
	}
}

func (modelnetValidator) Select(key string, values [][]byte) (int, error) {
	best, bestSeq := -1, uint64(0)
	for i, v := range values {
		stmt, err := statement.Verify(v, time.Time{})
		if err != nil {
			continue
		}
		if best < 0 || stmt.Seq > bestSeq ||
			(stmt.Seq == bestSeq && bytes.Compare(v, values[best]) < 0) {
			best, bestSeq = i, stmt.Seq
		}
	}
	if best >= 0 {
		return best, nil
	}
	// Manifest records (or all-invalid): first value; Validate has
	// already gated admission, and manifest bytes are hash-pinned,
	// so any valid copy is identical.
	if strings.Contains(key, "/manifest/") && len(values) > 0 {
		return 0, nil
	}
	return 0, errors.New("node: no valid record to select")
}
