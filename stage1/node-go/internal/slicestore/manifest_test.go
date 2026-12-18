package slicestore

import (
	"bytes"
	"encoding/hex"
	"strings"
	"testing"

	"modelnet/node-go/internal/cbordet"
	"modelnet/node-go/internal/merkle"
)

// Cross-implementation vector from stage1/protocol/manifest.py:
// build_manifest([{a.txt, 3, 1, root_from_leaves([b"abc"])}],
// created_at=1700000000). Go must produce identical bytes/id.
func TestManifestPythonVector(t *testing.T) {
	root, _ := hex.DecodeString("609f6e36d2405585188d5cfd761f407c7cc46a7d3f314c88270469dde315fcd1")
	m := &Manifest{CreatedAt: 1700000000, Files: []FileEntry{{
		Path: "a.txt", Size: 3, LeafCount: 1, MerkleRoot: root,
	}}}
	data, id, err := BuildManifest(m)
	if err != nil {
		t.Fatal(err)
	}
	wantData, _ := hex.DecodeString("a36566696c657381a5647061746865612e7478746473697a6503686c65616653697a651a00040000696c656166436f756e74016a6d65726b6c65526f6f745820609f6e36d2405585188d5cfd761f407c7cc46a7d3f314c88270469dde315fcd16776657273696f6e01696372656174656441741a6553f100")
	if !bytes.Equal(data, wantData) {
		t.Fatalf("manifest bytes differ from Python:\n got %x\nwant %x", data, wantData)
	}
	if hex.EncodeToString(id[:]) != "3c0f38a2592ceab8712f3dc2867c30641de68226e8af93992c268720ddc64003" {
		t.Fatalf("artifactId %x", id)
	}
	parsed, err := ParseManifest(wantData)
	if err != nil {
		t.Fatal(err)
	}
	if parsed.Files[0].Path != "a.txt" || parsed.CreatedAt != 1700000000 {
		t.Fatalf("parsed: %+v", parsed)
	}
	// Root helper agrees with the vector root.
	if got := RootFromLeafHashes([][]byte{merkle.LeafHash([]byte("abc"))}); !bytes.Equal(got, root) {
		t.Fatalf("root %x want %x", got, root)
	}
}

// Merkle building vector from protocol/merkle.py: 5 leaves of
// bytes([i])*10, root + proof for index 3.
func TestMerkleBuildPythonVector(t *testing.T) {
	var hashes [][]byte
	for i := 0; i < 5; i++ {
		hashes = append(hashes, merkle.LeafHash(bytes.Repeat([]byte{byte(i)}, 10)))
	}
	if got := hex.EncodeToString(RootFromLeafHashes(hashes)); got !=
		"5dd3fcaba75ae17192d0715ca19a24978098f69ad400d4b0f49b368c309562c9" {
		t.Fatalf("root5 %s", got)
	}
	proof := GenerateProof(hashes, 3)
	want := []string{
		"f1ace2116793b7da2a6b32f741eff691d2ec968ac890104658a03f9146ceaf21",
		"8d39779908c1a36e732e4b7a86654dacea9a8370bd6eab8d1a87d5255ee64235",
		"8a7cc29c5c47badbf7a17a689890a06bf23733259e989bcf869e3ca0d5ec6bc2",
	}
	if len(proof) != len(want) {
		t.Fatalf("proof len %d", len(proof))
	}
	for i := range want {
		if hex.EncodeToString(proof[i]) != want[i] {
			t.Fatalf("proof[%d] %x want %s", i, proof[i], want[i])
		}
	}
	// Every generated proof verifies for tree sizes 1..17.
	for n := 1; n <= 17; n++ {
		hs := make([][]byte, n)
		leaves := make([][]byte, n)
		for i := range hs {
			leaves[i] = []byte{byte(i), byte(n)}
			hs[i] = merkle.LeafHash(leaves[i])
		}
		root := RootFromLeafHashes(hs)
		for i := range hs {
			if !merkle.VerifyProof(root, leaves[i], uint64(i),
				GenerateProof(hs, i), uint64(n)) {
				t.Fatalf("n=%d i=%d proof fails", n, i)
			}
		}
	}
}

func TestManifestValidationRejects(t *testing.T) {
	root := merkle.LeafHash([]byte("x"))
	good := func() *Manifest {
		return &Manifest{CreatedAt: 1, Files: []FileEntry{{
			Path: "a.txt", Size: 1, LeafCount: 1, MerkleRoot: root,
		}}}
	}
	cases := []struct {
		name   string
		mutate func(*Manifest)
	}{
		{"no files", func(m *Manifest) { m.Files = nil }},
		{"traversal", func(m *Manifest) { m.Files[0].Path = "../etc/passwd" }},
		{"absolute", func(m *Manifest) { m.Files[0].Path = "/etc/passwd" }},
		{"backslash", func(m *Manifest) { m.Files[0].Path = `a\b` }},
		{"colon ADS", func(m *Manifest) { m.Files[0].Path = "a:b" }},
		{"empty component", func(m *Manifest) { m.Files[0].Path = "a//b" }},
		{"dot component", func(m *Manifest) { m.Files[0].Path = "a/./b" }},
		{"trailing dot", func(m *Manifest) { m.Files[0].Path = "a." }},
		{"trailing space", func(m *Manifest) { m.Files[0].Path = "a " }},
		{"windows reserved", func(m *Manifest) { m.Files[0].Path = "CON.txt" }},
		{"windows reserved dir", func(m *Manifest) { m.Files[0].Path = "aux/b" }},
		{"control char", func(m *Manifest) { m.Files[0].Path = "a\x01b" }},
		{"path too long", func(m *Manifest) { m.Files[0].Path = strings.Repeat("a", 513) }},
		{"leafCount mismatch", func(m *Manifest) { m.Files[0].LeafCount = 2 }},
		{"size over cap", func(m *Manifest) {
			m.Files[0].Size = MaxFileSize + 1
			m.Files[0].LeafCount = (MaxFileSize + 1 + merkle.LeafSize - 1) / merkle.LeafSize
		}},
		{"root wrong len", func(m *Manifest) { m.Files[0].MerkleRoot = root[:31] }},
		{"empty file root", func(m *Manifest) {
			m.Files[0].Size, m.Files[0].LeafCount = 0, 0
		}},
		{"duplicate path", func(m *Manifest) {
			m.Files = append(m.Files, m.Files[0])
		}},
		{"case collision", func(m *Manifest) {
			dup := m.Files[0]
			dup.Path = "A.TXT"
			m.Files = append(m.Files, dup)
		}},
		{"nfc collision", func(m *Manifest) {
			m.Files[0].Path = "café" // NFC
			dup := m.Files[0]
			dup.Path = "café" // NFD
			m.Files = append(m.Files, dup)
		}},
		{"file under file", func(m *Manifest) {
			m.Files[0].Path = "a"
			dup := m.Files[0]
			dup.Path = "a/b"
			m.Files = append(m.Files, dup)
		}},
		{"dir collides file", func(m *Manifest) {
			m.Files[0].Path = "a/b"
			dup := m.Files[0]
			dup.Path = "A"
			m.Files = append(m.Files, dup)
		}},
		{"metadata too long", func(m *Manifest) {
			m.Metadata, m.HasMetadata = strings.Repeat("x", MaxMetadataLen+1), true
		}},
		{"predecessor wrong len", func(m *Manifest) { m.Predecessor = root[:16] }},
		{"too many files", func(m *Manifest) {
			for len(m.Files) <= MaxFiles {
				f := m.Files[0]
				f.Path = "f" + strings.Repeat("x", len(m.Files)%50) + string(rune(len(m.Files)))
				m.Files = append(m.Files, f)
			}
		}},
	}
	for _, tc := range cases {
		m := good()
		tc.mutate(m)
		if _, _, err := BuildManifest(m); err == nil {
			t.Errorf("%s: accepted", tc.name)
		}
	}
	if _, _, err := BuildManifest(good()); err != nil {
		t.Fatalf("good manifest rejected: %v", err)
	}
}

func TestParseManifestRejectsNonCanonicalAndExtraKeys(t *testing.T) {
	root := merkle.LeafHash([]byte("x"))
	file := map[string]any{
		"path": "a", "size": uint64(1), "leafSize": uint64(merkle.LeafSize),
		"leafCount": uint64(1), "merkleRoot": root,
	}
	// Extra top-level key.
	data, _ := cbordet.Encode(map[string]any{
		"version": uint64(1), "createdAt": uint64(1),
		"files": []any{file}, "evil": uint64(1),
	})
	if _, err := ParseManifest(data); err == nil {
		t.Fatal("extra top-level key accepted")
	}
	// Extra file key.
	file2 := map[string]any{}
	for k, v := range file {
		file2[k] = v
	}
	file2["evil"] = uint64(1)
	data, _ = cbordet.Encode(map[string]any{
		"version": uint64(1), "createdAt": uint64(1), "files": []any{file2},
	})
	if _, err := ParseManifest(data); err == nil {
		t.Fatal("extra file key accepted")
	}
	// Wrong leafSize.
	file3 := map[string]any{}
	for k, v := range file {
		file3[k] = v
	}
	file3["leafSize"] = uint64(1024)
	data, _ = cbordet.Encode(map[string]any{
		"version": uint64(1), "createdAt": uint64(1), "files": []any{file3},
	})
	if _, err := ParseManifest(data); err == nil {
		t.Fatal("wrong leafSize accepted")
	}
	// Garbage / oversize.
	if _, err := ParseManifest([]byte("garbage")); err == nil {
		t.Fatal("garbage accepted")
	}
	if _, err := ParseManifest(make([]byte, MaxManifestBytes+1)); err == nil {
		t.Fatal("oversize accepted")
	}
	// Trailing bytes.
	good, _, _ := BuildManifest(&Manifest{CreatedAt: 1, Files: []FileEntry{{
		Path: "a", Size: 1, LeafCount: 1, MerkleRoot: root,
	}}})
	if _, err := ParseManifest(append(good, 0x00)); err == nil {
		t.Fatal("trailing bytes accepted")
	}
}
