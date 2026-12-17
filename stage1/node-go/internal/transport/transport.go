// Package transport holds the application-protocol surface of
// TRANSPORT.md §3: protocol IDs, gossip topics, deterministic-CBOR
// request/response codecs, the stream-handler logic for
// /modelnet/have, /modelnet/chunk, and /modelnet/manifest, and the
// verify-before-store admission hook.
//
// The handlers here are pure functions over request bytes plus source
// interfaces — no sockets, no libp2p types — so they are unit-testable
// stdlib-only and the libp2p wiring (internal/node) is a thin adapter
// from network streams to these functions. Status codes are
// first-class: NOT_HAVE and BUSY are honest answers, not errors.
package transport

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"

	"modelnet/node-go/internal/cbordet"
	"modelnet/node-go/internal/merkle"
)

// Application protocol IDs (TRANSPORT.md §3). Versioned strings; a v2
// speaks alongside, never a silent extension.
const (
	ProtoChunk    = "/modelnet/chunk/1.0.0"
	ProtoManifest = "/modelnet/manifest/1.0.0"
	ProtoHave     = "/modelnet/have/1.0.0"
	ProtoKad      = "/modelnet/kad/1.0.0" // private DHT; never the IPFS DHT
)

// Stock libp2p protocols the host enables (implemented by the stack).
const (
	ProtoIdentify  = "/ipfs/id/1.0.0"
	ProtoPing      = "/ipfs/ping/1.0.0"
	ProtoAutoNAT   = "/libp2p/autonat/1.0.0"
	ProtoRelayHop  = "/libp2p/circuit/relay/0.2.0/hop"
	ProtoRelayStop = "/libp2p/circuit/relay/0.2.0/stop"
	ProtoDCUtR     = "/libp2p/dcutr"
	ProtoNoise     = "/noise"
	ProtoYamux     = "/yamux/1.0.0"
)

// Gossipsub topics (SPEC §3.3): StrictSign + validate-before-forward.
// The /modelnet/1/have payload is the signed provider statement, so a
// gossip hint and a DHT record are the same verifiable object.
const (
	TopicManifestAnnounce = "/modelnet/1/manifest-announce"
	TopicJobs             = "/modelnet/1/jobs"
	TopicHave             = "/modelnet/1/have"
	TopicEpoch            = "/modelnet/1/epoch"
	TopicChallenges       = "/modelnet/1/challenges"
)

var Topics = []string{
	TopicManifestAnnounce, TopicJobs, TopicHave, TopicEpoch, TopicChallenges,
}

type Status uint64

const (
	StatusOK         Status = 0
	StatusNotHave    Status = 1
	StatusBusy       Status = 2
	StatusBadRequest Status = 3
)

func (s Status) valid() bool { return s <= StatusBadRequest }

const MaxChunkLeaves = 4 // SPEC §2.3 transfer unit: <=4 leaves (1 MiB)/request

var ErrBadRequest = errors.New("transport: bad request")

// --- /modelnet/chunk/1.0.0 ---
// Request:  [artifactId, fileIndex, leafStart, leafCount<=4, wantProof]
// Response: [status, [leaf…], [[siblingHash…]…]]

type ChunkRequest struct {
	ArtifactID []byte
	FileIndex  uint64
	LeafStart  uint64
	LeafCount  uint64
	WantProof  bool
}

func EncodeChunkRequest(r ChunkRequest) ([]byte, error) {
	if len(r.ArtifactID) != 32 {
		return nil, fmt.Errorf("%w: artifactId must be 32 bytes", ErrBadRequest)
	}
	if r.LeafCount < 1 || r.LeafCount > MaxChunkLeaves {
		return nil, fmt.Errorf("%w: leafCount must be 1..%d", ErrBadRequest, MaxChunkLeaves)
	}
	want := uint64(0)
	if r.WantProof {
		want = 1
	}
	return cbordet.Encode([]any{r.ArtifactID, r.FileIndex, r.LeafStart, r.LeafCount, want})
}

func DecodeChunkRequest(data []byte) (ChunkRequest, error) {
	obj, err := cbordet.Decode(data)
	if err != nil {
		return ChunkRequest{}, fmt.Errorf("%w: malformed chunk request", ErrBadRequest)
	}
	arr, ok := obj.([]any)
	if !ok || len(arr) != 5 {
		return ChunkRequest{}, fmt.Errorf("%w: malformed chunk request", ErrBadRequest)
	}
	art, ok := arr[0].([]byte)
	file, ok1 := arr[1].(uint64)
	start, ok2 := arr[2].(uint64)
	count, ok3 := arr[3].(uint64)
	want, ok4 := arr[4].(uint64)
	if !ok || len(art) != 32 || !ok1 || !ok2 || !ok3 || !ok4 ||
		count < 1 || count > MaxChunkLeaves || want > 1 {
		return ChunkRequest{}, fmt.Errorf("%w: malformed chunk request", ErrBadRequest)
	}
	return ChunkRequest{art, file, start, count, want == 1}, nil
}

type ChunkResponse struct {
	Status Status
	Leaves [][]byte
	Proofs [][][]byte // per-leaf sibling hashes; empty slices if !wantProof
}

func EncodeChunkResponse(r ChunkResponse) ([]byte, error) {
	if !r.Status.valid() {
		return nil, fmt.Errorf("%w: unknown status", ErrBadRequest)
	}
	if r.Status == StatusOK && len(r.Leaves) != len(r.Proofs) {
		return nil, fmt.Errorf("%w: leaves/proofs length mismatch", ErrBadRequest)
	}
	leaves := make([]any, len(r.Leaves))
	for i, l := range r.Leaves {
		leaves[i] = l
	}
	proofs := make([]any, len(r.Proofs))
	for i, p := range r.Proofs {
		inner := make([]any, len(p))
		for j, h := range p {
			inner[j] = h
		}
		proofs[i] = inner
	}
	return cbordet.Encode([]any{uint64(r.Status), leaves, proofs})
}

func DecodeChunkResponse(data []byte) (ChunkResponse, error) {
	obj, err := cbordet.Decode(data)
	if err != nil {
		return ChunkResponse{}, fmt.Errorf("%w: malformed chunk response", ErrBadRequest)
	}
	arr, ok := obj.([]any)
	if !ok || len(arr) != 3 {
		return ChunkResponse{}, fmt.Errorf("%w: malformed chunk response", ErrBadRequest)
	}
	status, ok := arr[0].(uint64)
	rawLeaves, ok1 := arr[1].([]any)
	rawProofs, ok2 := arr[2].([]any)
	if !ok || !Status(status).valid() || !ok1 || !ok2 ||
		len(rawLeaves) != len(rawProofs) || len(rawLeaves) > MaxChunkLeaves {
		return ChunkResponse{}, fmt.Errorf("%w: malformed chunk response", ErrBadRequest)
	}
	resp := ChunkResponse{Status: Status(status)}
	for _, rl := range rawLeaves {
		leaf, ok := rl.([]byte)
		if !ok || len(leaf) > merkle.LeafSize {
			return ChunkResponse{}, fmt.Errorf("%w: malformed leaf", ErrBadRequest)
		}
		resp.Leaves = append(resp.Leaves, leaf)
	}
	for _, rp := range rawProofs {
		inner, ok := rp.([]any)
		if !ok {
			return ChunkResponse{}, fmt.Errorf("%w: malformed proof", ErrBadRequest)
		}
		var proof [][]byte
		for _, rh := range inner {
			h, ok := rh.([]byte)
			if !ok || len(h) != sha256.Size {
				return ChunkResponse{}, fmt.Errorf("%w: malformed proof hash", ErrBadRequest)
			}
			proof = append(proof, h)
		}
		resp.Proofs = append(resp.Proofs, proof)
	}
	return resp, nil
}

// --- /modelnet/manifest/1.0.0 ---
// Request: [artifactId]  Response: [status, manifestBytes]

func EncodeManifestRequest(artifactID []byte) ([]byte, error) {
	if len(artifactID) != 32 {
		return nil, fmt.Errorf("%w: artifactId must be 32 bytes", ErrBadRequest)
	}
	return cbordet.Encode([]any{artifactID})
}

func DecodeArtifactRequest(data []byte) ([]byte, error) {
	// Shared by /manifest and /have: both are [artifactId].
	obj, err := cbordet.Decode(data)
	if err != nil {
		return nil, fmt.Errorf("%w: malformed artifact request", ErrBadRequest)
	}
	arr, ok := obj.([]any)
	if !ok || len(arr) != 1 {
		return nil, fmt.Errorf("%w: malformed artifact request", ErrBadRequest)
	}
	art, ok := arr[0].([]byte)
	if !ok || len(art) != 32 {
		return nil, fmt.Errorf("%w: malformed artifact request", ErrBadRequest)
	}
	return art, nil
}

func EncodeManifestResponse(status Status, manifestBytes []byte) ([]byte, error) {
	if !status.valid() {
		return nil, fmt.Errorf("%w: unknown status", ErrBadRequest)
	}
	if manifestBytes == nil {
		manifestBytes = []byte{}
	}
	return cbordet.Encode([]any{uint64(status), manifestBytes})
}

// DecodeManifestResponse enforces the manifest-hash-is-truth rule
// (SPEC §2.6): OK bytes that do not hash to the requested artifactId
// are refused here, so no caller can forget the check.
func DecodeManifestResponse(data, expectedArtifactID []byte) (Status, []byte, error) {
	obj, err := cbordet.Decode(data)
	if err != nil {
		return 0, nil, fmt.Errorf("%w: malformed manifest response", ErrBadRequest)
	}
	arr, ok := obj.([]any)
	if !ok || len(arr) != 2 {
		return 0, nil, fmt.Errorf("%w: malformed manifest response", ErrBadRequest)
	}
	status, ok := arr[0].(uint64)
	body, ok2 := arr[1].([]byte)
	if !ok || !Status(status).valid() || !ok2 {
		return 0, nil, fmt.Errorf("%w: malformed manifest response", ErrBadRequest)
	}
	if Status(status) == StatusOK && sha256.Sum256(body) != [32]byte(expectedArtifactID) {
		return 0, nil, fmt.Errorf("%w: manifest bytes do not hash to artifactId", ErrBadRequest)
	}
	return Status(status), body, nil
}

// --- /modelnet/have/1.0.0 ---
// Request: [artifactId]
// Response: [status, statementEnvelope] — the signed provider
// statement for that artifact, or NOT_HAVE with an empty envelope.
// (Python prototype pins the statement format; the have envelope
// framing follows the manifest pattern. Flagged in README as a
// format the next cross-implementation pass should pin in
// transport.py too.)

func EncodeHaveResponse(status Status, envelope []byte) ([]byte, error) {
	return EncodeManifestResponse(status, envelope) // same [status, bytes] shape
}

func DecodeHaveResponse(data []byte) (Status, []byte, error) {
	obj, err := cbordet.Decode(data)
	if err != nil {
		return 0, nil, fmt.Errorf("%w: malformed have response", ErrBadRequest)
	}
	arr, ok := obj.([]any)
	if !ok || len(arr) != 2 {
		return 0, nil, fmt.Errorf("%w: malformed have response", ErrBadRequest)
	}
	status, ok := arr[0].(uint64)
	body, ok2 := arr[1].([]byte)
	if !ok || !Status(status).valid() || !ok2 {
		return 0, nil, fmt.Errorf("%w: malformed have response", ErrBadRequest)
	}
	return Status(status), body, nil
}

// --- Sources the handlers serve from ---
// Implemented by the slice-store lane in production; in-memory fakes
// in tests. ok=false means NOT_HAVE, an honest answer.

type LeafSource interface {
	// Leaf returns leaf bytes and its Merkle inclusion proof.
	Leaf(ctx context.Context, artifactID []byte, fileIndex, leafIndex uint64) (leaf []byte, proof [][]byte, ok bool)
}

type ManifestSource interface {
	Manifest(ctx context.Context, artifactID []byte) (manifestBytes []byte, ok bool)
}

type HaveSource interface {
	// HaveStatement returns this node's current signed provider
	// statement envelope for the artifact, if it holds any of it.
	HaveStatement(ctx context.Context, artifactID []byte) (envelope []byte, ok bool)
}

// --- Verify-before-store (SPEC §3.6, TRANSPORT.md §3) ---
// Transport authentication proves who sent bytes; the Merkle proof
// proves they are the right bytes. Neither substitutes for the other,
// and unverified bytes are never stored, served, counted, or relayed.

// LeafVerifier checks a leaf against a manifest file root. The hook
// interface exists so the slice-store lane can substitute its own
// verifier (e.g. one consulting persisted leaf hashes) without
// touching transport code.
type LeafVerifier interface {
	VerifyLeaf(root []byte, leafCount, leafIndex uint64, leaf []byte, proof [][]byte) bool
}

type MerkleVerifier struct{}

func (MerkleVerifier) VerifyLeaf(root []byte, leafCount, leafIndex uint64, leaf []byte, proof [][]byte) bool {
	return merkle.VerifyProof(root, leaf, leafIndex, proof, leafCount)
}

// VerifiedStore is the only store transport may write to, and only
// through AdmitChunk below. Implementations may assume every leaf
// handed to StoreVerifiedLeaf has already passed verification —
// that assumption is the invariant this package exists to keep.
type VerifiedStore interface {
	StoreVerifiedLeaf(ctx context.Context, artifactID []byte, fileIndex, leafIndex uint64, leaf []byte, proof [][]byte) error
}

var ErrUnverified = errors.New("transport: leaf failed Merkle verification, not stored")

// AdmitChunk is the verify-before-store gate: the store is touched
// only after the proof verifies against the manifest root. Any
// failure stores nothing and returns ErrUnverified.
func AdmitChunk(ctx context.Context, store VerifiedStore, verifier LeafVerifier,
	artifactID, root []byte, leafCount, fileIndex, leafIndex uint64,
	leaf []byte, proof [][]byte) error {
	if verifier == nil {
		verifier = MerkleVerifier{}
	}
	if !verifier.VerifyLeaf(root, leafCount, leafIndex, leaf, proof) {
		return ErrUnverified
	}
	return store.StoreVerifiedLeaf(ctx, artifactID, fileIndex, leafIndex, leaf, proof)
}

// AdmitManifest applies the same discipline to manifests: bytes enter
// the store only if SHA-256(bytes) == artifactId (SPEC §2.6).
func AdmitManifest(ctx context.Context, store ManifestStore, artifactID, manifestBytes []byte) error {
	if sha256.Sum256(manifestBytes) != [32]byte(artifactID) {
		return fmt.Errorf("%w: manifest bytes do not hash to artifactId", ErrUnverified)
	}
	return store.StoreVerifiedManifest(ctx, artifactID, manifestBytes)
}

type ManifestStore interface {
	StoreVerifiedManifest(ctx context.Context, artifactID, manifestBytes []byte) error
}
