// Package identity is the node's Ed25519 peer identity
// (TRANSPORT.md §1-2): generated locally, no registration. The PeerId
// is the libp2p identity multihash of the protobuf-encoded public key
// (36 bytes, inlined), rendered base58btc as "12D3KooW…" — byte-identical
// to stage1/protocol/transport.py and to what go-libp2p derives from the
// same key, so the stdlib core and the libp2p host agree on who we are.
//
// Key storage here is a raw 32-byte seed file at 0600 — skeleton-grade.
// A production keystore (encrypted at rest, libp2p keystore format) is
// an open item; the seed must never appear in records or logs.
package identity

import (
	"crypto/ed25519"
	"crypto/rand"
	"errors"
	"fmt"
	"math/big"
	"os"
	"path/filepath"
	"strings"
)

type Identity struct {
	priv ed25519.PrivateKey // seed + pubkey; never serialize this
	Pub  ed25519.PublicKey
}

// FromSeed builds an identity from a 32-byte Ed25519 seed.
func FromSeed(seed []byte) (*Identity, error) {
	if len(seed) != ed25519.SeedSize {
		return nil, fmt.Errorf("identity: seed must be %d bytes", ed25519.SeedSize)
	}
	priv := ed25519.NewKeyFromSeed(seed)
	return &Identity{priv: priv, Pub: priv.Public().(ed25519.PublicKey)}, nil
}

// Generate creates a fresh identity. Rotating identity is free and
// loses only reputation history (SPEC §3.1).
func Generate() (*Identity, error) {
	seed := make([]byte, ed25519.SeedSize)
	if _, err := rand.Read(seed); err != nil {
		return nil, err
	}
	return FromSeed(seed)
}

// LoadOrCreate reads the seed at path, or generates and persists one
// (0600, parent dir 0700) if absent. An existing file with wrong size
// or loose permissions is refused rather than silently trusted/fixed.
func LoadOrCreate(path string) (*Identity, error) {
	data, err := os.ReadFile(path)
	if err == nil {
		if st, serr := os.Stat(path); serr == nil && st.Mode().Perm()&0o077 != 0 {
			return nil, fmt.Errorf("identity: %s permissions %o too open, want 0600", path, st.Mode().Perm())
		}
		return FromSeed(data)
	}
	if !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	id, err := Generate()
	if err != nil {
		return nil, err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return nil, err
	}
	// O_EXCL: never clobber a key another process just created.
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return nil, err
	}
	if _, err := f.Write(id.priv.Seed()); err != nil {
		f.Close()
		return nil, err
	}
	if err := f.Close(); err != nil {
		return nil, err
	}
	return id, nil
}

// Sign signs msg with the identity key (provider statements, gossip).
func (id *Identity) Sign(msg []byte) []byte { return ed25519.Sign(id.priv, msg) }

// PrivateKey exposes the key for the libp2p host constructor only.
// Callers must not log or persist it anywhere else.
func (id *Identity) PrivateKey() ed25519.PrivateKey { return id.priv }

// PeerIDBytes derives the libp2p PeerId (multihash bytes) for an
// Ed25519 public key: 0x00 || varint(36) || protobuf{1: Ed25519, 2: pub}.
func PeerIDBytes(pub []byte) ([]byte, error) {
	if len(pub) != ed25519.PublicKeySize {
		return nil, fmt.Errorf("identity: public key must be %d bytes", ed25519.PublicKeySize)
	}
	proto := append([]byte{0x08, 0x01, 0x12, 0x20}, pub...)
	return append([]byte{0x00, byte(len(proto))}, proto...), nil
}

// PubKeyFromPeerID extracts the inlined Ed25519 key from a PeerId,
// refusing anything that is not exactly that shape (fail-closed).
func PubKeyFromPeerID(peerID []byte) ([]byte, error) {
	if len(peerID) != 38 || peerID[0] != 0x00 || peerID[1] != 36 ||
		string(peerID[2:6]) != "\x08\x01\x12\x20" {
		return nil, errors.New("identity: not an inlined Ed25519 libp2p PeerId")
	}
	return append([]byte(nil), peerID[6:]...), nil
}

func (id *Identity) PeerIDBytes() []byte {
	b, _ := PeerIDBytes(id.Pub) // Pub is well-formed by construction
	return b
}

func (id *Identity) PeerIDString() string { return B58Encode(id.PeerIDBytes()) }

const b58Alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

// B58Encode is base58btc (Bitcoin alphabet), as libp2p renders PeerIds.
func B58Encode(data []byte) string {
	n := new(big.Int).SetBytes(data)
	base := big.NewInt(58)
	mod := new(big.Int)
	var rev []byte
	for n.Sign() > 0 {
		n.DivMod(n, base, mod)
		rev = append(rev, b58Alphabet[mod.Int64()])
	}
	zeros := 0
	for zeros < len(data) && data[zeros] == 0 {
		zeros++
	}
	var sb strings.Builder
	sb.WriteString(strings.Repeat("1", zeros))
	for i := len(rev) - 1; i >= 0; i-- {
		sb.WriteByte(rev[i])
	}
	return sb.String()
}

func B58Decode(text string) ([]byte, error) {
	n := big.NewInt(0)
	base := big.NewInt(58)
	for _, ch := range text {
		idx := strings.IndexRune(b58Alphabet, ch)
		if idx < 0 {
			return nil, errors.New("identity: invalid base58 character")
		}
		n.Mul(n, base)
		n.Add(n, big.NewInt(int64(idx)))
	}
	zeros := 0
	for zeros < len(text) && text[zeros] == '1' {
		zeros++
	}
	return append(make([]byte, zeros), n.Bytes()...), nil
}
