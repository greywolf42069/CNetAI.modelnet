//go:build !linux

package identity

import "golang.org/x/sys/unix"

// dirOpenFlags on non-Linux unix has no O_PATH: O_RDONLY pins the
// directory inode the same way, but execute-only ancestors and
// umask-0777-created 0000 dirs need the chmod-by-name fallback in
// openKeystoreParent.
const dirOpenFlags = unix.O_RDONLY | unix.O_DIRECTORY | unix.O_NOFOLLOW | unix.O_CLOEXEC
