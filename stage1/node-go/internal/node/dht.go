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
	ds "github.com/ipfs/go-datastore"
	dssync "github.com/ipfs/go-datastore/sync"
	dht "github.com/libp2p/go-libp2p-kad-dht"
	kadrecords "github.com/libp2p/go-libp2p-kad-dht/records"
	"github.com/libp2p/go-libp2p/core/host"
	"github.com/libp2p/go-libp2p/core/peer"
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
// Wire-path caps (M3): the stock kad record store has no cap hook,
// so the DHT runs on cappedDatastore (datastore.go), which enforces
// per-key (64, diversity-aware eviction) / per-peer (512) / global
// caps on statement values, provider records, and manifest values at
// the datastore layer, under the validator's fail-closed admission.
// Residual: the wrapper recognizes kad-dht's current datastore key
// shapes; an upstream format change would degrade caps to
// validator-only until the wrapper is updated (tests pin the shapes).
type KadDHT struct {
	dht       *dht.IpfsDHT
	localPeer peer.ID
	store     *cappedDatastore
}

var _ records.DHT = (*KadDHT)(nil)

func NewKadDHT(ctx context.Context, h host.Host, serverMode bool) (*KadDHT, error) {
	mode := dht.ModeAuto // AutoNAT reachability drives client/server
	if serverMode {
		mode = dht.ModeServer
	}
	capped := newCappedDatastore(dssync.MutexWrap(ds.NewMapDatastore()))
	kd, err := dht.New(h,
		dht.ProtocolPrefix(protocol.ID("/modelnet")), // -> /modelnet/kad/1.0.0
		dht.Mode(mode),
		dht.BucketSize(DHTBucketSize),
		dht.Concurrency(DHTConcurrency),
		dht.NamespacedValidator("modelnet", modelnetValidator{}),
		dht.Datastore(capped), // wire-path record caps (M3)
		dht.MaxRecordAge(statement.RecordTTLSeconds*time.Second),
		dht.ValueGCInterval(time.Hour),
		dht.ProviderManagerOpts(
			kadrecords.ProvideValidity(statement.RecordTTLSeconds*time.Second),
			kadrecords.CleanupInterval(time.Hour),
		),
	)
	if err != nil {
		return nil, fmt.Errorf("node: kad-dht: %w", err)
	}
	return &KadDHT{dht: kd, localPeer: h.ID(), store: capped}, nil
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

// decodeCanonicalHex32 decodes a record-key hex segment only in its
// canonical form: exactly the lowercase hex.EncodeToString output
// stmtRecordKey/manifestRecordKey produce. hex.DecodeString alone
// accepts uppercase, which split one record key into two cap
// namespaces in the datastore and filed records under keys
// FindProviders/GetManifest never construct (gate LOW). Non-
// canonical keys are refused at the validator, fail-closed; the
// datastore additionally bucket-normalizes as defense in depth.
func decodeCanonicalHex32(s string) ([]byte, error) {
	b, err := hex.DecodeString(s)
	if err != nil || len(b) != 32 || hex.EncodeToString(b) != s {
		return nil, fmt.Errorf("node: non-canonical record key hex %q", s)
	}
	return b, nil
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
	if stmt == nil || !bytes.Equal(verified.Peer, stmt.Peer) ||
		!bytes.Equal(verified.Artifact, stmt.Artifact) || verified.Seq != stmt.Seq {
		return errors.New("node: statement/envelope mismatch")
	}
	// Local peer only (LOW): Provide announces the local peer, so
	// publishing another peer's statement would create a false
	// provider record pointing at us.
	if !bytes.Equal(verified.Peer, []byte(k.localPeer)) {
		return errors.New("node: refusing to publish another peer's statement")
	}
	peerID := identity.B58Encode(verified.Peer)
	keys, err := verified.Keys()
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

// maxFindProvidersExamined hard-caps how many discovered provider
// records one FindProviders call examines (gate LOW): the 64-valid
// cap alone did not bound the seen-set or the GetValue count when
// every discovered record was invalid — an all-invalid flood was
// iterated in full. 256 = 4x the per-key bucket cap: enough slack
// for invalid/duplicate records ahead of honest ones, bounded work
// and memory regardless of what kad returns.
const maxFindProvidersExamined = 256

// providerEnvelope is a verified statement with its raw envelope,
// for merged-discovery tie-breaking (equal-seq smallest envelope,
// gate M2) across DHT/gossip/solicitation sources.
type providerEnvelope struct {
	stmt     *statement.Statement
	envelope []byte
}

// FindProviders discovers provider peers for one §4.2 key, fetches
// each one's statement envelope, and returns only statements that
// verify and actually claim this key. Unverifiable records from the
// wire are dropped, never returned.
func (k *KadDHT) FindProviders(ctx context.Context, key []byte) ([]*statement.Statement, error) {
	found, err := k.findProviderEnvelopes(ctx, key)
	out := make([]*statement.Statement, 0, len(found))
	for _, pe := range found {
		out = append(out, pe.stmt)
	}
	return out, err
}

func (k *KadDHT) findProviderEnvelopes(ctx context.Context, key []byte) ([]providerEnvelope, error) {
	c, err := providerCID(key)
	if err != nil {
		return nil, err
	}
	infos, err := k.dht.FindProviders(ctx, c)
	if err != nil {
		return nil, err
	}
	return selectProviderEnvelopes(ctx, infos, key,
		func(ctx context.Context, id peer.ID) ([]byte, error) {
			return k.dht.GetValue(ctx, stmtRecordKey(key, id.String()))
		})
}

// selectProviderEnvelopes is FindProviders' bounded selection loop,
// factored out for tests: at most maxFindProvidersExamined infos
// are examined (seen-set and fetch count bounded even if every
// record is invalid), at most MaxRecordsPerKey verified statements
// are returned, duplicates fetch once.
func selectProviderEnvelopes(ctx context.Context, infos []peer.AddrInfo, key []byte,
	fetch func(context.Context, peer.ID) ([]byte, error)) ([]providerEnvelope, error) {
	var out []providerEnvelope
	seen := make(map[peer.ID]bool, min(len(infos), maxFindProvidersExamined))
	examined := 0
	for _, info := range infos {
		if len(out) >= statement.MaxRecordsPerKey {
			break // census view is capped like the store bucket
		}
		if examined >= maxFindProvidersExamined {
			break // hard iteration cap (gate LOW): invalid floods end here
		}
		examined++
		if err := ctx.Err(); err != nil {
			return out, err
		}
		if seen[info.ID] {
			continue
		}
		seen[info.ID] = true
		env, err := fetch(ctx, info.ID)
		if err != nil {
			continue // provider without a fetchable statement: skip, don't fail the lookup
		}
		stmt, err := statement.Verify(env, time.Time{})
		if err != nil {
			continue
		}
		if !bytes.Equal(stmt.Peer, []byte(info.ID)) {
			continue // statement must belong to the discovered provider
		}
		if !statementClaimsKey(stmt, key) {
			continue
		}
		out = append(out, providerEnvelope{stmt, env})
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
	// Length-checked before any [32]byte conversion: a short
	// artifactId is an error, never a panic (M7).
	if err := records.VerifyManifestBytes(artifactID, manifestBytes); err != nil {
		return err
	}
	return k.dht.PutValue(ctx, manifestRecordKey(artifactID), manifestBytes)
}

func (k *KadDHT) GetManifest(ctx context.Context, artifactID []byte) ([]byte, error) {
	if len(artifactID) != 32 {
		return nil, errors.New("node: artifactId must be 32 bytes")
	}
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
		dhtKey, err := decodeCanonicalHex32(parts[2])
		if err != nil {
			return fmt.Errorf("node: malformed statement record key %q", key)
		}
		if len(value) > statement.MaxStatementBytes {
			return errors.New("node: statement record too large")
		}
		stmt, err := statement.Verify(value, time.Time{})
		if err != nil {
			return err
		}
		if stmt.KeyCount() > statement.MaxRecordsPerPeer {
			return errors.New("node: statement spans too many record keys")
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
		artifactID, err := decodeCanonicalHex32(parts[2])
		if err != nil {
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
	// Manifest records: first value that actually hashes to the
	// artifactId in the key (never blindly the first arrival).
	if parts := strings.Split(strings.TrimPrefix(key, "/"), "/"); len(parts) == 3 &&
		parts[0] == "modelnet" && parts[1] == "manifest" {
		artifactID, err := decodeCanonicalHex32(parts[2])
		if err == nil {
			for i, v := range values {
				if len(v) <= statement.MaxManifestDHTBytes &&
					sha256.Sum256(v) == [32]byte(artifactID) {
					return i, nil
				}
			}
		}
		return 0, errors.New("node: no manifest record hashes to artifactId")
	}
	return 0, errors.New("node: no valid record to select")
}
