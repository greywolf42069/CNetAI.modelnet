package slicestore

// HaveSource: signed provider statements built from actually-held
// ranges. The store alone does not know the node's identity or
// listen addrs, so the binary injects them via SetHaveIdentity
// after host construction; until then HaveStatement answers
// NOT_HAVE honestly.
//
// Verify-on-announce (v0.6 audit M4): a statement is signed only
// over ranges whose leaves were re-read and proof-verified on
// disk immediately before signing; leaves that fail are dropped
// from the held index and quarantined, never claimed. A remote
// /have flood cannot force that work per request: verification
// runs at most once per haveVerifyInterval per artifact, and
// between verifications the cached envelope is served (held-range
// changes invalidate the cache immediately, and serve-time
// corruption detection does too). Residual window, stated
// plainly: a leaf corrupted after verification can be claimed by
// the cached envelope for up to haveVerifyInterval; the next
// verification drops it before any new signature. Seq is
// monotonic per artifact across restarts via the persisted
// have-seq file, written only on rebuild (never per request).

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

// haveVerifyInterval bounds verify-on-announce disk work per
// artifact (M4 flood fence). A var so tests can force reverify.
var haveVerifyInterval = time.Minute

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
		a.haveVerifiedAt = 0
	}
}

type claimedLeaf struct {
	file, leaf uint64
	gen        uint64
}

// HaveStatement implements transport.HaveSource.
func (s *Store) HaveStatement(ctx context.Context, artifactID []byte) ([]byte, bool) {
	if len(artifactID) != 32 || ctx.Err() != nil {
		return nil, false
	}
	now := time.Now()

	// Snapshot under lock; disk verification happens unlocked so
	// a large held set does not block stores/serves.
	s.mu.Lock()
	if s.haveID == nil {
		s.mu.Unlock()
		return nil, false
	}
	a, ok := s.artifacts[[32]byte(artifactID)]
	if !ok {
		s.mu.Unlock()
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
	verifiedRecently := a.haveVerifiedAt != 0 &&
		now.UnixNano()-a.haveVerifiedAt < int64(haveVerifyInterval)
	if a.haveCache != nil && a.haveCacheKey == key &&
		a.haveExpires-now.Unix() > 3600 && verifiedRecently {
		env := append([]byte(nil), a.haveCache...)
		s.mu.Unlock()
		return env, true
	}
	// Snapshot the claimed leaves + generations + memProofs for
	// unlocked verification.
	var claimed []claimedLeaf
	memProofs := map[claimedLeaf][][]byte{}
	for _, r := range ranges {
		fs := a.files[r.File]
		for li := r.Lo; li < r.Hi; li++ {
			cl := claimedLeaf{file: r.File, leaf: li, gen: fs.gen}
			claimed = append(claimed, cl)
			if p := fs.memProofs[li]; p != nil {
				cp := make([][]byte, len(p))
				for i, h := range p {
					cp[i] = append([]byte(nil), h...)
				}
				memProofs[cl] = cp
			}
		}
	}
	manifest := a.manifest
	adir := s.artifactDir(a.id)
	s.mu.Unlock()

	// Verify-on-announce (M4): every claimed leaf re-read +
	// proof-verified before it may be signed over.
	corrupt := map[claimedLeaf]bool{}
	for _, cl := range claimed {
		if ctx.Err() != nil {
			return nil, false
		}
		if _, _, ok := s.readVerifiedLeaf(adir, manifest.Files[cl.file],
			memProofs[cl], cl.file, cl.leaf); !ok {
			corrupt[cl] = true
		}
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	cur, ok := s.artifacts[a.id]
	if !ok || cur != a || s.haveID == nil {
		return nil, false
	}
	// Drop corrupt leaves from the held index before signing —
	// generation-checked, so a leaf repaired concurrently (gen
	// moved) is neither dropped nor claimed this round; it is
	// re-verified next announce.
	dropped := false
	for cl := range corrupt {
		fs := a.files[cl.file]
		if fs.gen != cl.gen || !fs.held.has(cl.leaf) {
			continue
		}
		fs.held.clear(cl.leaf)
		fs.heldCount--
		fs.gen++
		delete(fs.memProofs, cl.leaf)
		s.report.LeavesQuarantined++
		leavesDir := filepath.Join(fileDir(adir, cl.file), "leaves")
		s.quarantineLeaf(adir, leavesDir, strconv.FormatUint(cl.leaf, 10))
		dropped = true
	}
	if dropped {
		a.haveCache = nil
	}
	a.haveVerifiedAt = now.UnixNano()
	// Claim exactly the verified subset, intersected with what is
	// still held: leaves stored during verification are not
	// claimed until the next announce (subset is honest).
	ranges = verifiedRanges(a, claimed, corrupt)
	if len(ranges) > statement.MaxRanges {
		ranges = ranges[:statement.MaxRanges]
	}
	key = haveCacheKey(addrs, ranges)
	if a.haveCache != nil && a.haveCacheKey == key &&
		a.haveExpires-now.Unix() > 3600 {
		// Re-verified clean and nothing changed: cached envelope
		// stands, no re-sign, no seq burn.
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

// verifiedRanges coalesces claimed-minus-corrupt leaves that are
// still held into ranges. Caller holds s.mu.
func verifiedRanges(a *artifact, claimed []claimedLeaf,
	corrupt map[claimedLeaf]bool) []statement.Range {
	var out []statement.Range
	for _, cl := range claimed {
		if corrupt[cl] || !a.files[cl.file].held.has(cl.leaf) {
			continue
		}
		if n := len(out); n > 0 && out[n-1].File == cl.file && out[n-1].Hi == cl.leaf {
			out[n-1].Hi++
		} else {
			out = append(out, statement.Range{File: cl.file, Lo: cl.leaf, Hi: cl.leaf + 1})
		}
	}
	return out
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
