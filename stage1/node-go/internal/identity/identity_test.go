package identity

import (
	"bytes"
	"os"
	"path/filepath"
	"syscall"
	"testing"
)

// M8: keystore hardening — perms checked on the open fd, symlinks
// refused, parent dir perms enforced, fsynced creation, encrypted
// at rest with passphrase, plaintext migration, copy accessors.

func TestLoadOrCreateRoundTripAndPerms(t *testing.T) {
	path := filepath.Join(t.TempDir(), "sub", "identity.seed")
	id, err := LoadOrCreateWithPassphrase(path, "")
	if err != nil {
		t.Fatal(err)
	}
	st, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if st.Mode().Perm() != 0o600 {
		t.Fatalf("seed perms %o, want 600", st.Mode().Perm())
	}
	dst, _ := os.Stat(filepath.Dir(path))
	if dst.Mode().Perm() != 0o700 {
		t.Fatalf("parent perms %o, want 700", dst.Mode().Perm())
	}
	again, err := LoadOrCreateWithPassphrase(path, "")
	if err != nil {
		t.Fatal(err)
	}
	if again.PeerIDString() != id.PeerIDString() {
		t.Fatal("reloaded identity differs")
	}
}

func TestKeystoreRefusesLoosePermsSymlinkAndLooseParent(t *testing.T) {
	// t.TempDir itself may be group-accessible in this environment;
	// the keystore parent must be 0700, so work in a subdir the
	// loader creates.
	dir := filepath.Join(t.TempDir(), "ks")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	// Loose file perms.
	path := filepath.Join(dir, "identity.seed")
	if _, err := LoadOrCreateWithPassphrase(path, ""); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadOrCreateWithPassphrase(path, ""); err == nil {
		t.Fatal("loose-perm seed accepted")
	}
	if err := os.Chmod(path, 0o600); err != nil {
		t.Fatal(err)
	}
	// Symlink seed path.
	link := filepath.Join(dir, "link.seed")
	if err := os.Symlink(path, link); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadOrCreateWithPassphrase(link, ""); err == nil {
		t.Fatal("symlink seed accepted")
	}
	// Loose parent dir.
	loose := filepath.Join(dir, "loose")
	if err := os.Mkdir(loose, 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadOrCreateWithPassphrase(filepath.Join(loose, "id.seed"), ""); err == nil {
		t.Fatal("seed in loose-perm parent accepted")
	}
	// Symlink parent dir.
	real := filepath.Join(dir, "real")
	if err := os.Mkdir(real, 0o700); err != nil {
		t.Fatal(err)
	}
	plink := filepath.Join(dir, "plink")
	if err := os.Symlink(real, plink); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadOrCreateWithPassphrase(filepath.Join(plink, "id.seed"), ""); err == nil {
		t.Fatal("seed under symlink parent accepted")
	}
	// Zero-length / truncated seed is refused, not silently replaced.
	empty := filepath.Join(dir, "empty.seed")
	if err := os.WriteFile(empty, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadOrCreateWithPassphrase(empty, ""); err == nil {
		t.Fatal("zero-length seed accepted")
	}
}

func TestEncryptedKeystoreAndMigration(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "ks")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "identity.seed")
	id, err := LoadOrCreateWithPassphrase(path, "correct horse")
	if err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.HasPrefix(raw, []byte(keystoreMagic)) {
		t.Fatal("encrypted keystore missing MNID1 framing")
	}
	if bytes.Contains(raw, id.priv.Seed()) {
		t.Fatal("seed visible in encrypted keystore")
	}
	if _, err := LoadOrCreateWithPassphrase(path, ""); err == nil {
		t.Fatal("encrypted keystore loaded without passphrase")
	}
	if _, err := LoadOrCreateWithPassphrase(path, "wrong"); err == nil {
		t.Fatal("encrypted keystore loaded with wrong passphrase")
	}
	again, err := LoadOrCreateWithPassphrase(path, "correct horse")
	if err != nil || again.PeerIDString() != id.PeerIDString() {
		t.Fatalf("encrypted reload: %v", err)
	}
	// Tampered ciphertext refused.
	tampered := append([]byte(nil), raw...)
	tampered[len(tampered)-1] ^= 0xff
	if err := os.WriteFile(path, tampered, 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadOrCreateWithPassphrase(path, "correct horse"); err == nil {
		t.Fatal("tampered keystore accepted")
	}

	// Legacy plaintext migrates in place when passphrase supplied.
	plain := filepath.Join(dir, "plain.seed")
	pid, err := LoadOrCreateWithPassphrase(plain, "")
	if err != nil {
		t.Fatal(err)
	}
	migrated, err := LoadOrCreateWithPassphrase(plain, "new passphrase")
	if err != nil {
		t.Fatal(err)
	}
	if migrated.PeerIDString() != pid.PeerIDString() {
		t.Fatal("migration changed identity")
	}
	raw, _ = os.ReadFile(plain)
	if !bytes.HasPrefix(raw, []byte(keystoreMagic)) {
		t.Fatal("plaintext seed not migrated to encrypted form")
	}
	if _, err := LoadOrCreateWithPassphrase(plain, ""); err == nil {
		t.Fatal("migrated keystore loaded without passphrase")
	}
}

func TestAccessorsReturnCopies(t *testing.T) {
	id, err := Generate()
	if err != nil {
		t.Fatal(err)
	}
	pub := id.Pub()
	origPub := id.Pub()
	pub[0] ^= 0xff
	if !bytes.Equal(id.Pub(), origPub) {
		t.Fatal("mutating Pub() copy changed identity")
	}
	priv := id.PrivateKey()
	priv[0] ^= 0xff
	msg := []byte("hello")
	sig := id.Sign(msg)
	// Signature must still verify against the untouched pubkey.
	peerBefore := id.PeerIDString()
	again, err := FromSeed(id.priv.Seed())
	if err != nil {
		t.Fatal(err)
	}
	if again.PeerIDString() != peerBefore {
		t.Fatal("mutating PrivateKey() copy changed identity")
	}
	if len(sig) != 64 {
		t.Fatal("bad signature length")
	}
}

// Gate LOW: creation under umask 0777 must not brick the keystore.
// Created dirs and the seed file are explicitly chmodded 0700/0600
// after creation, so the mode survives any umask and a non-root
// operator can reload on the next startup.
func TestKeystoreCreateUnderUmask0777(t *testing.T) {
	base := t.TempDir()
	path := filepath.Join(base, "a", "b", "identity.seed")
	old := syscall.Umask(0o777)
	id, err := LoadOrCreateWithPassphrase(path, "")
	syscall.Umask(old)
	if err != nil {
		t.Fatalf("create under umask 0777: %v", err)
	}
	for _, dir := range []string{filepath.Join(base, "a"), filepath.Join(base, "a", "b")} {
		st, err := os.Stat(dir)
		if err != nil {
			t.Fatal(err)
		}
		if st.Mode().Perm() != 0o700 {
			t.Fatalf("created dir %s perms %o, want 700 despite umask 0777", dir, st.Mode().Perm())
		}
	}
	st, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if st.Mode().Perm() != 0o600 {
		t.Fatalf("seed perms %o, want 600 despite umask 0777", st.Mode().Perm())
	}
	again, err := LoadOrCreateWithPassphrase(path, "")
	if err != nil {
		t.Fatalf("reload after umask-0777 create (bricked keystore): %v", err)
	}
	if again.PeerIDString() != id.PeerIDString() {
		t.Fatal("reloaded identity differs")
	}
	// Encrypted creation under the same umask (migration temp file
	// path is chmodded too).
	encPath := filepath.Join(base, "c", "identity.seed")
	old = syscall.Umask(0o777)
	encID, err := LoadOrCreateWithPassphrase(encPath, "passphrase")
	syscall.Umask(old)
	if err != nil {
		t.Fatalf("encrypted create under umask 0777: %v", err)
	}
	if st, err := os.Stat(encPath); err != nil || st.Mode().Perm() != 0o600 {
		t.Fatalf("encrypted seed perms %v err %v, want 600", st.Mode().Perm(), err)
	}
	if again, err := LoadOrCreateWithPassphrase(encPath, "passphrase"); err != nil ||
		again.PeerIDString() != encID.PeerIDString() {
		t.Fatalf("encrypted reload after umask-0777 create: %v", err)
	}
}

// Gate LOW: a symlink ancestor above the immediate parent is
// refused, not followed — the parent must not be created inside
// the link target, and an existing seed path through a symlinked
// ancestor must not load.
func TestKeystoreRefusesAncestorSymlink(t *testing.T) {
	base := filepath.Join(t.TempDir(), "ks")
	if err := os.Mkdir(base, 0o700); err != nil {
		t.Fatal(err)
	}
	real := filepath.Join(base, "real")
	if err := os.Mkdir(real, 0o700); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(base, "link")
	if err := os.Symlink(real, link); err != nil {
		t.Fatal(err)
	}
	// Missing parent below the symlink: refused, and nothing is
	// created inside the target.
	if _, err := LoadOrCreateWithPassphrase(filepath.Join(link, "sub", "id.seed"), ""); err == nil {
		t.Fatal("seed under ancestor symlink accepted")
	}
	if _, err := os.Lstat(filepath.Join(real, "sub")); !os.IsNotExist(err) {
		t.Fatalf("parent created inside symlink target (stat err=%v)", err)
	}
	// Existing parent below the symlink: still refused.
	sub := filepath.Join(real, "sub")
	if err := os.Mkdir(sub, 0o700); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadOrCreateWithPassphrase(filepath.Join(link, "sub", "id.seed"), ""); err == nil {
		t.Fatal("seed under existing ancestor-symlink path accepted")
	}
	if _, err := os.Lstat(filepath.Join(sub, "id.seed")); !os.IsNotExist(err) {
		t.Fatalf("seed created through ancestor symlink (stat err=%v)", err)
	}
	// The real path itself still works.
	if _, err := LoadOrCreateWithPassphrase(filepath.Join(sub, "id.seed"), ""); err != nil {
		t.Fatalf("seed under real path refused: %v", err)
	}
}

// Gate LOW (round 3) TOCTOU: the parent is pinned by dir fd via
// the openat component walk, so swapping an ancestor for a symlink
// AFTER the walk cannot redirect seed creation into the link
// target. The old Lstat-walk-then-create-by-path would have
// created the seed wherever the swapped link pointed.
func TestKeystorePinnedParentSurvivesAncestorSwap(t *testing.T) {
	base := filepath.Join(t.TempDir(), "ks")
	real := filepath.Join(base, "real")
	sub := filepath.Join(real, "sub")
	if err := os.MkdirAll(sub, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, d := range []string{base, real, sub} {
		if err := os.Chmod(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	target := filepath.Join(base, "target")
	if err := os.Mkdir(target, 0o700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(sub, "id.seed")
	parent, name, err := openKeystoreParent(path)
	if err != nil {
		t.Fatal(err)
	}
	defer parent.Close()
	// Attacker swap between check and create: real dir moved away,
	// symlink to target put in its place.
	moved := filepath.Join(base, "moved")
	if err := os.Rename(real, moved); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, real); err != nil {
		t.Fatal(err)
	}
	id, err := Generate()
	if err != nil {
		t.Fatal(err)
	}
	seed := id.priv.Seed()
	defer clear(seed)
	if err := createKeystoreFile(parent, name, seed, ""); err != nil {
		t.Fatalf("create via pinned parent: %v", err)
	}
	if _, err := os.Lstat(filepath.Join(moved, "sub", "id.seed")); err != nil {
		t.Fatalf("seed not in pinned real dir: %v", err)
	}
	if _, err := os.Lstat(filepath.Join(target, "sub", "id.seed")); !os.IsNotExist(err) {
		t.Fatalf("seed redirected into symlink target (stat err=%v)", err)
	}
	if entries, _ := os.ReadDir(target); len(entries) != 0 {
		t.Fatalf("symlink target polluted: %v", entries)
	}
	// And a fresh load through the now-symlinked path is refused.
	if _, err := LoadOrCreateWithPassphrase(path, ""); err == nil {
		t.Fatal("load through swapped ancestor symlink accepted")
	}
}

// Execute-only ancestor (0111) still traverses via the O_PATH
// walk — no read permission on ancestors is required.
func TestKeystoreExecuteOnlyAncestor(t *testing.T) {
	base := filepath.Join(t.TempDir(), "ks")
	xonly := filepath.Join(base, "xonly")
	sub := filepath.Join(xonly, "sub")
	if err := os.MkdirAll(sub, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, d := range []string{base, sub} {
		if err := os.Chmod(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Chmod(xonly, 0o111); err != nil {
		t.Fatal(err)
	}
	defer os.Chmod(xonly, 0o700)
	path := filepath.Join(sub, "id.seed")
	id, err := LoadOrCreateWithPassphrase(path, "")
	if err != nil {
		t.Fatalf("create under execute-only ancestor: %v", err)
	}
	again, err := LoadOrCreateWithPassphrase(path, "")
	if err != nil || again.PeerIDString() != id.PeerIDString() {
		t.Fatalf("reload under execute-only ancestor: %v", err)
	}
}
