// Package slicestore is the persistent Go slice store: the
// transport store wiring for protocol 0.6 lane A. It implements
// transport.LeafSource / ManifestSource / HaveSource and
// transport.VerifiedStore + ManifestStore, mirroring the Python
// DiskSliceStore semantics (stage1/protocol/diskstore.py) including
// the on-disk layout, so a store directory written by one
// implementation loads in the other:
//
//	<dir>/<artifactIdHex>/manifest.cbor
//	<dir>/<artifactIdHex>/files/<fileIndex>/meta.json
//	<dir>/<artifactIdHex>/files/<fileIndex>/hashes.bin
//	<dir>/<artifactIdHex>/files/<fileIndex>/leaves/<leafIndex>.leaf|.proof
//	<dir>/<artifactIdHex>/quarantine/     corrupt files, never served
//	<dir>/quarantined-artifacts/          whole dirs that failed validation
//
// (Go adds one file Python does not write: have-seq, the persisted
// provider-statement sequence counter; Python load ignores unknown
// files inside an artifact dir.)
//
// Verify-before-store is enforced here as defense in depth, not
// just by transport.AdmitChunk: StoreVerifiedLeaf re-verifies the
// Merkle proof against the manifest root and the exact leaf length
// for its manifest position before any byte reaches disk, and
// StoreVerifiedManifest requires SHA-256(bytes) == artifactId plus
// full manifest validation. Restart re-validates everything
// fail-closed exactly like diskstore.py: manifest must hash to its
// directory name or the whole artifact is quarantined; a leaf is
// trusted only via its persisted proof re-verifying against the
// manifest root, or via a complete root-verified hash list;
// anything else is quarantined, never served.
//
// Local-FS hardening mirrors diskstore.py: 0700 dirs / 0600 files,
// symlinks below the store root are never followed for reads,
// writes, or quarantine destinations (the root itself is the
// operator's choice and may be a symlinked mount), atomic writes
// (O_EXCL tmp in same dir + fsync + rename + fsync dir), unique
// quarantine destinations that never overwrite earlier evidence,
// and an optional disk quota refused fail-closed before mutation.
//
// Differences from the Python store, deliberate:
//   - Leaves/proofs are read from disk on serve (and the proof is
//     re-verified on every serve) instead of held in RAM, so memory
//     is proportional to the held-leaf index, not held bytes. A leaf
//     corrupted after load is quarantined on first serve attempt.
//   - hashes.bin entries are appended (36 bytes) instead of the
//     whole list being rewritten per leaf (the Python O(n^2) ingest
//     cost at 11,778-leaf scale). Entry order in the file is
//     therefore arrival order, not sorted; both decoders accept any
//     order and reject duplicates. A crash mid-append leaves a
//     partial trailing entry: the hash list is quarantined on next
//     load and leaves still verify via their proofs.
//   - Held/hash-known indices are sparse bitmaps: memory follows
//     leaves actually held, never manifest-claimed leafCounts (a
//     1 MiB manifest can claim 4096 files x 2^22 leaves).
//
// Quota accounting (v0.6 audit M1): usage charges every inode
// under the root at inodeChargeBytes (one filesystem block) plus
// regular-file bytes — directories, meta.json, empty hashes.bin,
// leaves, proofs, quarantine, all of it. A 4096-file manifest
// therefore charges its full layout (~16 KiB/file) against the
// quota before anything is materialized, and admission also caps
// files per manifest (Options.MaxFilesPerManifest) so inode
// exhaustion is bounded even with quota unlimited.
//
// Honest limits: single-process use (no inter-process locking; two
// nodes must not share one store dir), quota accounting is cached
// after the load scan (external mutation recounted only at
// restart), no encryption at rest.
package slicestore

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/bits"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"

	"golang.org/x/sys/unix"

	"modelnet/node-go/internal/cbordet"
	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/merkle"
	"modelnet/node-go/internal/statement"
	"modelnet/node-go/internal/transport"
)

const (
	dirMode  = 0o700
	fileMode = 0o600

	hashEntryLen   = 4 + 32 // uint32 BE index || 32-byte hash
	maxProofHashes = 64
	maxProofBytes  = maxProofHashes*33 + 64
	maxMetaBytes   = 64 * 1024

	// DefaultMaxArtifacts bounds load-scan / admission work. The
	// disk quota bounds bytes; this bounds directory count.
	DefaultMaxArtifacts = 16384

	// inodeChargeBytes is charged against the quota for every
	// inode under the store root (directory, regular file,
	// symlink): layout metadata is not free (M1). One 4 KiB
	// filesystem block is the honest unit — a directory or empty
	// file costs at least that on ext4/xfs/btrfs.
	inodeChargeBytes = 4096

	// DefaultMaxFilesPerManifest caps files per admitted manifest
	// (format cap is MaxFiles=4096). Each file materializes two
	// directories + meta.json + hashes.bin at admission, so this
	// bounds inode/layout blowup from a single manifest even when
	// the byte quota is unlimited (M1). Existing on-disk artifacts
	// over the cap still load and serve; only new admission is
	// refused.
	DefaultMaxFilesPerManifest = 1024
)

var (
	ErrQuotaExceeded = errors.New("slicestore: disk quota exceeded")
	ErrUnknown       = errors.New("slicestore: unknown artifact")
	ErrInvalid       = errors.New("slicestore: invalid input")
)

// Compile-time interface checks: this package is the production
// implementation of the transport source/store interfaces.
var (
	_ transport.LeafSource     = (*Store)(nil)
	_ transport.ChunkSizer     = (*Store)(nil)
	_ transport.ManifestSource = (*Store)(nil)
	_ transport.HaveSource     = (*Store)(nil)
	_ transport.VerifiedStore  = (*Store)(nil)
	_ transport.ManifestStore  = (*Store)(nil)
)

type Options struct {
	// QuotaBytes caps total charged bytes under the store dir:
	// regular-file bytes plus inodeChargeBytes per inode
	// (directories and metadata files included, quarantine
	// included, transient tmp excluded). 0 = unlimited; negative
	// is an error. Existing data over quota still loads and
	// serves; only growth is refused.
	QuotaBytes int64
	// MaxArtifacts bounds admitted artifacts; <=0 selects
	// DefaultMaxArtifacts.
	MaxArtifacts int
	// MaxFilesPerManifest caps files in a newly admitted manifest;
	// 0 selects DefaultMaxFilesPerManifest, values above the
	// format cap MaxFiles clamp to it, negative is an error.
	MaxFilesPerManifest int
}

// LoadReport counts what the restart scan admitted, dropped, and
// quarantined (mirrors diskstore.py load_report).
type LoadReport struct {
	Manifests         int
	ManifestsDropped  int
	Files             int
	FilesDropped      int
	LeavesLoaded      int
	LeavesQuarantined int
	HashesDropped     int
	TmpCleaned        int
	MetaRecovered     int
	SymlinksRefused   int
	ArtifactsSkipped  int // over MaxArtifacts; left on disk unserved
}

type sparseBits map[uint64]uint64 // chunk (index/64) -> 64 bits

func (b sparseBits) has(i uint64) bool { return b[i/64]>>(i%64)&1 == 1 }
func (b sparseBits) set(i uint64)      { b[i/64] |= 1 << (i % 64) }
func (b sparseBits) clear(i uint64) {
	if v := b[i/64] &^ (1 << (i % 64)); v == 0 {
		delete(b, i/64)
	} else {
		b[i/64] = v
	}
}

// ranges coalesces set bits into [lo,hi) ranges, sorted.
func (b sparseBits) ranges() [][2]uint64 {
	chunks := make([]uint64, 0, len(b))
	for c := range b {
		chunks = append(chunks, c)
	}
	sort.Slice(chunks, func(i, j int) bool { return chunks[i] < chunks[j] })
	var out [][2]uint64
	for _, c := range chunks {
		bits := b[c]
		for bits != 0 {
			lo := uint64(0)
			for bits>>lo&1 == 0 {
				lo++
			}
			hi := lo
			for hi < 64 && bits>>hi&1 == 1 {
				hi++
			}
			start, end := c*64+lo, c*64+hi
			if n := len(out); n > 0 && out[n-1][1] == start {
				out[n-1][1] = end
			} else {
				out = append(out, [2]uint64{start, end})
			}
			bits &^= (uint64(1)<<(hi-lo) - 1) << lo
			if hi == 64 {
				break
			}
		}
	}
	return out
}

type fileState struct {
	held      sparseBits
	hashKnown sparseBits
	heldCount uint64
	// gen increments on every committed leaf store/repair and on
	// quarantine in this file. Serve/announce paths snapshot it
	// before reading disk outside the lock and refuse to
	// quarantine/drop based on stale reads if it changed (M2:
	// a concurrent repair must not be quarantined by a serve
	// that read the pre-repair corrupt bytes).
	gen uint64
	// memProofs holds proofs generated at load from a complete
	// hash list whose persist-back failed (quota/symlink fence);
	// the leaf stays servable from RAM until restart.
	memProofs map[uint64][][]byte
}

type artifact struct {
	id            [32]byte
	manifestBytes []byte
	manifest      *Manifest
	files         []*fileState
	seq           uint64 // last provider-statement seq issued (persisted)
	haveCache     []byte
	haveCacheKey  string
	haveExpires   int64
	// haveVerifiedAt is when claimed leaves were last re-verified
	// on disk before signing (M4); zero = never.
	haveVerifiedAt int64 // unix nano
	// haveFlight coalesces concurrent stale verify-on-announce
	// passes for this artifact (re-audit F2); guarded by Store.mu.
	haveFlight *haveCall
}

type Store struct {
	mu                  sync.RWMutex
	dir                 string
	quota               int64
	maxArtifacts        int
	maxFilesPerManifest int
	artifacts           map[[32]byte]*artifact
	usage               int64
	report              LoadReport

	haveID     *identity.Identity
	haveAddrs  func() []string
	havePayout []byte
}

// Open creates (0700) or loads the store at dir, re-validating
// everything on disk fail-closed (see package doc).
func Open(dir string, opts Options) (*Store, error) {
	if opts.QuotaBytes < 0 {
		return nil, fmt.Errorf("%w: quota must be >= 0", ErrInvalid)
	}
	if dir == "" {
		return nil, fmt.Errorf("%w: store dir must not be empty", ErrInvalid)
	}
	maxArtifacts := opts.MaxArtifacts
	if maxArtifacts <= 0 {
		maxArtifacts = DefaultMaxArtifacts
	}
	if opts.MaxFilesPerManifest < 0 {
		return nil, fmt.Errorf("%w: max files per manifest must be >= 0", ErrInvalid)
	}
	maxFilesPerManifest := opts.MaxFilesPerManifest
	if maxFilesPerManifest == 0 {
		maxFilesPerManifest = DefaultMaxFilesPerManifest
	}
	if maxFilesPerManifest > MaxFiles {
		maxFilesPerManifest = MaxFiles
	}
	if st, err := os.Lstat(dir); err == nil {
		// Root itself is the operator's choice (may be a symlinked
		// mount); everything below it is fenced. It must resolve to
		// a directory.
		if rst, err := os.Stat(dir); err != nil || !rst.IsDir() {
			return nil, fmt.Errorf("slicestore: store dir %s is not a directory", dir)
		}
		_ = st
	} else if !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	if err := os.MkdirAll(dir, dirMode); err != nil {
		return nil, err
	}
	if !isSymlink(dir) {
		_ = os.Chmod(dir, dirMode)
	}
	s := &Store{
		dir: dir, quota: opts.QuotaBytes, maxArtifacts: maxArtifacts,
		maxFilesPerManifest: maxFilesPerManifest,
		artifacts:           map[[32]byte]*artifact{},
	}
	// Count before the scan so load-time rewrites (meta recovery,
	// proof regeneration) are quota-checked too; recount after.
	s.usage = s.countUsage()
	if err := s.scan(); err != nil {
		return nil, err
	}
	s.usage = s.countUsage()
	return s, nil
}

func (s *Store) Dir() string { return s.dir }

func (s *Store) UsageBytes() int64 {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.usage
}

func (s *Store) QuotaBytes() int64 { return s.quota }

func (s *Store) LoadReport() LoadReport {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.report
}

// ArtifactIDs returns admitted artifactIds, sorted by hex.
func (s *Store) ArtifactIDs() [][32]byte {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([][32]byte, 0, len(s.artifacts))
	for id := range s.artifacts {
		out = append(out, id)
	}
	sort.Slice(out, func(i, j int) bool {
		return hex.EncodeToString(out[i][:]) < hex.EncodeToString(out[j][:])
	})
	return out
}

func (s *Store) HasArtifact(id []byte) bool {
	if len(id) != 32 {
		return false
	}
	s.mu.RLock()
	defer s.mu.RUnlock()
	_, ok := s.artifacts[[32]byte(id)]
	return ok
}

// ParsedManifest returns a copy of the validated manifest for an
// artifact (callers cannot mutate store internals through it).
func (s *Store) ParsedManifest(id []byte) (*Manifest, bool) {
	if len(id) != 32 {
		return nil, false
	}
	s.mu.RLock()
	defer s.mu.RUnlock()
	a, ok := s.artifacts[[32]byte(id)]
	if !ok {
		return nil, false
	}
	m := *a.manifest
	m.Files = append([]FileEntry(nil), a.manifest.Files...)
	for i := range m.Files {
		m.Files[i].MerkleRoot = append([]byte(nil), m.Files[i].MerkleRoot...)
	}
	m.Predecessor = append([]byte(nil), a.manifest.Predecessor...)
	return &m, true
}

// HeldCounts returns (held leaves, total leaves) across all files.
func (s *Store) HeldCounts(id []byte) (uint64, uint64, bool) {
	if len(id) != 32 {
		return 0, 0, false
	}
	s.mu.RLock()
	defer s.mu.RUnlock()
	a, ok := s.artifacts[[32]byte(id)]
	if !ok {
		return 0, 0, false
	}
	var held, total uint64
	for i, f := range a.files {
		held += f.heldCount
		total += a.manifest.Files[i].LeafCount
	}
	return held, total, true
}

// IsComplete reports whether every leaf of every file is held
// (vacuously true for an all-empty-files artifact).
func (s *Store) IsComplete(id []byte) bool {
	held, total, ok := s.HeldCounts(id)
	return ok && held == total
}

// HeldRanges returns coalesced held ranges across files, sorted by
// (file, lo). This is what a provider statement may honestly claim.
func (s *Store) HeldRanges(id []byte) []statement.Range {
	if len(id) != 32 {
		return nil
	}
	s.mu.RLock()
	defer s.mu.RUnlock()
	a, ok := s.artifacts[[32]byte(id)]
	if !ok {
		return nil
	}
	return heldRangesLocked(a)
}

// HeldLeaf reports the held-bitmap state for one leaf without
// touching disk (fetch resume, L4: no full leaf read per held
// leaf). It is an index claim, not a verification: serve and
// have-announce paths re-verify bytes before relying on it.
func (s *Store) HeldLeaf(id []byte, fileIndex, leafIndex uint64) bool {
	if len(id) != 32 {
		return false
	}
	s.mu.RLock()
	defer s.mu.RUnlock()
	a, ok := s.artifacts[[32]byte(id)]
	if !ok || fileIndex >= uint64(len(a.files)) {
		return false
	}
	return a.files[fileIndex].held.has(leafIndex)
}

func heldRangesLocked(a *artifact) []statement.Range {
	var out []statement.Range
	for fi, f := range a.files {
		for _, r := range f.held.ranges() {
			out = append(out, statement.Range{File: uint64(fi), Lo: r[0], Hi: r[1]})
		}
	}
	return out
}

func (s *Store) artifactDir(id [32]byte) string {
	return filepath.Join(s.dir, hex.EncodeToString(id[:]))
}

func fileDir(artifactDir string, fileIndex uint64) string {
	return filepath.Join(artifactDir, "files", strconv.FormatUint(fileIndex, 10))
}

// --- filesystem fences (mirror diskstore.py) ---

func lexists(path string) bool {
	_, err := os.Lstat(path)
	return err == nil
}

func isSymlink(path string) bool {
	st, err := os.Lstat(path)
	return err == nil && st.Mode()&os.ModeSymlink != 0
}

// checkComponents refuses if any component of path below the store
// root is a symlink. Path traversal via artifactId is impossible by
// construction (ids are 32 raw bytes rendered as hex), and this
// fence covers the local-FS symlink attack on top of it.
func (s *Store) checkComponents(path string) error {
	rel, err := filepath.Rel(s.dir, path)
	if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
		return fmt.Errorf("slicestore: path escapes store dir: %s", path)
	}
	cur := s.dir
	for _, part := range strings.Split(rel, string(filepath.Separator)) {
		if part == "." || part == "" {
			continue
		}
		cur = filepath.Join(cur, part)
		if isSymlink(cur) {
			s.report.SymlinksRefused++
			return fmt.Errorf("slicestore: refusing symlink component: %s", cur)
		}
	}
	return nil
}

// ensureDir creates path (and parents below the root) as 0700 dirs,
// refusing symlinked or non-directory components.
func (s *Store) ensureDir(path string) error {
	if err := s.checkComponents(path); err != nil {
		return err
	}
	rel, _ := filepath.Rel(s.dir, path)
	cur := s.dir
	for _, part := range strings.Split(rel, string(filepath.Separator)) {
		if part == "." || part == "" {
			continue
		}
		cur = filepath.Join(cur, part)
		if lexists(cur) {
			st, err := os.Lstat(cur)
			if err != nil {
				return err
			}
			if st.Mode()&os.ModeSymlink != 0 || !st.IsDir() {
				return fmt.Errorf("slicestore: refusing non-directory component: %s", cur)
			}
		} else if err := os.Mkdir(cur, dirMode); err != nil {
			return err
		} else {
			s.usage += inodeChargeBytes // layout is quota-charged (M1)
		}
		_ = os.Chmod(cur, dirMode)
	}
	return nil
}

// writeDelta is the quota delta of writing newLen bytes to path:
// byte growth plus the inode charge if the file does not exist
// yet (M1: metadata files are not free).
func writeDelta(path string, newLen int64) int64 {
	st, err := os.Lstat(path)
	if err != nil {
		return newLen + inodeChargeBytes
	}
	if st.Mode().IsRegular() {
		return newLen - st.Size()
	}
	return newLen
}

// dirCreationCharge is the quota delta of the directories in dirs
// that do not exist yet (each will be an inode when materialized).
func dirCreationCharge(dirs ...string) int64 {
	var charge int64
	seen := map[string]bool{}
	for _, d := range dirs {
		if seen[d] {
			continue
		}
		seen[d] = true
		if !lexists(d) {
			charge += inodeChargeBytes
		}
	}
	return charge
}

// missingDirCharge is the quota delta of creating dir and any
// not-yet-existing ancestor components below the store root: each
// missing component will be a new directory inode (re-audit F6).
func (s *Store) missingDirCharge(dir string) int64 {
	rel, err := filepath.Rel(s.dir, dir)
	if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
		return 0
	}
	var charge int64
	cur := s.dir
	for _, part := range strings.Split(rel, string(filepath.Separator)) {
		if part == "." || part == "" {
			continue
		}
		cur = filepath.Join(cur, part)
		if !lexists(cur) {
			charge += inodeChargeBytes
		}
	}
	return charge
}

// layoutDirs lists every directory an artifact layout materializes.
func layoutDirs(adir string, files int) []string {
	dirs := []string{adir, filepath.Join(adir, "files")}
	for fi := 0; fi < files; fi++ {
		fdir := fileDir(adir, uint64(fi))
		dirs = append(dirs, fdir, filepath.Join(fdir, "leaves"))
	}
	return dirs
}

func (s *Store) quotaAllows(delta int64) bool {
	return s.quota == 0 || s.usage+delta <= s.quota
}

func fsyncDir(path string) error {
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_CLOEXEC, 0)
	if err != nil {
		return err
	}
	f := os.NewFile(uintptr(fd), path)
	defer f.Close()
	return f.Sync()
}

// atomicWriteFile writes data to path via O_EXCL tmp in the same
// directory + fsync + rename + fsync dir. A symlinked target or
// parent is refused outright; a pre-planted tmp symlink is never
// followed (random name, O_EXCL|O_NOFOLLOW).
func atomicWriteFile(path string, data []byte) error {
	parent := filepath.Dir(path)
	if isSymlink(parent) {
		return fmt.Errorf("slicestore: refusing write through symlink dir: %s", parent)
	}
	if st, err := os.Lstat(parent); err != nil || !st.IsDir() {
		return fmt.Errorf("slicestore: refusing write through non-directory: %s", parent)
	}
	if isSymlink(path) {
		return fmt.Errorf("slicestore: refusing write through symlink: %s", path)
	}
	if st, err := os.Lstat(path); err == nil && !st.Mode().IsRegular() {
		return fmt.Errorf("slicestore: refusing write over non-regular file: %s", path)
	}
	var tmp *os.File
	var tmpPath string
	for attempt := 0; attempt < 64; attempt++ {
		var suffix [8]byte
		if _, err := rand.Read(suffix[:]); err != nil {
			return err
		}
		tmpPath = filepath.Join(parent,
			fmt.Sprintf(".%s.%x.tmp", filepath.Base(path), suffix))
		fd, err := unix.Open(tmpPath,
			unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_CLOEXEC,
			fileMode)
		if errors.Is(err, os.ErrExist) {
			continue
		}
		if err != nil {
			return err
		}
		tmp = os.NewFile(uintptr(fd), tmpPath)
		break
	}
	if tmp == nil {
		return fmt.Errorf("slicestore: could not allocate unique tmp file in %s", parent)
	}
	ok := false
	defer func() {
		tmp.Close()
		if !ok {
			os.Remove(tmpPath)
		}
	}()
	if err := tmp.Chmod(fileMode); err != nil { // defeat umask
		return err
	}
	if _, err := tmp.Write(data); err != nil {
		return err
	}
	if err := tmp.Sync(); err != nil {
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if isSymlink(path) { // swapped in meanwhile: never clobber a link
		return fmt.Errorf("slicestore: refusing write through symlink: %s", path)
	}
	// unix.Rename, not os.Rename: the latter refuses to replace an
	// existing destination on this toolchain (EEXIST), which would
	// break atomic replace and dir quarantine onto a reserved
	// empty dir. rename(2) replace semantics are what diskstore.py
	// os.replace relies on; symlink targets are refused above.
	if err := unix.Rename(tmpPath, path); err != nil {
		return err
	}
	ok = true
	return fsyncDir(parent)
}

// atomicWrite is the quota-accounted, root-fenced atomicWriteFile.
func (s *Store) atomicWrite(path string, data []byte) error {
	if err := s.checkComponents(filepath.Dir(path)); err != nil {
		return err
	}
	delta := writeDelta(path, int64(len(data)))
	if err := atomicWriteFile(path, data); err != nil {
		// A failed write may still have replaced the target (e.g.
		// dir fsync failure): recount rather than guess.
		s.usage = s.countUsage()
		return err
	}
	s.usage += delta
	return nil
}

// readRegular reads a regular file, refusing symlinks and oversize
// files, with type/size checked on the open descriptor. O_NONBLOCK
// keeps a planted FIFO from blocking open(2) before the type check
// (re-audit F6); regular-file reads are unaffected by the flag.
func readRegular(path string, maxBytes int64) ([]byte, error) {
	st, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	if st.Mode()&os.ModeSymlink != 0 || !st.Mode().IsRegular() {
		return nil, fmt.Errorf("slicestore: not a regular file (symlink refused): %s", path)
	}
	if st.Size() > maxBytes {
		return nil, fmt.Errorf("slicestore: file too large: %s (%d > %d)", path, st.Size(), maxBytes)
	}
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_CLOEXEC|unix.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	f := os.NewFile(uintptr(fd), path)
	defer f.Close()
	fst, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if !fst.Mode().IsRegular() || fst.Size() > maxBytes {
		return nil, fmt.Errorf("slicestore: file changed/too large: %s", path)
	}
	data, err := io.ReadAll(io.LimitReader(f, maxBytes+1))
	if err != nil {
		return nil, err
	}
	if int64(len(data)) > maxBytes {
		return nil, fmt.Errorf("slicestore: file too large: %s", path)
	}
	return data, nil
}

func (s *Store) countUsage() int64 {
	var total int64
	stack := []string{s.dir}
	for len(stack) > 0 {
		cur := stack[len(stack)-1]
		stack = stack[:len(stack)-1]
		entries, err := os.ReadDir(cur)
		if err != nil {
			continue
		}
		for _, e := range entries {
			st, err := e.Info() // DirEntry.Info is Lstat: links not followed
			if err != nil {
				continue
			}
			// Every inode charges a block; regular files also
			// charge their bytes (M1: dirs/metadata count).
			total += inodeChargeBytes
			switch {
			case st.IsDir():
				stack = append(stack, filepath.Join(cur, e.Name()))
			case st.Mode().IsRegular():
				total += st.Size()
			}
		}
	}
	return total
}

// --- dirfd component walk (M2) ---
//
// Serve and quarantine paths must never follow a symlinked
// directory component below the store root: a swapped-in symlink
// would otherwise let Leaf() read (and quarantine move!) files
// outside the store. Path-based lstat checks leave a TOCTOU gap
// between check and use, so these paths walk component by
// component with openat(O_NOFOLLOW|O_DIRECTORY) and operate
// relative to the resulting dirfd. The root itself is the
// operator's choice and may be a symlinked mount; everything
// below it is fenced.

// openDirFD opens path (the store root or a directory below it)
// walking each component below the root with O_NOFOLLOW. It
// refuses paths outside the root and any symlinked/non-directory
// component.
func (s *Store) openDirFD(path string) (*os.File, error) {
	rel, err := filepath.Rel(s.dir, path)
	if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
		return nil, fmt.Errorf("slicestore: path escapes store dir: %s", path)
	}
	fd, err := unix.Open(s.dir, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	cur := os.NewFile(uintptr(fd), s.dir)
	if rel == "." {
		return cur, nil
	}
	for _, part := range strings.Split(rel, string(filepath.Separator)) {
		if part == "" || part == "." {
			continue
		}
		nfd, err := unix.Openat(int(cur.Fd()), part,
			unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
		cur.Close()
		if err != nil {
			return nil, fmt.Errorf("slicestore: refusing directory component %q under %s: %w", part, path, err)
		}
		cur = os.NewFile(uintptr(nfd), path)
	}
	return cur, nil
}

// readStoreFile reads name (a base name) inside dirPath via the
// dirfd walk: no symlinked component is followed, the final file
// is opened O_NOFOLLOW, and type/size are checked on the open
// descriptor. This is the serve-path read (M2). O_NONBLOCK makes a
// planted FIFO return immediately for the regular-file check
// instead of hanging serve/have and leaking in-flight slots
// (re-audit F6); regular files ignore the flag.
func (s *Store) readStoreFile(dirPath, name string, maxBytes int64) ([]byte, error) {
	if name == "" || strings.ContainsRune(name, filepath.Separator) {
		return nil, fmt.Errorf("slicestore: bad store file name %q", name)
	}
	dirFD, err := s.openDirFD(dirPath)
	if err != nil {
		return nil, err
	}
	defer dirFD.Close()
	fd, err := unix.Openat(int(dirFD.Fd()), name,
		unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_CLOEXEC|unix.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	f := os.NewFile(uintptr(fd), filepath.Join(dirPath, name))
	defer f.Close()
	fst, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if !fst.Mode().IsRegular() || fst.Size() > maxBytes {
		return nil, fmt.Errorf("slicestore: not a regular file or too large: %s/%s", dirPath, name)
	}
	data, err := io.ReadAll(io.LimitReader(f, maxBytes+1))
	if err != nil {
		return nil, err
	}
	if int64(len(data)) > maxBytes {
		return nil, fmt.Errorf("slicestore: file too large: %s/%s", dirPath, name)
	}
	return data, nil
}

// reserveQuarantineDest reserves a unique destination (name,
// name.1, ...) inside qFD by creating it; earlier evidence is
// never overwritten. Creation is dirfd-relative (M2).
func reserveQuarantineDest(qFD *os.File, name string, isDir bool) (string, bool) {
	for n := 0; n < 100000; n++ {
		destName := name
		if n > 0 {
			destName = fmt.Sprintf("%s.%d", name, n)
		}
		if isDir {
			err := unix.Mkdirat(int(qFD.Fd()), destName, dirMode)
			if err == nil {
				return destName, true
			}
			if !errors.Is(err, os.ErrExist) {
				return "", false
			}
			continue
		}
		fd, err := unix.Openat(int(qFD.Fd()), destName,
			unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_CLOEXEC,
			fileMode)
		if err == nil {
			unix.Close(fd)
			return destName, true
		}
		if !errors.Is(err, os.ErrExist) {
			return "", false
		}
	}
	return "", false
}

// quarantineInto moves path into qdir under a unique name. Never
// follows a symlinked component, never moves anything outside
// the store root, never overwrites or deletes earlier evidence:
// the source parent and quarantine dir are opened via the dirfd
// walk and the move is renameat between those dirfds (M2), so a
// symlinked intermediate directory cannot redirect the move to
// an external file. If the move cannot happen the item stays
// where it is (unserved) and false is returned. Moving a symlink
// itself is fine — renameat moves the link, not its target.
func (s *Store) quarantineInto(path, qdir string) bool {
	parent, base := filepath.Dir(path), filepath.Base(path)
	if base == "." || base == string(filepath.Separator) {
		return false
	}
	parentFD, err := s.openDirFD(parent)
	if err != nil {
		return false // outside root or symlinked component: never move
	}
	defer parentFD.Close()
	var st unix.Stat_t
	if err := unix.Fstatat(int(parentFD.Fd()), base, &st, unix.AT_SYMLINK_NOFOLLOW); err != nil {
		return false
	}
	isDir := st.Mode&unix.S_IFMT == unix.S_IFDIR
	// Only quarantine directory creation can grow usage: the
	// reservation inode created inside qdir is net-zero after
	// renameat replaces it with the moved item (re-audit F6).
	// Refuse rather than create dirs over quota; the item stays in
	// place unserved and evidence is preserved.
	if !s.quotaAllows(s.missingDirCharge(qdir)) {
		return false
	}
	if err := s.ensureDir(qdir); err != nil {
		return false
	}
	qFD, err := s.openDirFD(qdir)
	if err != nil {
		return false
	}
	defer qFD.Close()
	destName, ok := reserveQuarantineDest(qFD, base, isDir)
	if !ok {
		return false
	}
	if err := unix.Renameat(int(parentFD.Fd()), base, int(qFD.Fd()), destName); err != nil {
		// Remove only our own empty reservation; evidence stays put.
		flags := 0
		if isDir {
			flags = unix.AT_REMOVEDIR
		}
		_ = unix.Unlinkat(int(qFD.Fd()), destName, flags)
		return false
	}
	_ = qFD.Sync()
	_ = parentFD.Sync()
	return true
}

func (s *Store) quarantine(path, artifactDir string) bool {
	return s.quarantineInto(path, filepath.Join(artifactDir, "quarantine"))
}

// --- encoding helpers (hash list, proof, meta) ---

func encodeHashes(entries map[uint64][]byte) []byte {
	idxs := make([]uint64, 0, len(entries))
	for i := range entries {
		idxs = append(idxs, i)
	}
	sort.Slice(idxs, func(i, j int) bool { return idxs[i] < idxs[j] })
	out := make([]byte, 0, len(entries)*hashEntryLen)
	for _, idx := range idxs {
		out = binary.BigEndian.AppendUint32(out, uint32(idx))
		out = append(out, entries[idx]...)
	}
	return out
}

func decodeHashes(data []byte) (map[uint64][]byte, error) {
	if len(data)%hashEntryLen != 0 {
		return nil, errors.New("hash list length not a multiple of entry size")
	}
	entries := map[uint64][]byte{}
	for off := 0; off < len(data); off += hashEntryLen {
		idx := uint64(binary.BigEndian.Uint32(data[off:]))
		if _, dup := entries[idx]; dup {
			return nil, errors.New("duplicate hash index")
		}
		entries[idx] = append([]byte(nil), data[off+4:off+hashEntryLen]...)
	}
	return entries, nil
}

func encodeProof(proof [][]byte) ([]byte, error) {
	inner := make([]any, len(proof))
	for i, h := range proof {
		inner[i] = h
	}
	return cbordet.Encode(inner)
}

func decodeProof(data []byte) ([][]byte, error) {
	obj, err := cbordet.Decode(data)
	if err != nil {
		return nil, err
	}
	arr, ok := obj.([]any)
	if !ok {
		return nil, errors.New("proof is not a list")
	}
	if len(arr) > maxProofHashes {
		return nil, errors.New("proof too long")
	}
	proof := make([][]byte, len(arr))
	for i, raw := range arr {
		h, ok := raw.([]byte)
		if !ok || len(h) != sha256.Size {
			return nil, errors.New("proof entries must be 32-byte hashes")
		}
		proof[i] = h
	}
	return proof, nil
}

func validProofShape(proof [][]byte) bool {
	if len(proof) > maxProofHashes {
		return false
	}
	for _, h := range proof {
		if len(h) != sha256.Size {
			return false
		}
	}
	return true
}

type metaJSON struct {
	LeafCount  uint64 `json:"leafCount"`
	MerkleRoot string `json:"merkleRoot"`
}

func metaBytes(leafCount uint64, root []byte) []byte {
	data, _ := json.Marshal(metaJSON{leafCount, hex.EncodeToString(root)})
	return data
}

// --- load path (restart re-verification, fail-closed) ---

func (s *Store) cleanTmpTree(root string) {
	stack := []string{root}
	for len(stack) > 0 {
		cur := stack[len(stack)-1]
		stack = stack[:len(stack)-1]
		entries, err := os.ReadDir(cur)
		if err != nil {
			continue
		}
		for _, e := range entries {
			st, err := e.Info()
			if err != nil {
				continue
			}
			if st.IsDir() {
				stack = append(stack, filepath.Join(cur, e.Name()))
			} else if strings.HasSuffix(e.Name(), ".tmp") {
				if os.Remove(filepath.Join(cur, e.Name())) == nil {
					s.report.TmpCleaned++
				}
			}
		}
	}
}

func (s *Store) tightenTree(root string) {
	stack := []string{root}
	for len(stack) > 0 {
		cur := stack[len(stack)-1]
		stack = stack[:len(stack)-1]
		_ = os.Chmod(cur, dirMode)
		entries, err := os.ReadDir(cur)
		if err != nil {
			continue
		}
		for _, e := range entries {
			st, err := e.Info()
			if err != nil {
				continue
			}
			switch {
			case st.IsDir():
				stack = append(stack, filepath.Join(cur, e.Name()))
			case st.Mode().IsRegular():
				_ = os.Chmod(filepath.Join(cur, e.Name()), fileMode)
			}
		}
	}
}

func validArtifactHex(name string) bool {
	if len(name) != 64 {
		return false
	}
	for _, c := range name {
		if !(c >= '0' && c <= '9' || c >= 'a' && c <= 'f') {
			return false
		}
	}
	return true
}

func (s *Store) scan() error {
	entries, err := os.ReadDir(s.dir)
	if err != nil {
		return err
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i].Name() < entries[j].Name() })
	for _, e := range entries {
		path := filepath.Join(s.dir, e.Name())
		st, err := e.Info()
		if err != nil {
			continue
		}
		if strings.HasSuffix(e.Name(), ".tmp") && !st.IsDir() {
			if os.Remove(path) == nil {
				s.report.TmpCleaned++
			}
			continue
		}
		if !validArtifactHex(e.Name()) {
			continue // foreign entries are left alone
		}
		if st.Mode()&os.ModeSymlink != 0 {
			// Never follow a symlinked artifact dir into service.
			s.report.SymlinksRefused++
			s.report.ManifestsDropped++
			continue
		}
		if !st.IsDir() {
			continue
		}
		if len(s.artifacts) >= s.maxArtifacts {
			s.report.ArtifactsSkipped++
			continue
		}
		s.loadArtifact(path)
	}
	return nil
}

func (s *Store) loadArtifact(adir string) {
	aidHex := filepath.Base(adir)
	s.cleanTmpTree(adir)
	s.tightenTree(adir)
	mpath := filepath.Join(adir, "manifest.cbor")
	mbytes, err := readRegular(mpath, MaxManifestBytes)
	var m *Manifest
	if err == nil {
		m, err = ParseManifest(mbytes)
	}
	if err == nil && hex.EncodeToString(func() []byte { h := sha256.Sum256(mbytes); return h[:] }()) != aidHex {
		err = fmt.Errorf("%w: artifactId does not match directory name", ErrManifest)
	}
	if err != nil {
		// Fail-closed: whole artifact directory is untrustworthy as
		// named. Quarantine under a unique name; a failed move
		// leaves the dir in place unserved.
		if isSymlink(mpath) {
			s.report.SymlinksRefused++
		}
		s.report.ManifestsDropped++
		s.quarantineInto(adir, filepath.Join(s.dir, "quarantined-artifacts"))
		return
	}
	idBytes, _ := hex.DecodeString(aidHex)
	a := &artifact{
		id: [32]byte(idBytes), manifestBytes: mbytes, manifest: m,
		seq: s.loadSeq(adir),
	}
	for range m.Files {
		a.files = append(a.files, &fileState{
			held: sparseBits{}, hashKnown: sparseBits{},
		})
	}
	for fi, f := range m.Files {
		s.loadFile(a, adir, uint64(fi), f)
	}
	s.artifacts[a.id] = a
	s.report.Manifests++
}

func (s *Store) loadSeq(adir string) uint64 {
	data, err := readRegular(filepath.Join(adir, "have-seq"), 8)
	if err != nil || len(data) != 8 {
		return 0
	}
	return binary.BigEndian.Uint64(data)
}

// recoverMeta: meta.json is redundant with the manifest — quarantine
// a corrupt/mismatched/symlinked meta and rewrite it from the
// manifest. Best-effort; verified leaves are never dropped over it.
func (s *Store) recoverMeta(a *artifact, adir, fdir string, f FileEntry) {
	metaPath := filepath.Join(fdir, "meta.json")
	ok := false
	if lexists(metaPath) && !isSymlink(metaPath) {
		if data, err := readRegular(metaPath, maxMetaBytes); err == nil {
			var meta metaJSON
			if json.Unmarshal(data, &meta) == nil &&
				meta.LeafCount == f.LeafCount &&
				meta.MerkleRoot == hex.EncodeToString(f.MerkleRoot) {
				ok = true
			}
		}
	}
	if ok {
		return
	}
	s.report.MetaRecovered++
	if isSymlink(metaPath) {
		s.report.SymlinksRefused++
	}
	if lexists(metaPath) {
		if !s.quarantine(metaPath, adir) {
			return // evidence stays; serve from the manifest
		}
	}
	data := metaBytes(f.LeafCount, f.MerkleRoot)
	if !s.quotaAllows(writeDelta(metaPath, int64(len(data)))) {
		return
	}
	_ = s.atomicWrite(metaPath, data)
}

func (s *Store) loadFile(a *artifact, adir string, fileIndex uint64, f FileEntry) {
	s.report.Files++
	fs := a.files[fileIndex]
	fdir := fileDir(adir, fileIndex)
	for _, component := range []string{filepath.Join(adir, "files"), fdir} {
		if isSymlink(component) {
			s.report.SymlinksRefused++
			s.report.FilesDropped++
			return
		}
	}
	if !lexists(fdir) {
		// Nothing held yet; materialize the layout so later stores
		// work — but only within quota (M1: a restart must not
		// materialize a 4096-file layout the quota would refuse).
		// Over quota the manifest still admits and serves; layout
		// creation is deferred to a store that fits.
		charge := dirCreationCharge(filepath.Join(adir, "files"), fdir,
			filepath.Join(fdir, "leaves")) +
			writeDelta(filepath.Join(fdir, "meta.json"),
				int64(len(metaBytes(f.LeafCount, f.MerkleRoot)))) +
			writeDelta(filepath.Join(fdir, "hashes.bin"), 0)
		if s.quotaAllows(charge) {
			if err := s.ensureDir(filepath.Join(fdir, "leaves")); err == nil {
				s.recoverMeta(a, adir, fdir, f)
				if !lexists(filepath.Join(fdir, "hashes.bin")) {
					_ = s.atomicWrite(filepath.Join(fdir, "hashes.bin"), nil)
				}
			}
		}
		return
	}
	if st, err := os.Lstat(fdir); err != nil || !st.IsDir() {
		s.report.FilesDropped++
		return
	}
	s.recoverMeta(a, adir, fdir, f)

	// Hash list. Partial lists are self-asserted and verify nothing;
	// a complete list must root-verify or it is dropped.
	hashes := map[uint64][]byte{}
	hashesPath := filepath.Join(fdir, "hashes.bin")
	if isSymlink(hashesPath) {
		s.report.SymlinksRefused++
		s.report.HashesDropped++
		s.quarantine(hashesPath, adir)
	} else if lexists(hashesPath) {
		raw, err := readRegular(hashesPath, int64(f.LeafCount)*hashEntryLen)
		if err == nil {
			hashes, err = decodeHashes(raw)
		}
		if err == nil {
			for idx := range hashes {
				if idx >= f.LeafCount {
					err = errors.New("hash index out of range")
					break
				}
			}
		}
		if err != nil {
			s.report.HashesDropped++
			hashes = map[uint64][]byte{}
			s.quarantine(hashesPath, adir)
		}
	}
	complete := f.LeafCount > 0 && uint64(len(hashes)) == f.LeafCount
	if complete {
		ordered := make([][]byte, f.LeafCount)
		for i := range ordered {
			ordered[i] = hashes[uint64(i)]
		}
		if !bytes.Equal(RootFromLeafHashes(ordered), f.MerkleRoot) {
			s.report.HashesDropped++
			hashes = map[uint64][]byte{}
			complete = false
			s.quarantine(hashesPath, adir)
		}
	}
	for idx := range hashes {
		fs.hashKnown.set(idx)
	}

	leavesDir := filepath.Join(fdir, "leaves")
	if isSymlink(leavesDir) {
		s.report.SymlinksRefused++
		s.report.FilesDropped++
		return
	}
	if !lexists(leavesDir) {
		if s.quotaAllows(dirCreationCharge(leavesDir)) {
			_ = s.ensureDir(leavesDir)
		}
		return
	}
	entries, err := os.ReadDir(leavesDir)
	if err != nil {
		s.report.FilesDropped++
		return
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i].Name() < entries[j].Name() })
	var proofTree *ProofTree // built lazily once if proofs regenerate (M5)
	for _, e := range entries {
		if !strings.HasSuffix(e.Name(), ".leaf") {
			continue
		}
		lf := filepath.Join(leavesDir, e.Name())
		stem := strings.TrimSuffix(e.Name(), ".leaf")
		idx, perr := parseStrictIndex(stem)
		if perr != nil || idx >= f.LeafCount {
			s.quarantineLeaf(adir, leavesDir, stem)
			s.report.LeavesQuarantined++
			continue
		}
		if isSymlink(lf) {
			s.report.SymlinksRefused++
			s.quarantineLeaf(adir, leavesDir, stem)
			s.report.LeavesQuarantined++
			continue
		}
		data, err := readRegular(lf, merkle.LeafSize)
		if err != nil {
			s.quarantineLeaf(adir, leavesDir, stem)
			s.report.LeavesQuarantined++
			continue
		}
		wantLen, _ := ExpectedLeafLength(f.Size, f.LeafCount, idx)
		if uint64(len(data)) != wantLen {
			s.quarantineLeaf(adir, leavesDir, stem)
			s.report.LeavesQuarantined++
			continue
		}
		pf := filepath.Join(leavesDir, stem+".proof")
		var proof [][]byte
		proofBad := false
		if isSymlink(pf) {
			s.report.SymlinksRefused++
			proofBad = true
		} else if lexists(pf) {
			raw, err := readRegular(pf, maxProofBytes)
			if err == nil {
				proof, err = decodeProof(raw)
			}
			if err != nil {
				proof, proofBad = nil, true
			}
		}
		verified := false
		if proof != nil {
			verified = merkle.VerifyProof(f.MerkleRoot, data, idx, proof, f.LeafCount)
			if !verified {
				proofBad = true
			}
		}
		if !verified && complete {
			verified = bytes.Equal(hashes[idx], merkle.LeafHash(data))
		}
		if !verified {
			// Never serve: no valid proof and no complete
			// root-verified hash entry attesting these exact bytes.
			s.quarantineLeaf(adir, leavesDir, stem)
			s.report.LeavesQuarantined++
			continue
		}
		fs.held.set(idx)
		fs.heldCount++
		// hashKnown tracks hashes.bin contents only (set from the
		// file above); this in-memory entry is for proof generation
		// and must not suppress a later appendHash.
		hashes[idx] = merkle.LeafHash(data)
		s.report.LeavesLoaded++
		if proof == nil || proofBad {
			if complete {
				// Verified via hash list; (re)generate + persist the
				// proof so the leaf stays servable if the hash list
				// is later lost. Best-effort under the fences. The
				// tree is built once per file, not per leaf (M5).
				if proofTree == nil {
					ordered := make([][]byte, f.LeafCount)
					for i := range ordered {
						ordered[i] = hashes[uint64(i)]
					}
					proofTree = BuildProofTree(ordered)
				}
				s.persistProofBestEffort(a, adir, fs, idx, pf,
					proofTree.Proof(int(idx)), proofBad)
			}
		}
	}
}

func parseStrictIndex(name string) (uint64, error) {
	if name == "" || (len(name) > 1 && name[0] == '0') {
		return 0, errors.New("bad index name")
	}
	for _, c := range name {
		if c < '0' || c > '9' {
			return 0, errors.New("bad index name")
		}
	}
	return strconv.ParseUint(name, 10, 64)
}

func (s *Store) persistProofBestEffort(a *artifact, adir string, fs *fileState,
	idx uint64, pf string, proof [][]byte, replaceBad bool) {
	data, err := encodeProof(proof)
	if err != nil {
		return
	}
	if lexists(pf) && (replaceBad || isSymlink(pf)) {
		if !s.quarantine(pf, adir) {
			// Bad proof stays; generated proof serves from RAM.
			if fs.memProofs == nil {
				fs.memProofs = map[uint64][][]byte{}
			}
			fs.memProofs[idx] = proof
			return
		}
	}
	if !s.quotaAllows(writeDelta(pf, int64(len(data)))) {
		if fs.memProofs == nil {
			fs.memProofs = map[uint64][][]byte{}
		}
		fs.memProofs[idx] = proof
		return
	}
	if err := s.atomicWrite(pf, data); err != nil {
		if fs.memProofs == nil {
			fs.memProofs = map[uint64][][]byte{}
		}
		fs.memProofs[idx] = proof
	}
}

func (s *Store) quarantineLeaf(adir, leavesDir, stem string) {
	s.quarantine(filepath.Join(leavesDir, stem+".leaf"), adir)
	pf := filepath.Join(leavesDir, stem+".proof")
	if lexists(pf) {
		s.quarantine(pf, adir)
	}
}

// --- admission (verify-before-store) ---

// AddManifest validates and persists a manifest, returning its
// artifactId. Idempotent for an already-admitted artifact.
func (s *Store) AddManifest(manifestBytes []byte) ([32]byte, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.addManifestLocked(manifestBytes)
}

func (s *Store) addManifestLocked(manifestBytes []byte) ([32]byte, error) {
	m, err := ParseManifest(manifestBytes)
	if err != nil {
		return [32]byte{}, err
	}
	id := sha256.Sum256(manifestBytes)
	if _, ok := s.artifacts[id]; ok {
		return id, nil
	}
	if len(s.artifacts) >= s.maxArtifacts {
		return [32]byte{}, fmt.Errorf("%w: artifact cap %d reached", ErrQuotaExceeded, s.maxArtifacts)
	}
	if len(m.Files) > s.maxFilesPerManifest {
		// Admission cap (M1): each file materializes layout inodes
		// below; bound that blowup per manifest even when the byte
		// quota is unlimited.
		return [32]byte{}, fmt.Errorf("%w: manifest has %d files, admission cap %d",
			ErrQuotaExceeded, len(m.Files), s.maxFilesPerManifest)
	}
	adir := s.artifactDir(id)
	if lexists(adir) {
		if isSymlink(adir) {
			s.report.SymlinksRefused++
			return [32]byte{}, fmt.Errorf("slicestore: refusing artifact path (symlink): %s", adir)
		}
		if st, err := os.Lstat(adir); err != nil || !st.IsDir() {
			return [32]byte{}, fmt.Errorf("slicestore: refusing artifact path (non-dir): %s", adir)
		}
		if entries, err := os.ReadDir(adir); err != nil || len(entries) > 0 {
			// Unknown non-empty dir under this artifactId: never
			// overwrite evidence the load scan did not admit.
			return [32]byte{}, fmt.Errorf("slicestore: artifact dir exists but was not admitted: %s", adir)
		}
	}
	// Quota preflight over everything persisted — manifest bytes,
	// per-file meta/hashes, and every layout directory inode —
	// before any mutation (M1: metadata/layout is charged, so a
	// many-file manifest cannot bypass the quota via inodes).
	delta := writeDelta(filepath.Join(adir, "manifest.cbor"), int64(len(manifestBytes)))
	delta += dirCreationCharge(layoutDirs(adir, len(m.Files))...)
	for fi, f := range m.Files {
		fdir := fileDir(adir, uint64(fi))
		delta += writeDelta(filepath.Join(fdir, "meta.json"), int64(len(metaBytes(f.LeafCount, f.MerkleRoot))))
		delta += writeDelta(filepath.Join(fdir, "hashes.bin"), 0)
	}
	if !s.quotaAllows(delta) {
		return [32]byte{}, fmt.Errorf("%w: manifest %x would exceed quota (%d + %d > %d)",
			ErrQuotaExceeded, id, s.usage, delta, s.quota)
	}
	if err := s.ensureDir(adir); err != nil {
		return [32]byte{}, err
	}
	if err := s.atomicWrite(filepath.Join(adir, "manifest.cbor"), manifestBytes); err != nil {
		return [32]byte{}, err
	}
	a := &artifact{id: id, manifestBytes: append([]byte(nil), manifestBytes...), manifest: m}
	for range m.Files {
		a.files = append(a.files, &fileState{held: sparseBits{}, hashKnown: sparseBits{}})
	}
	// Register before materializing per-file layout: the manifest is
	// persisted and verified, so a meta/hashes IO failure must not
	// brick retries (load would admit it on restart anyway; layout
	// self-heals in StoreVerifiedLeaf / recoverMeta).
	s.artifacts[id] = a
	s.report.Manifests++
	var layoutErr error
	for fi, f := range m.Files {
		fdir := fileDir(adir, uint64(fi))
		if err := s.ensureDir(filepath.Join(fdir, "leaves")); err != nil {
			layoutErr = err
			continue
		}
		if err := s.atomicWrite(filepath.Join(fdir, "meta.json"), metaBytes(f.LeafCount, f.MerkleRoot)); err != nil {
			layoutErr = err
		}
		if !lexists(filepath.Join(fdir, "hashes.bin")) {
			if err := s.atomicWrite(filepath.Join(fdir, "hashes.bin"), nil); err != nil {
				layoutErr = err
			}
		}
	}
	return id, layoutErr
}

// StoreVerifiedManifest implements transport.ManifestStore. The
// hash-is-truth check is repeated here even though
// transport.AdmitManifest already ran it.
func (s *Store) StoreVerifiedManifest(ctx context.Context, artifactID, manifestBytes []byte) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if len(artifactID) != 32 {
		return fmt.Errorf("%w: artifactId must be 32 bytes", ErrInvalid)
	}
	if len(manifestBytes) > MaxManifestBytes {
		return fmt.Errorf("%w: manifest exceeds format bound", ErrInvalid)
	}
	if sha256.Sum256(manifestBytes) != [32]byte(artifactID) {
		return fmt.Errorf("%w: manifest bytes do not hash to artifactId", ErrInvalid)
	}
	_, err := s.AddManifest(manifestBytes)
	return err
}

// StoreVerifiedLeaf implements transport.VerifiedStore. Despite the
// name, nothing is trusted: indices, exact leaf length, proof shape,
// and the Merkle proof against the manifest root are all re-checked
// here before any byte reaches disk.
func (s *Store) StoreVerifiedLeaf(ctx context.Context, artifactID []byte,
	fileIndex, leafIndex uint64, leaf []byte, proof [][]byte) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if len(artifactID) != 32 {
		return fmt.Errorf("%w: artifactId must be 32 bytes", ErrInvalid)
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	a, ok := s.artifacts[[32]byte(artifactID)]
	if !ok {
		return fmt.Errorf("%w: %x (store the manifest first)", ErrUnknown, artifactID)
	}
	if fileIndex >= uint64(len(a.manifest.Files)) {
		return fmt.Errorf("%w: fileIndex %d out of range", ErrInvalid, fileIndex)
	}
	f := a.manifest.Files[fileIndex]
	wantLen, ok := ExpectedLeafLength(f.Size, f.LeafCount, leafIndex)
	if !ok {
		return fmt.Errorf("%w: leafIndex %d out of range", ErrInvalid, leafIndex)
	}
	if uint64(len(leaf)) != wantLen {
		return fmt.Errorf("%w: leaf length %d, manifest position implies %d", ErrInvalid, len(leaf), wantLen)
	}
	if !validProofShape(proof) {
		return fmt.Errorf("%w: malformed proof", ErrInvalid)
	}
	if !merkle.VerifyProof(f.MerkleRoot, leaf, leafIndex, proof, f.LeafCount) {
		return fmt.Errorf("%w: leaf failed Merkle verification, not stored", ErrInvalid)
	}
	fs := a.files[fileIndex]
	adir := s.artifactDir(a.id)
	fdir := fileDir(adir, fileIndex)
	leavesDir := filepath.Join(fdir, "leaves")
	leafPath := filepath.Join(leavesDir, strconv.FormatUint(leafIndex, 10)+".leaf")
	proofPath := filepath.Join(leavesDir, strconv.FormatUint(leafIndex, 10)+".proof")
	proofBytes, err := encodeProof(proof)
	if err != nil {
		return err
	}

	alreadyHeld := fs.held.has(leafIndex)
	if alreadyHeld {
		// Dirfd read (M2): a symlinked component must not let the
		// repair path compare against external bytes.
		stem := strconv.FormatUint(leafIndex, 10)
		if existing, err := s.readStoreFile(leavesDir, stem+".leaf", merkle.LeafSize); err == nil &&
			bytes.Equal(existing, leaf) {
			// Idempotent re-store: only repair a missing/bad proof
			// and a missing hash entry (best-effort, quota-fenced).
			hashDelta := int64(hashEntryLen)
			if !lexists(filepath.Join(fdir, "hashes.bin")) {
				hashDelta += inodeChargeBytes
			}
			if !fs.hashKnown.has(leafIndex) && s.quotaAllows(hashDelta) &&
				!isSymlink(filepath.Join(fdir, "hashes.bin")) {
				if err := s.appendHash(filepath.Join(fdir, "hashes.bin"),
					leafIndex, merkle.LeafHash(leaf)); err == nil {
					fs.hashKnown.set(leafIndex)
				}
			}
			if raw, err := s.readStoreFile(leavesDir, stem+".proof", maxProofBytes); err == nil {
				if stored, err := decodeProof(raw); err == nil &&
					merkle.VerifyProof(f.MerkleRoot, leaf, leafIndex, stored, f.LeafCount) {
					return nil
				}
			}
			if isSymlink(proofPath) {
				s.report.SymlinksRefused++
				return fmt.Errorf("slicestore: refusing symlinked proof path: %s", proofPath)
			}
			if lexists(proofPath) && !s.quarantine(proofPath, adir) {
				// Bad proof cannot be moved; keep serving from RAM.
				if fs.memProofs == nil {
					fs.memProofs = map[uint64][][]byte{}
				}
				fs.memProofs[leafIndex] = proof
				return nil
			}
			if !s.quotaAllows(writeDelta(proofPath, int64(len(proofBytes))) +
				dirCreationCharge(leavesDir)) {
				return fmt.Errorf("%w: proof repair would exceed quota", ErrQuotaExceeded)
			}
			if err := s.ensureDir(leavesDir); err != nil {
				return err
			}
			if err := s.atomicWrite(proofPath, proofBytes); err != nil {
				return err
			}
			delete(fs.memProofs, leafIndex)
			return nil
		}
		// Held index but bytes missing/corrupt/different on disk:
		// fall through and rewrite with the verified bytes.
	}

	hashIsNew := !fs.hashKnown.has(leafIndex)
	// Preflight fences + quota before any mutation, fail-closed.
	if err := s.checkComponents(leavesDir); err != nil {
		return err
	}
	for _, p := range []string{leafPath, proofPath} {
		if isSymlink(p) {
			s.report.SymlinksRefused++
			return fmt.Errorf("slicestore: refusing symlinked leaf/proof path: %s", p)
		}
	}
	hashesPath := filepath.Join(fdir, "hashes.bin")
	if hashIsNew && isSymlink(hashesPath) {
		s.report.SymlinksRefused++
		return fmt.Errorf("slicestore: refusing symlinked hashes path: %s", hashesPath)
	}
	delta := writeDelta(proofPath, int64(len(proofBytes))) +
		writeDelta(leafPath, int64(len(leaf))) +
		dirCreationCharge(filepath.Join(adir, "files"), fdir, leavesDir)
	if hashIsNew {
		delta += hashEntryLen
		if !lexists(hashesPath) {
			delta += inodeChargeBytes
		}
	}
	if !s.quotaAllows(delta) {
		return fmt.Errorf("%w: leaf would exceed quota (%d + %d > %d)",
			ErrQuotaExceeded, s.usage, delta, s.quota)
	}
	if err := s.ensureDir(leavesDir); err != nil {
		return err
	}
	// Proof first: an orphaned proof is harmless on load, a leaf
	// without its proof may become unverifiable.
	if err := s.atomicWrite(proofPath, proofBytes); err != nil {
		return err
	}
	if err := s.atomicWrite(leafPath, leaf); err != nil {
		return err
	}
	if hashIsNew {
		// Best-effort: leaf+proof are persisted and verified, the
		// hash entry is redundant (proof re-verifies on restart).
		// A hashes.bin failure must not fail admission of a verified
		// leaf; hashKnown stays unset so a later re-store retries.
		if err := s.appendHash(hashesPath, leafIndex, merkle.LeafHash(leaf)); err == nil {
			fs.hashKnown.set(leafIndex)
		}
	}
	s.commitLeafLocked(a, fs, leafIndex, alreadyHeld)
	return nil
}

func (s *Store) commitLeafLocked(a *artifact, fs *fileState, leafIndex uint64, alreadyHeld bool) {
	if !alreadyHeld {
		fs.held.set(leafIndex)
		fs.heldCount++
	}
	fs.gen++ // invalidate serve/announce snapshots taken before this store (M2)
	delete(fs.memProofs, leafIndex)
	a.haveCache = nil // held ranges changed; statement is stale
}

// appendHash appends one 36-byte entry to hashes.bin (O_APPEND,
// O_NOFOLLOW, fsync). O_NONBLOCK keeps a planted FIFO from blocking
// open(2); the descriptor is checked regular before any write and
// the flag is then cleared so append writes keep ordinary blocking
// semantics (re-audit F6). See package doc for crash semantics.
func (s *Store) appendHash(hashesPath string, leafIndex uint64, hash []byte) error {
	if err := s.checkComponents(filepath.Dir(hashesPath)); err != nil {
		return err
	}
	created := !lexists(hashesPath)
	fd, err := unix.Open(hashesPath,
		unix.O_WRONLY|unix.O_APPEND|unix.O_CREAT|unix.O_NOFOLLOW|unix.O_CLOEXEC|unix.O_NONBLOCK,
		fileMode)
	if err != nil {
		return err
	}
	f := os.NewFile(uintptr(fd), hashesPath)
	defer f.Close()
	fst, err := f.Stat()
	if err != nil {
		return err
	}
	if !fst.Mode().IsRegular() {
		return fmt.Errorf("slicestore: hashes path is not a regular file: %s", hashesPath)
	}
	// O_NONBLOCK existed only to keep open(2) from blocking on a
	// FIFO; once regular, clear it for ordinary append writes.
	if err := unix.SetNonblock(fd, false); err != nil {
		return err
	}
	if err := f.Chmod(fileMode); err != nil {
		return err
	}
	entry := binary.BigEndian.AppendUint32(nil, uint32(leafIndex))
	entry = append(entry, hash...)
	if _, err := f.Write(entry); err != nil {
		s.usage = s.countUsage()
		return err
	}
	if err := f.Sync(); err != nil {
		s.usage = s.countUsage()
		return err
	}
	if err := f.Close(); err != nil {
		s.usage = s.countUsage()
		return err
	}
	s.usage += hashEntryLen
	if created {
		s.usage += inodeChargeBytes
	}
	return nil
}

// --- serving (transport sources) ---

// ChunkResponseSize implements transport.ChunkSizer (re-audit F3):
// an upper bound on EncodeChunkResponse length for a chunk served
// from the manifest, so transport can reserve bandwidth before
// reading leaves. ok=true only when every requested leaf is held
// (held bitmap, checked under the same lock as the manifest);
// unknown artifacts, out-of-range leaves, any unheld leaf, or
// inconsistent lengths return ok=false, and transport answers
// NOT_HAVE immediately: no reservation, no throttle wait, no leaf
// reads for a range this node cannot serve in full.
func (s *Store) ChunkResponseSize(artifactID []byte, fileIndex, leafStart, leafCount uint64, wantProof bool) (int64, bool) {
	if len(artifactID) != 32 || leafCount == 0 || leafCount > transport.MaxChunkLeaves {
		return 0, false
	}
	s.mu.RLock()
	defer s.mu.RUnlock()
	a, ok := s.artifacts[[32]byte(artifactID)]
	if !ok || fileIndex >= uint64(len(a.manifest.Files)) ||
		fileIndex >= uint64(len(a.files)) {
		return 0, false
	}
	f := a.manifest.Files[fileIndex]
	end := leafStart + leafCount
	if end < leafStart || end > f.LeafCount {
		return 0, false
	}
	held := a.files[fileIndex].held
	var leavesBytes int64
	for i := uint64(0); i < leafCount; i++ {
		if !held.has(leafStart + i) {
			return 0, false
		}
		n, ok := ExpectedLeafLength(f.Size, f.LeafCount, leafStart+i)
		if !ok {
			return 0, false
		}
		leavesBytes += int64(n)
	}
	// CBOR framing upper bound: top-level array(3), OK status,
	// leaves array, proofs array, 5-byte byte-string head per leaf
	// (LeafSize < 2^32), one inner array head per proof, and when
	// requested depth*34 bytes per proof (2-byte hash string head +
	// 32-byte hash), where depth bounds a file's proof length.
	overhead := int64(4 + 6*leafCount)
	if wantProof {
		depth := int64(bits.Len64(f.LeafCount - 1))
		overhead += int64(leafCount) * depth * 34
	}
	return overhead + leavesBytes, true
}

// Manifest implements transport.ManifestSource.
func (s *Store) Manifest(_ context.Context, artifactID []byte) ([]byte, bool) {
	if len(artifactID) != 32 {
		return nil, false
	}
	s.mu.RLock()
	defer s.mu.RUnlock()
	a, ok := s.artifacts[[32]byte(artifactID)]
	if !ok {
		return nil, false
	}
	return append([]byte(nil), a.manifestBytes...), true
}

// readVerifiedLeaf reads one leaf + proof from disk via the
// dirfd walk (M2: no symlinked component followed) and
// re-verifies length and Merkle proof against the manifest root.
// ok=false covers missing, symlinked, corrupt, and unverifiable
// alike; callers decide quarantine/drop policy.
func (s *Store) readVerifiedLeaf(adir string, f FileEntry, memProof [][]byte,
	fileIndex, leafIndex uint64) ([]byte, [][]byte, bool) {
	leavesDir := filepath.Join(fileDir(adir, fileIndex), "leaves")
	stem := strconv.FormatUint(leafIndex, 10)
	leaf, err := s.readStoreFile(leavesDir, stem+".leaf", merkle.LeafSize)
	wantLen, lenOK := ExpectedLeafLength(f.Size, f.LeafCount, leafIndex)
	if err != nil || !lenOK || uint64(len(leaf)) != wantLen {
		return nil, nil, false
	}
	proof := memProof
	if proof == nil {
		raw, err := s.readStoreFile(leavesDir, stem+".proof", maxProofBytes)
		if err == nil {
			proof, err = decodeProof(raw)
		}
		if err != nil {
			return nil, nil, false
		}
	}
	if !merkle.VerifyProof(f.MerkleRoot, leaf, leafIndex, proof, f.LeafCount) {
		return nil, nil, false
	}
	return leaf, proof, true
}

// Leaf implements transport.LeafSource. Bytes are read from disk
// (dirfd walk, no symlinked component followed — M2) and the
// proof is re-verified against the manifest root on every serve;
// a leaf corrupted after load answers NOT_HAVE and is quarantined
// (one-time write, bounded by held leaves), unless a concurrent
// store/repair changed the file generation since the snapshot —
// then the stale read quarantines nothing and the next serve
// re-checks the new bytes.
func (s *Store) Leaf(ctx context.Context, artifactID []byte,
	fileIndex, leafIndex uint64) ([]byte, [][]byte, bool) {
	if len(artifactID) != 32 || ctx.Err() != nil {
		return nil, nil, false
	}
	s.mu.RLock()
	a, ok := s.artifacts[[32]byte(artifactID)]
	if !ok || fileIndex >= uint64(len(a.manifest.Files)) {
		s.mu.RUnlock()
		return nil, nil, false
	}
	f := a.manifest.Files[fileIndex]
	fs := a.files[fileIndex]
	if !fs.held.has(leafIndex) {
		s.mu.RUnlock()
		return nil, nil, false
	}
	gen := fs.gen
	var memProof [][]byte
	if p := fs.memProofs[leafIndex]; p != nil {
		memProof = make([][]byte, len(p))
		for i, h := range p {
			memProof[i] = append([]byte(nil), h...)
		}
	}
	adir := s.artifactDir(a.id)
	s.mu.RUnlock()

	leaf, proof, ok := s.readVerifiedLeaf(adir, f, memProof, fileIndex, leafIndex)
	if !ok {
		s.quarantineCorruptLeaf(a, fileIndex, leafIndex, gen)
		return nil, nil, false
	}
	return leaf, proof, true
}

// quarantineCorruptLeaf removes a leaf that failed serve-time
// re-verification from the held index and quarantines its files.
// The generation check (M2) makes it a no-op if any store/repair
// committed in this file since the caller's snapshot: the bytes
// that failed may already have been replaced with verified ones,
// and quarantining those would punish the repair. Quarantine
// itself is dirfd-relative and never moves external files; if
// the move is refused (symlinked component) the held claim is
// still dropped — we cannot verify what we cannot safely read.
func (s *Store) quarantineCorruptLeaf(a *artifact, fileIndex, leafIndex, gen uint64) {
	s.mu.Lock()
	defer s.mu.Unlock()
	cur, ok := s.artifacts[a.id]
	if !ok || cur != a || fileIndex >= uint64(len(a.files)) {
		return
	}
	fs := a.files[fileIndex]
	if fs.gen != gen {
		return // concurrent repair/store: stale snapshot, recheck next serve
	}
	if !fs.held.has(leafIndex) {
		return // another serve already handled it
	}
	fs.held.clear(leafIndex)
	fs.heldCount--
	fs.gen++
	delete(fs.memProofs, leafIndex)
	a.haveCache = nil
	s.report.LeavesQuarantined++
	adir := s.artifactDir(a.id)
	leavesDir := filepath.Join(fileDir(adir, fileIndex), "leaves")
	s.quarantineLeaf(adir, leavesDir, strconv.FormatUint(leafIndex, 10))
}
