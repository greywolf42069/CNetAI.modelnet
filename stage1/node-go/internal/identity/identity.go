// Package identity is the node's Ed25519 peer identity
// (TRANSPORT.md §1-2): generated locally, no registration. The PeerId
// is the libp2p identity multihash of the protobuf-encoded public key
// (36 bytes, inlined), rendered base58btc as "12D3KooW…" — byte-identical
// to stage1/protocol/transport.py and to what go-libp2p derives from the
// same key, so the stdlib core and the libp2p host agree on who we are.
//
// Key storage (M8): a seed file at 0600 inside a 0700 parent dir.
// Loading opens the file first and fstats the open descriptor
// (permissions/owner/type checked before any bytes are read — no
// stat-after-read TOCTOU), refuses symlinks at the file, the parent,
// and every ancestor component above the parent (the operator must
// name the real path, gate LOW), and creation fsyncs file and
// parent dir so a crash cannot leave a
// zero-length seed that bricks startup. Ancestor TOCTOU (gate LOW,
// round 3): the parent is reached by an openat-style component walk
// — each component is opened O_PATH|O_DIRECTORY|O_NOFOLLOW relative
// to the previous component's pinned dir fd (missing components are
// mkdirat-created, pinned, then chmodded via the pinned fd) — and
// every seed-file operation (read, O_EXCL create, temp+rename
// migration, unlink, dir fsync) is relative to that pinned parent
// fd. Swapping a path component for a symlink after the walk
// therefore cannot redirect the seed: the fds already name the real
// directories, and a symlink present at walk time is refused
// (ELOOP) rather than followed. Created dirs/file are
// explicitly chmodded 0700/0600 after creation, so a hostile umask
// (e.g. 0777) cannot leave a 0000 seed in a 0000 dir that bricks
// every non-root startup (gate LOW). With a passphrase (env
// MODELNET_IDENTITY_PASSPHRASE, or LoadOrCreateWithPassphrase) the
// seed is encrypted at rest: PBKDF2-HMAC-SHA256 (stdlib crypto/pbkdf2,
// 600k iterations) + AES-256-GCM, versioned "MNID1" framing. A legacy
// plaintext seed file is migrated to encrypted form in place when a
// passphrase is supplied. Without a passphrase the file is a raw
// 32-byte seed — the operator's disk is then the only fence, which is
// why the permission checks above are fail-closed. The seed must
// never appear in records or logs.
package identity

import (
	"bytes"
	"crypto/aes"
	"crypto/cipher"
	"crypto/ed25519"
	"crypto/pbkdf2"
	"crypto/rand"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"math/big"
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/sys/unix"
)

// PassphraseEnv names the environment variable LoadOrCreate reads the
// keystore passphrase from. Empty/unset means plaintext seed file.
const PassphraseEnv = "MODELNET_IDENTITY_PASSPHRASE"

const (
	keystoreMagic    = "MNID1\x00" // versioned encrypted-seed framing
	keystoreSaltLen  = 16
	keystoreNonceLen = 12 // AES-GCM standard nonce
	pbkdf2Iterations = 600_000
	maxKeystoreBytes = 4096 // seed (32) or MNID1 frame; anything bigger is not ours
)

// Identity is an Ed25519 peer identity. The private key and public
// key are unexported; accessors hand out copies so callers cannot
// mutate the identity under the node (M8).
type Identity struct {
	priv ed25519.PrivateKey // seed + pubkey; never serialize this
	pub  ed25519.PublicKey
}

// Pub returns a copy of the Ed25519 public key.
func (id *Identity) Pub() ed25519.PublicKey {
	return append(ed25519.PublicKey(nil), id.pub...)
}

// FromSeed builds an identity from a 32-byte Ed25519 seed.
func FromSeed(seed []byte) (*Identity, error) {
	if len(seed) != ed25519.SeedSize {
		return nil, fmt.Errorf("identity: seed must be %d bytes", ed25519.SeedSize)
	}
	priv := ed25519.NewKeyFromSeed(seed)
	pub := priv.Public().(ed25519.PublicKey)
	return &Identity{priv: priv, pub: append(ed25519.PublicKey(nil), pub...)}, nil
}

// Generate creates a fresh identity. Rotating identity is free and
// loses only reputation history (SPEC §3.1).
func Generate() (*Identity, error) {
	seed := make([]byte, ed25519.SeedSize)
	if _, err := rand.Read(seed); err != nil {
		return nil, err
	}
	defer clear(seed)
	return FromSeed(seed)
}

// LoadOrCreate reads the seed at path (passphrase from
// MODELNET_IDENTITY_PASSPHRASE if set), or generates and persists one
// (0600 file in a 0700 parent dir, fsynced) if absent.
func LoadOrCreate(path string) (*Identity, error) {
	return LoadOrCreateWithPassphrase(path, os.Getenv(PassphraseEnv))
}

// LoadOrCreateWithPassphrase is LoadOrCreate with an explicit
// passphrase ("" = plaintext legacy format). An existing encrypted
// file with an empty/wrong passphrase is refused, never overwritten.
// An existing plaintext file loaded with a passphrase is migrated to
// the encrypted format in place (atomic rename + fsync).
func LoadOrCreateWithPassphrase(path, passphrase string) (*Identity, error) {
	// Pin the parent directory by fd (openat component walk) and do
	// every file operation relative to it, so an ancestor swapped
	// for a symlink after the check cannot redirect the seed
	// (gate LOW TOCTOU).
	parent, base, err := openKeystoreParent(path)
	if err != nil {
		return nil, err
	}
	defer parent.Close()
	data, err := readKeystoreFile(parent, base, path)
	if err == nil {
		seed, encrypted, derr := decodeKeystore(data, passphrase)
		if derr != nil {
			return nil, derr
		}
		defer clear(seed)
		id, ferr := FromSeed(seed)
		if ferr != nil {
			return nil, ferr
		}
		if !encrypted && passphrase != "" {
			// Migrate legacy plaintext to encrypted-at-rest now that
			// the operator supplied a passphrase.
			if merr := writeKeystoreAtomic(parent, base, path, seed, passphrase); merr != nil {
				return nil, fmt.Errorf("identity: migrating seed to encrypted keystore: %w", merr)
			}
		}
		return id, nil
	}
	if !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	id, err := Generate()
	if err != nil {
		return nil, err
	}
	seed := id.priv.Seed()
	defer clear(seed)
	if err := createKeystoreFile(parent, base, seed, passphrase); err != nil {
		return nil, err
	}
	return id, nil
}

// openKeystoreParent resolves path's parent directory by an
// openat-style component walk and returns it pinned as a dir fd
// (plus the seed file's base name). Each component is opened
// O_PATH|O_DIRECTORY|O_NOFOLLOW relative to the previous
// component's fd: a symlink anywhere in the chain fails ELOOP and
// is refused (the operator must name the real path, gate LOW), a
// non-directory fails ENOTDIR, and once a component is open its fd
// names that inode whatever later happens to the path — swapping
// an ancestor for a symlink between check and create can no longer
// redirect the seed into the link target (gate LOW TOCTOU; the old
// Lstat-walk-then-create-by-path left exactly that window).
// O_PATH needs no read permission on ancestors (execute-only
// ancestors still traverse) and works as a dirfd for
// openat/mkdirat/renameat/unlinkat; fstat on it gives the real
// mode/owner. Missing components are mkdirat-created relative to
// the pinned parent, pinned O_NOFOLLOW, verified ours, and
// chmodded 0700 through the pinned fd, because mkdir's mode is
// masked by umask: under umask 0777 a created parent would be 0000
// and brick non-root startup (gate LOW). A pre-existing final
// parent with loose permissions is refused rather than silently
// chmodded — the operator decides who else can see the dir.
// Ancestors above the parent get no permission check (/, /tmp,
// $HOME are legitimately group/other-accessible); only the
// symlink/dir shape is enforced there.
func openKeystoreParent(path string) (*os.File, string, error) {
	base := filepath.Base(path)
	if base == "" || base == "." || base == string(filepath.Separator) {
		return nil, "", fmt.Errorf("identity: keystore path %q has no file name", path)
	}
	dir := filepath.Dir(path)
	if dir == "" {
		dir = "."
	}
	abs, err := filepath.Abs(dir)
	if err != nil {
		return nil, "", err
	}
	const dirFlags = dirOpenFlags
	rootFd, err := unix.Open(string(filepath.Separator), dirFlags, 0)
	if err != nil {
		return nil, "", err
	}
	cur := os.NewFile(uintptr(rootFd), string(filepath.Separator))
	vol := filepath.VolumeName(abs)
	rest := strings.TrimPrefix(abs, vol)
	parts := strings.Split(strings.Trim(rest, string(filepath.Separator)), string(filepath.Separator))
	curPath := vol + string(filepath.Separator)
	if abs == curPath {
		// Parent is the filesystem root itself: no components to
		// walk, but the loose-permission refusal still applies.
		st, err := cur.Stat()
		if err != nil {
			cur.Close()
			return nil, "", err
		}
		if perm := st.Mode().Perm(); perm&0o077 != 0 {
			cur.Close()
			return nil, "", fmt.Errorf("identity: keystore parent %s permissions %o too open, want 0700", dir, perm)
		}
		return cur, base, nil
	}
	for i, part := range parts {
		if part == "" || part == "." {
			continue
		}
		last := i == len(parts)-1
		nextPath := filepath.Join(curPath, part)
		created := false
		fd, err := unix.Openat(int(cur.Fd()), part, dirFlags, 0)
		if errors.Is(err, os.ErrNotExist) {
			if merr := unix.Mkdirat(int(cur.Fd()), part, 0o700); merr != nil {
				if !errors.Is(merr, os.ErrExist) {
					cur.Close()
					return nil, "", merr
				}
				// Lost a create race: fall through and open what
				// now exists (O_NOFOLLOW still refuses a symlink
				// substituted in the race).
			} else {
				created = true
			}
			fd, err = unix.Openat(int(cur.Fd()), part, dirFlags, 0)
			if err != nil && created {
				// Non-Linux dirOpenFlags is O_RDONLY (no O_PATH):
				// a umask-0777-created 0000 dir cannot be opened
				// until chmodded. chmod by name relative to the
				// pinned parent, then retry; the owner/perm checks
				// below still gate proceeding. On Linux the
				// O_PATH open above already succeeded.
				if cerr := unix.Fchmodat(int(cur.Fd()), part, 0o700, 0); cerr == nil {
					fd, err = unix.Openat(int(cur.Fd()), part, dirFlags, 0)
				}
			}
		}
		if err != nil {
			cur.Close()
			if errors.Is(err, unix.ELOOP) {
				if last {
					return nil, "", fmt.Errorf("identity: keystore parent %s is a symlink, refusing", dir)
				}
				return nil, "", fmt.Errorf("identity: keystore ancestor %s is a symlink, refusing (name the real path)", nextPath)
			}
			if errors.Is(err, unix.ENOTDIR) {
				return nil, "", fmt.Errorf("identity: keystore parent %s is not a directory", nextPath)
			}
			return nil, "", err
		}
		next := os.NewFile(uintptr(fd), nextPath)
		st, err := next.Stat()
		if err != nil {
			next.Close()
			cur.Close()
			return nil, "", err
		}
		if !st.IsDir() {
			next.Close()
			cur.Close()
			return nil, "", fmt.Errorf("identity: keystore parent %s is not a directory", nextPath)
		}
		if created {
			// The dir we just mkdirat-created must be ours: if a
			// hostile writer substituted another owner's dir in
			// the mkdir/open gap, refuse rather than seed into it.
			if sys, ok := st.Sys().(*unix.Stat_t); ok && int(sys.Uid) != os.Getuid() {
				next.Close()
				cur.Close()
				return nil, "", fmt.Errorf("identity: created keystore dir %s owned by uid %d, not %d, refusing", nextPath, sys.Uid, os.Getuid())
			}
			if err := chmodPinnedDir(cur, part, next); err != nil {
				next.Close()
				cur.Close()
				return nil, "", err
			}
			st, err = next.Stat()
			if err != nil {
				next.Close()
				cur.Close()
				return nil, "", err
			}
			if perm := st.Mode().Perm(); perm != 0o700 {
				next.Close()
				cur.Close()
				return nil, "", fmt.Errorf("identity: created keystore dir %s permissions %o, want 0700", nextPath, perm)
			}
		}
		if last {
			if perm := st.Mode().Perm(); perm&0o077 != 0 {
				next.Close()
				cur.Close()
				return nil, "", fmt.Errorf("identity: keystore parent %s permissions %o too open, want 0700", dir, perm)
			}
		}
		cur.Close()
		cur = next
		curPath = nextPath
	}
	return cur, base, nil
}

// chmodPinnedDir sets 0700 on the directory pinned by next (an
// O_PATH fd, which fchmod rejects). Linux: chmod through
// /proc/self/fd/<fd> acts on the pinned inode, never on whatever
// the name points at now. Fallback (no /proc): fchmodat by name
// relative to the pinned parent, then verify the name still
// resolves (O_NOFOLLOW) to the pinned inode — a swapped-in
// symlink/dir is detected and refused. The fallback's chmod could
// in a narrow race land on a substituted target owned by us; the
// inode check still refuses to proceed into it.
func chmodPinnedDir(parent *os.File, part string, next *os.File) error {
	if err := os.Chmod(fmt.Sprintf("/proc/self/fd/%d", next.Fd()), 0o700); err == nil {
		return nil
	}
	if err := unix.Fchmodat(int(parent.Fd()), part, 0o700, 0); err != nil {
		return err
	}
	const dirFlags = dirOpenFlags
	fd, err := unix.Openat(int(parent.Fd()), part, dirFlags, 0)
	if err != nil {
		return fmt.Errorf("identity: keystore dir changed during creation, refusing: %w", err)
	}
	again := os.NewFile(uintptr(fd), part)
	defer again.Close()
	a, err1 := next.Stat()
	b, err2 := again.Stat()
	if err1 != nil || err2 != nil || !os.SameFile(a, b) {
		return errors.New("identity: keystore dir changed during creation, refusing")
	}
	return nil
}

// syncParentDir fsyncs the pinned parent directory. The O_PATH fd
// cannot fsync, so "." is reopened O_RDONLY relative to it — the
// same pinned inode, no path resolution.
func syncParentDir(parent *os.File) error {
	fd, err := unix.Openat(int(parent.Fd()), ".",
		unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return err
	}
	d := os.NewFile(uintptr(fd), parent.Name())
	defer d.Close()
	return d.Sync()
}

// readKeystoreFile opens base relative to the pinned parent fd
// without following symlinks (O_NOFOLLOW: a symlink seed fails
// ELOOP) and checks type/permissions/owner on the open descriptor
// BEFORE reading any bytes (M8: no stat-after-read TOCTOU window).
// path is only for error messages.
func readKeystoreFile(parent *os.File, base, path string) ([]byte, error) {
	fd, err := unix.Openat(int(parent.Fd()), base,
		unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		if errors.Is(err, unix.ELOOP) {
			return nil, fmt.Errorf("identity: %s is a symlink, refusing", path)
		}
		return nil, err
	}
	f := os.NewFile(uintptr(fd), path)
	defer f.Close()
	st, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if !st.Mode().IsRegular() {
		return nil, fmt.Errorf("identity: %s is not a regular file", path)
	}
	if perm := st.Mode().Perm(); perm&0o077 != 0 {
		return nil, fmt.Errorf("identity: %s permissions %o too open, want 0600", path, perm)
	}
	if sys, ok := st.Sys().(*unix.Stat_t); ok {
		if int(sys.Uid) != os.Getuid() {
			return nil, fmt.Errorf("identity: %s owned by uid %d, not %d, refusing", path, sys.Uid, os.Getuid())
		}
	}
	if st.Size() > maxKeystoreBytes {
		return nil, fmt.Errorf("identity: %s too large (%d bytes) to be a seed keystore", path, st.Size())
	}
	return io.ReadAll(io.LimitReader(f, maxKeystoreBytes+1))
}

func encodeKeystore(seed []byte, passphrase string) ([]byte, error) {
	if passphrase == "" {
		return append([]byte(nil), seed...), nil
	}
	salt := make([]byte, keystoreSaltLen)
	if _, err := rand.Read(salt); err != nil {
		return nil, err
	}
	nonce := make([]byte, keystoreNonceLen)
	if _, err := rand.Read(nonce); err != nil {
		return nil, err
	}
	key, err := pbkdf2.Key(sha256.New, passphrase, salt, pbkdf2Iterations, 32)
	if err != nil {
		return nil, err
	}
	defer clear(key)
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	header := append([]byte(keystoreMagic), salt...)
	header = append(header, nonce...)
	// Header is AAD: salt/nonce tampering fails authentication.
	return gcm.Seal(header, nonce, seed, header), nil
}

// decodeKeystore returns the seed and whether the file was encrypted.
func decodeKeystore(data []byte, passphrase string) (seed []byte, encrypted bool, err error) {
	if !bytes.HasPrefix(data, []byte(keystoreMagic)) {
		if len(data) != ed25519.SeedSize {
			return nil, false, fmt.Errorf("identity: seed file must be %d bytes (or an MNID1 encrypted keystore), got %d", ed25519.SeedSize, len(data))
		}
		return append([]byte(nil), data...), false, nil
	}
	if passphrase == "" {
		return nil, true, fmt.Errorf("identity: keystore is encrypted; set %s", PassphraseEnv)
	}
	rest := data[len(keystoreMagic):]
	if len(rest) < keystoreSaltLen+keystoreNonceLen+16 { // + GCM tag
		return nil, true, errors.New("identity: encrypted keystore truncated")
	}
	salt := rest[:keystoreSaltLen]
	nonce := rest[keystoreSaltLen : keystoreSaltLen+keystoreNonceLen]
	header := data[:len(keystoreMagic)+keystoreSaltLen+keystoreNonceLen]
	key, err := pbkdf2.Key(sha256.New, passphrase, salt, pbkdf2Iterations, 32)
	if err != nil {
		return nil, true, err
	}
	defer clear(key)
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, true, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return nil, true, err
	}
	seed, err = gcm.Open(nil, nonce, rest[keystoreSaltLen+keystoreNonceLen:], header)
	if err != nil {
		return nil, true, errors.New("identity: cannot decrypt keystore (wrong passphrase or corrupt file)")
	}
	if len(seed) != ed25519.SeedSize {
		clear(seed)
		return nil, true, errors.New("identity: decrypted keystore has wrong seed size")
	}
	return seed, true, nil
}

// createKeystoreFile writes a brand-new keystore O_EXCL relative
// to the pinned parent fd (never clobber a key another process
// just created, never follow a substituted symlink), fsyncs file
// + parent dir, and unlinks the partial file (relative to the
// same pinned fd) on any failure so a crash mid-create does not
// brick the next startup with a zero-length seed.
func createKeystoreFile(parent *os.File, base string, seed []byte, passphrase string) error {
	data, err := encodeKeystore(seed, passphrase)
	if err != nil {
		return err
	}
	fd, err := unix.Openat(int(parent.Fd()), base,
		unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return err
	}
	f := os.NewFile(uintptr(fd), base)
	ok := false
	defer func() {
		f.Close()
		if !ok {
			unix.Unlinkat(int(parent.Fd()), base, 0)
		}
	}()
	// Explicit fchmod after create (gate LOW): the create mode is
	// masked by umask, so under umask 0777 the seed would be created
	// 0000 — unreadable by its non-root owner on the next startup,
	// bricking the node. fchmod on the open descriptor sets exactly
	// 0600 regardless of umask, before any seed bytes are written.
	if err := f.Chmod(0o600); err != nil {
		return err
	}
	if _, err := f.Write(data); err != nil {
		return err
	}
	if err := f.Sync(); err != nil {
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	if err := syncParentDir(parent); err != nil {
		return err
	}
	ok = true
	return nil
}

// writeKeystoreAtomic replaces an existing keystore (plaintext ->
// encrypted migration) via a temp file created O_EXCL in the
// pinned parent dir + renameat within it, with fsyncs on both
// sides of the rename. No step resolves a path, so a component
// swapped for a symlink meanwhile cannot redirect the write.
func writeKeystoreAtomic(parent *os.File, base, path string, seed []byte, passphrase string) error {
	data, err := encodeKeystore(seed, passphrase)
	if err != nil {
		return err
	}
	var tmp *os.File
	var tmpName string
	for attempt := 0; attempt < 100; attempt++ {
		var suffix [8]byte
		if _, err := rand.Read(suffix[:]); err != nil {
			return err
		}
		tmpName = fmt.Sprintf(".identity-%x.tmp", suffix)
		fd, err := unix.Openat(int(parent.Fd()), tmpName,
			unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
		if errors.Is(err, os.ErrExist) {
			continue
		}
		if err != nil {
			return err
		}
		tmp = os.NewFile(uintptr(fd), tmpName)
		break
	}
	if tmp == nil {
		return errors.New("identity: cannot create migration temp file")
	}
	ok := false
	defer func() {
		tmp.Close()
		if !ok {
			unix.Unlinkat(int(parent.Fd()), tmpName, 0)
		}
	}()
	if err := tmp.Chmod(0o600); err != nil {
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
	// Refuse to rename over a name that became a symlink meanwhile
	// (renameat would replace the link itself, not its target, but
	// the operator's seed name pointing elsewhere is a stop sign).
	if fd, err := unix.Openat(int(parent.Fd()), base,
		unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0); err != nil {
		if errors.Is(err, unix.ELOOP) {
			return fmt.Errorf("identity: %s became a symlink, refusing migration", path)
		}
		if !errors.Is(err, os.ErrNotExist) {
			return err
		}
	} else {
		unix.Close(fd)
	}
	if err := unix.Renameat(int(parent.Fd()), tmpName, int(parent.Fd()), base); err != nil {
		return err
	}
	ok = true
	return syncParentDir(parent)
}

// Sign signs msg with the identity key (provider statements, gossip).
func (id *Identity) Sign(msg []byte) []byte { return ed25519.Sign(id.priv, msg) }

// PrivateKey exposes a COPY of the key for the libp2p host
// constructor only. Callers must not log or persist it anywhere else,
// and mutating the copy cannot affect this identity (M8).
func (id *Identity) PrivateKey() ed25519.PrivateKey {
	return append(ed25519.PrivateKey(nil), id.priv...)
}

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
	b, _ := PeerIDBytes(id.pub) // pub is well-formed by construction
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
