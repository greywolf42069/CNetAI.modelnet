package identity

import "golang.org/x/sys/unix"

// dirOpenFlags opens a directory component pinned by fd without
// following symlinks. Linux O_PATH  needs no read permission on the directory — execute-only
// ancestors still traverse — and the fd works as an openat dirfd
// and for fstat. It cannot fsync; syncParentDir reopens ".".
const dirOpenFlags = unix.O_PATH | unix.O_DIRECTORY | unix.O_NOFOLLOW | unix.O_CLOEXEC
