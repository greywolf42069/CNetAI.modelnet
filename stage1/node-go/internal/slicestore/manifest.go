package slicestore

// Manifest schema v1 validation/building, mirroring
// stage1/protocol/manifest.py fail-closed: same caps, same path
// rules (incl. Windows reserved names, trailing dot/space, colon,
// control chars, case/NFC collision aliasing), same canonical
// re-encode equality check. artifactId = SHA-256(canonical bytes).

import (
	"bytes"
	"crypto/sha256"
	"errors"
	"fmt"
	"strings"
	"unicode"
	"unicode/utf8"

	"golang.org/x/text/cases"
	"golang.org/x/text/unicode/norm"

	"modelnet/node-go/internal/cbordet"
	"modelnet/node-go/internal/merkle"
)

const (
	MaxFiles         = 4096
	MaxFileSize      = 1 << 40 // 1 TiB per file
	MaxTotalSize     = 1 << 42 // 4 TiB total
	MaxPathLen       = 512     // runes, as in manifest.py
	MaxMetadataLen   = 4096    // bytes of UTF-8
	MaxManifestBytes = 1 << 20 // 1 MiB
)

// EmptyRoot is the merkle root of an empty file: SHA-256("").
var EmptyRoot = sha256.Sum256(nil)

var ErrManifest = errors.New("slicestore: invalid manifest")

type FileEntry struct {
	Path       string
	Size       uint64
	LeafCount  uint64
	MerkleRoot []byte // 32 bytes
}

type Manifest struct {
	CreatedAt   uint64
	Files       []FileEntry
	Predecessor []byte // nil if absent
	Metadata    string
	HasMetadata bool
}

// ExpectedLeafLength is the exact byte length of leaf index for a
// manifest file entry (full LeafSize except a possibly-short last
// leaf). ok=false if index/leafCount/size are inconsistent.
func ExpectedLeafLength(size, leafCount, index uint64) (uint64, bool) {
	if size > MaxFileSize {
		return 0, false
	}
	var expected uint64
	if size > 0 {
		expected = (size + merkle.LeafSize - 1) / merkle.LeafSize
	}
	if leafCount != expected || index >= leafCount {
		return 0, false
	}
	if index < leafCount-1 {
		return merkle.LeafSize, true
	}
	return size - (leafCount-1)*merkle.LeafSize, true
}

var windowsReserved = func() map[string]bool {
	m := map[string]bool{"con": true, "prn": true, "aux": true, "nul": true,
		"conin$": true, "conout$": true}
	for i := 0; i < 10; i++ {
		m[fmt.Sprintf("com%d", i)] = true
		m[fmt.Sprintf("lpt%d", i)] = true
	}
	return m
}()

var caseFolder = cases.Fold()

func pathCollisionKey(path string) string {
	// Case-insensitive and normalization-insensitive filesystems
	// alias these spellings; casefolding can introduce decomposed
	// sequences, so normalize again after folding (manifest.py).
	return norm.NFC.String(caseFolder.String(norm.NFC.String(path)))
}

// ValidatePath mirrors manifest.py validate_path.
func ValidatePath(path string) error {
	if path == "" || utf8.RuneCountInString(path) > MaxPathLen || !utf8.ValidString(path) {
		return fmt.Errorf("%w: bad path type/length", ErrManifest)
	}
	if strings.HasPrefix(path, "/") || strings.ContainsAny(path, "\\:") {
		return fmt.Errorf("%w: illegal path characters: %q", ErrManifest, path)
	}
	for _, c := range path {
		if unicode.IsControl(c) { // category Cc
			return fmt.Errorf("%w: control character in path: %q", ErrManifest, path)
		}
	}
	for _, p := range strings.Split(path, "/") {
		if p == "" || p == "." || p == ".." {
			return fmt.Errorf("%w: illegal path component in %q", ErrManifest, path)
		}
		if strings.HasSuffix(p, ".") || strings.HasSuffix(p, " ") {
			return fmt.Errorf("%w: path component ends in dot/space in %q", ErrManifest, path)
		}
		stem := p
		if i := strings.Index(p, "."); i >= 0 {
			stem = p[:i]
		}
		if windowsReserved[caseFolder.String(stem)] {
			return fmt.Errorf("%w: Windows reserved name in path %q", ErrManifest, path)
		}
	}
	return nil
}

// validateManifestFields checks a constructed Manifest against every
// cap/invariant (the build_manifest round-trip in manifest.py).
func validateManifestFields(m *Manifest) error {
	if len(m.Files) == 0 {
		return fmt.Errorf("%w: manifest must contain at least one file", ErrManifest)
	}
	if len(m.Files) > MaxFiles {
		return fmt.Errorf("%w: too many files: %d > %d", ErrManifest, len(m.Files), MaxFiles)
	}
	var total uint64
	seenFiles := map[string]bool{}
	seenDirs := map[string]bool{}
	for _, f := range m.Files {
		if err := ValidatePath(f.Path); err != nil {
			return err
		}
		folded := pathCollisionKey(f.Path)
		parts := strings.Split(f.Path, "/")
		var ancestors []string
		for i := 1; i < len(parts); i++ {
			ancestors = append(ancestors, pathCollisionKey(strings.Join(parts[:i], "/")))
		}
		if seenFiles[folded] || seenDirs[folded] {
			return fmt.Errorf("%w: duplicate path %q", ErrManifest, f.Path)
		}
		for _, a := range ancestors {
			if seenFiles[a] {
				return fmt.Errorf("%w: path %q lives under a file path", ErrManifest, f.Path)
			}
		}
		seenFiles[folded] = true
		for _, a := range ancestors {
			seenDirs[a] = true
		}
		if f.Size > MaxFileSize {
			return fmt.Errorf("%w: file size out of range for %q", ErrManifest, f.Path)
		}
		total += f.Size
		if total > MaxTotalSize {
			return fmt.Errorf("%w: total size cap exceeded", ErrManifest)
		}
		var expected uint64
		if f.Size > 0 {
			expected = (f.Size + merkle.LeafSize - 1) / merkle.LeafSize
		}
		if f.LeafCount != expected {
			return fmt.Errorf("%w: leafCount != expected %d for %q", ErrManifest, expected, f.Path)
		}
		if len(f.MerkleRoot) != sha256.Size {
			return fmt.Errorf("%w: merkleRoot must be 32 bytes for %q", ErrManifest, f.Path)
		}
		if f.Size == 0 && !bytes.Equal(f.MerkleRoot, EmptyRoot[:]) {
			return fmt.Errorf("%w: empty file merkleRoot must be EMPTY_ROOT for %q", ErrManifest, f.Path)
		}
	}
	if m.Predecessor != nil && len(m.Predecessor) != sha256.Size {
		return fmt.Errorf("%w: predecessor must be 32 bytes", ErrManifest)
	}
	if m.HasMetadata {
		if !utf8.ValidString(m.Metadata) || len(m.Metadata) > MaxMetadataLen {
			return fmt.Errorf("%w: metadata invalid/too long", ErrManifest)
		}
	}
	return nil
}

func encodeManifest(m *Manifest) ([]byte, error) {
	files := make([]any, len(m.Files))
	for i, f := range m.Files {
		files[i] = map[string]any{
			"path": f.Path, "size": f.Size, "leafSize": uint64(merkle.LeafSize),
			"leafCount": f.LeafCount, "merkleRoot": f.MerkleRoot,
		}
	}
	obj := map[string]any{
		"version": uint64(1), "createdAt": m.CreatedAt, "files": files,
	}
	if m.Predecessor != nil {
		obj["predecessor"] = m.Predecessor
	}
	if m.HasMetadata {
		obj["metadata"] = m.Metadata
	}
	data, err := cbordet.Encode(obj)
	if err != nil {
		return nil, fmt.Errorf("%w: not encodable: %v", ErrManifest, err)
	}
	if len(data) > MaxManifestBytes {
		return nil, fmt.Errorf("%w: manifest exceeds size cap", ErrManifest)
	}
	return data, nil
}

// BuildManifest validates and encodes a manifest, returning the
// canonical bytes and artifactId.
func BuildManifest(m *Manifest) ([]byte, [32]byte, error) {
	if err := validateManifestFields(m); err != nil {
		return nil, [32]byte{}, err
	}
	data, err := encodeManifest(m)
	if err != nil {
		return nil, [32]byte{}, err
	}
	return data, sha256.Sum256(data), nil
}

// ParseManifest decodes and validates manifest bytes fail-closed,
// including the canonical re-encode equality check (one value, one
// byte form). It does not check the artifactId — callers compare
// SHA-256(data) themselves (AdmitManifest / store load do).
func ParseManifest(data []byte) (*Manifest, error) {
	if len(data) > MaxManifestBytes {
		return nil, fmt.Errorf("%w: manifest exceeds size cap", ErrManifest)
	}
	obj, err := cbordet.Decode(data)
	if err != nil {
		return nil, fmt.Errorf("%w: invalid CBOR: %v", ErrManifest, err)
	}
	top, ok := obj.(map[string]any)
	if !ok {
		return nil, fmt.Errorf("%w: not a schema v1 manifest", ErrManifest)
	}
	for k := range top {
		switch k {
		case "version", "createdAt", "files", "predecessor", "metadata":
		default:
			return nil, fmt.Errorf("%w: unknown top-level key %q", ErrManifest, k)
		}
	}
	if top["version"] != uint64(1) {
		return nil, fmt.Errorf("%w: not a schema v1 manifest", ErrManifest)
	}
	createdAt, ok := top["createdAt"].(uint64)
	if !ok {
		return nil, fmt.Errorf("%w: createdAt missing/invalid", ErrManifest)
	}
	rawFiles, ok := top["files"].([]any)
	if !ok {
		return nil, fmt.Errorf("%w: files missing/invalid", ErrManifest)
	}
	if len(rawFiles) > MaxFiles {
		return nil, fmt.Errorf("%w: too many files", ErrManifest)
	}
	m := &Manifest{CreatedAt: createdAt}
	if raw, present := top["predecessor"]; present {
		pred, ok := raw.([]byte)
		if !ok {
			return nil, fmt.Errorf("%w: predecessor invalid", ErrManifest)
		}
		m.Predecessor = pred
	}
	if raw, present := top["metadata"]; present {
		md, ok := raw.(string)
		if !ok {
			return nil, fmt.Errorf("%w: metadata invalid", ErrManifest)
		}
		m.Metadata, m.HasMetadata = md, true
	}
	for _, raw := range rawFiles {
		fm, ok := raw.(map[string]any)
		if !ok || len(fm) != 5 {
			return nil, fmt.Errorf("%w: file entry must be a 5-key map", ErrManifest)
		}
		path, ok1 := fm["path"].(string)
		size, ok2 := fm["size"].(uint64)
		leafSize, ok3 := fm["leafSize"].(uint64)
		leafCount, ok4 := fm["leafCount"].(uint64)
		root, ok5 := fm["merkleRoot"].([]byte)
		if !ok1 || !ok2 || !ok3 || !ok4 || !ok5 {
			return nil, fmt.Errorf("%w: file entry field type mismatch", ErrManifest)
		}
		if leafSize != merkle.LeafSize {
			return nil, fmt.Errorf("%w: leafSize must be %d", ErrManifest, merkle.LeafSize)
		}
		m.Files = append(m.Files, FileEntry{
			Path: path, Size: size, LeafCount: leafCount, MerkleRoot: root,
		})
	}
	if err := validateManifestFields(m); err != nil {
		return nil, err
	}
	rebuilt, err := encodeManifest(m)
	if err != nil {
		return nil, err
	}
	if !bytes.Equal(rebuilt, data) {
		return nil, fmt.Errorf("%w: non-canonical manifest encoding", ErrManifest)
	}
	return m, nil
}

// TotalSize sums file sizes (already cap-checked at parse/build).
func (m *Manifest) TotalSize() uint64 {
	var total uint64
	for _, f := range m.Files {
		total += f.Size
	}
	return total
}
