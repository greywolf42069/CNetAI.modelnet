// Package transport holds the application-protocol surface of
// TRANSPORT.md §3: protocol IDs, gossip topics, deterministic-CBOR
// request/response codecs, the stream-handler logic for
// /modelnet/have, /modelnet/chunk, /modelnet/manifest, and
// /modelnet/challenge (challenge.go), and the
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
	"math/bits"

	"modelnet/node-go/internal/cbordet"
	"modelnet/node-go/internal/merkle"
	"modelnet/node-go/internal/statement"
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
	// StatusReplay: a possession challenge whose (seed, nonce) was
	// already answered (challenge.go). Distinct from BAD_REQUEST so
	// a challenger can tell a captured-request replay from a
	// malformed request.
	StatusReplay Status = 4
)

func (s Status) valid() bool { return s <= StatusReplay }

const MaxChunkLeaves = 4 // SPEC §2.3 transfer unit: <=4 leaves (1 MiB)/request

// MaxManifestBytes is the manifest format bound (SPEC §2.6,
// protocol/manifest.py MAX_MANIFEST_BYTES): no manifest larger than
// 1 MiB is valid, so no fetch/handler ever moves more than that
// (plus CBOR framing) for one manifest (M7).
const MaxManifestBytes = 1 << 20

// MaxProofHashes bounds Merkle proof length on the wire: a file has
// at most 2^22 leaves (depth <=22); 64 is generous headroom.
const MaxProofHashes = 64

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

// ValidateChunkRequest bounds a chunk request with checked
// arithmetic: file/leaf indices must name leaves that could exist
// (manifest caps), and LeafStart+LeafCount must not wrap (M7 —
// LeafStart=2^64-1 previously wrapped to indices [2^64-1,0,1,2]).
func ValidateChunkRequest(r ChunkRequest) error {
	if len(r.ArtifactID) != 32 {
		return fmt.Errorf("%w: artifactId must be 32 bytes", ErrBadRequest)
	}
	if r.LeafCount < 1 || r.LeafCount > MaxChunkLeaves {
		return fmt.Errorf("%w: leafCount must be 1..%d", ErrBadRequest, MaxChunkLeaves)
	}
	if r.FileIndex >= statement.MaxFilesPerArtifact {
		return fmt.Errorf("%w: fileIndex out of bounds", ErrBadRequest)
	}
	end, carry := bits.Add64(r.LeafStart, r.LeafCount, 0)
	if carry != 0 || end > statement.MaxLeavesPerFile {
		return fmt.Errorf("%w: leaf range out of bounds", ErrBadRequest)
	}
	return nil
}

func EncodeChunkRequest(r ChunkRequest) ([]byte, error) {
	if err := ValidateChunkRequest(r); err != nil {
		return nil, err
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
	if !ok || !ok1 || !ok2 || !ok3 || !ok4 || want > 1 {
		return ChunkRequest{}, fmt.Errorf("%w: malformed chunk request", ErrBadRequest)
	}
	req := ChunkRequest{art, file, start, count, want == 1}
	if err := ValidateChunkRequest(req); err != nil {
		return ChunkRequest{}, err
	}
	return req, nil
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
	if len(r.Leaves) > MaxChunkLeaves {
		return nil, fmt.Errorf("%w: too many leaves", ErrBadRequest)
	}
	for _, l := range r.Leaves {
		if len(l) > merkle.LeafSize {
			return nil, fmt.Errorf("%w: leaf exceeds %d bytes", ErrBadRequest, merkle.LeafSize)
		}
	}
	for _, proof := range r.Proofs {
		if len(proof) > MaxProofHashes {
			return nil, fmt.Errorf("%w: proof too long", ErrBadRequest)
		}
		for _, h := range proof {
			if len(h) != sha256.Size {
				return nil, fmt.Errorf("%w: proof hash must be 32 bytes", ErrBadRequest)
			}
		}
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
		if len(inner) > MaxProofHashes {
			return ChunkResponse{}, fmt.Errorf("%w: proof too long", ErrBadRequest)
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
	if len(manifestBytes) > MaxManifestBytes {
		return nil, fmt.Errorf("%w: manifest exceeds %d-byte format bound", ErrBadRequest, MaxManifestBytes)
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
	if len(expectedArtifactID) != 32 {
		return 0, nil, fmt.Errorf("%w: artifactId must be 32 bytes", ErrBadRequest)
	}
	if len(data) > MaxManifestBytes+4096 {
		return 0, nil, fmt.Errorf("%w: manifest response exceeds format bound", ErrBadRequest)
	}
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
	if len(body) > MaxManifestBytes {
		return 0, nil, fmt.Errorf("%w: manifest exceeds format bound", ErrBadRequest)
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
	if len(data) > statement.MaxStatementBytes+4096 {
		return 0, nil, fmt.Errorf("%w: have response exceeds statement bound", ErrBadRequest)
	}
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
	if !ok || !Status(status).valid() || !ok2 || len(body) > statement.MaxStatementBytes {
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

// ChunkSizer is an optional LeafSource capability (re-audit F3): it
// returns an upper bound on the EncodeChunkResponse length for the
// requested chunk, and ok=true only when the source holds every
// requested leaf. ok=false means the chunk cannot be served in
// full (unknown artifact/range, or any leaf unheld): the handler
// answers NOT_HAVE immediately, uncharged, with no throttle wait
// and no leaf reads. When ok=true the handler reserves bandwidth
// before reading leaves so shed/cancelled work does not burn
// disk/CPU first. Sources that do not implement ChunkSizer stay on
// the post-encode throttle path.
type ChunkSizer interface {
	ChunkResponseSize(artifactID []byte, fileIndex, leafStart, leafCount uint64, wantProof bool) (int64, bool)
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
	if len(artifactID) != 32 || len(root) != sha256.Size {
		return fmt.Errorf("%w: artifactId/root must be 32 bytes", ErrUnverified)
	}
	if len(leaf) > merkle.LeafSize || len(proof) > MaxProofHashes {
		return fmt.Errorf("%w: leaf/proof exceeds size bounds", ErrUnverified)
	}
	if store == nil {
		return fmt.Errorf("%w: no verified store configured", ErrUnverified)
	}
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
	if len(artifactID) != 32 {
		return fmt.Errorf("%w: artifactId must be 32 bytes", ErrUnverified)
	}
	if len(manifestBytes) > MaxManifestBytes {
		return fmt.Errorf("%w: manifest exceeds format bound", ErrUnverified)
	}
	if store == nil {
		return fmt.Errorf("%w: no manifest store configured", ErrUnverified)
	}
	if sha256.Sum256(manifestBytes) != [32]byte(artifactID) {
		return fmt.Errorf("%w: manifest bytes do not hash to artifactId", ErrUnverified)
	}
	return store.StoreVerifiedManifest(ctx, artifactID, manifestBytes)
}

type ManifestStore interface {
	StoreVerifiedManifest(ctx context.Context, artifactID, manifestBytes []byte) error
}
