package slicestore

// HaveSource: signed provider statements built from actually-held
// ranges. The store alone does not know the node's identity or
// listen addrs, so the binary injects them via SetHaveIdentity
// after host construction; until then HaveStatement answers
// NOT_HAVE honestly.
//
// Statements are cached per artifact and rebuilt only when held
// ranges change, the advertised addrs change, or expiry approaches
// — a remote /have flood therefore cannot force signing or disk
// writes per request. Seq is monotonic per artifact across
// restarts via the persisted have-seq file, written only on
// rebuild (never per request).

import (
	"context"
	"encoding/binary"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/statement"
)

// SetHaveIdentity wires the identity/addrs/payout used to sign
// provider statements. addrs is called on each HaveStatement (cheap
// cache-key check) so relay/listen addr changes are picked up.
// payout may be nil.
func (s *Store) SetHaveIdentity(id *identity.Identity, addrs func() []string, payout []byte) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.haveID = id
	s.haveAddrs = addrs
	s.havePayout = append([]byte(nil), payout...)
	for _, a := range s.artifacts {
		a.haveCache = nil
	}
}

// HaveStatement implements transport.HaveSource.
func (s *Store) HaveStatement(ctx context.Context, artifactID []byte) ([]byte, bool) {
	if len(artifactID) != 32 || ctx.Err() != nil {
		return nil, false
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.haveID == nil {
		return nil, false
	}
	a, ok := s.artifacts[[32]byte(artifactID)]
	if !ok {
		return nil, false
	}
	var addrs []string
	if s.haveAddrs != nil {
		addrs = s.haveAddrs()
	}
	if len(addrs) > statement.MaxAddrs {
		addrs = addrs[:statement.MaxAddrs]
	}
	ranges := heldRangesLocked(a)
	// A statement may claim a subset of held ranges (honest), never
	// a superset. Fragmented holdings over the range cap claim the
	// first MaxRanges ranges in (file, lo) order.
	if len(ranges) > statement.MaxRanges {
		ranges = ranges[:statement.MaxRanges]
	}
	key := haveCacheKey(addrs, ranges)
	now := time.Now()
	if a.haveCache != nil && a.haveCacheKey == key &&
		a.haveExpires-now.Unix() > 3600 {
		return append([]byte(nil), a.haveCache...), true
	}
	seq := a.seq + 1
	if uint64(now.Unix()) > seq {
		seq = uint64(now.Unix())
	}
	envelope, err := statement.Build(s.haveID, artifactID, ranges, addrs,
		s.havePayout, seq, statement.RecordTTLSeconds*time.Second, now)
	if err != nil {
		return nil, false
	}
	a.seq = seq
	a.haveCache = envelope
	a.haveCacheKey = key
	a.haveExpires = now.Unix() + statement.RecordTTLSeconds
	// Persist seq best-effort (quota/fence failure must not break
	// serving; worst case a restart reuses a seq and gossip replay
	// limiting ignores one re-announce).
	seqPath := filepath.Join(s.artifactDir(a.id), "have-seq")
	var buf [8]byte
	binary.BigEndian.PutUint64(buf[:], seq)
	if s.quotaAllows(writeDelta(seqPath, 8)) {
		_ = s.atomicWrite(seqPath, buf[:])
	}
	return append([]byte(nil), envelope...), true
}

func haveCacheKey(addrs []string, ranges []statement.Range) string {
	sorted := append([]string(nil), addrs...)
	sort.Strings(sorted)
	var b strings.Builder
	b.WriteString(strings.Join(sorted, ","))
	b.WriteByte('|')
	for _, r := range ranges {
		b.WriteString(strconv.FormatUint(r.File, 10))
		b.WriteByte(':')
		b.WriteString(strconv.FormatUint(r.Lo, 10))
		b.WriteByte('-')
		b.WriteString(strconv.FormatUint(r.Hi, 10))
		b.WriteByte(',')
	}
	return b.String()
}
