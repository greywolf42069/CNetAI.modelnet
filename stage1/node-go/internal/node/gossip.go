package node

import (
	"bytes"
	"context"
	"crypto/sha256"
	"fmt"
	"sync"
	"time"

	pubsub "github.com/libp2p/go-libp2p-pubsub"
	"github.com/libp2p/go-libp2p/core/host"
	"github.com/libp2p/go-libp2p/core/peer"

	"modelnet/node-go/internal/records"
	"modelnet/node-go/internal/statement"
	"modelnet/node-go/internal/transport"
)

// Gossip is Gossipsub with StrictSign (TRANSPORT.md §1/§3): messages
// are signed by the originating PeerId and verified before
// forwarding. Topics join lazily via Topic().
//
// Validate-before-forward is real for /modelnet/1/have: the payload
// is a signed provider statement, verified (signature, expiry,
// schema) by the topic validator, and the statement's peer must be
// the message originator — a peer cannot gossip someone else's
// statement as its own hint. The validator is stateful (LOW):
// exact-envelope replays and stale/equal-seq re-injections are
// Ignored (not forwarded, no peer-score penalty for honest
// republish), and accepted /have messages are rate-limited per
// originator and globally, with bounded state. The per-peer limit
// is checked BEFORE the global limit and neither window is charged
// for a message the other rejects (gate F4): one peer flooding past
// its own 30/min cannot burn the shared 600/min window with Ignored
// messages and silence honest peers node-wide. Other topics (jobs,
// epoch, challenges, manifest-announce) have no pinned payload
// schema yet, so they get size caps only; their validators land
// with their schemas (SPEC §3.3) and are listed as stubs in README.
// Peer scoring beyond this remains a follow-up (TRANSPORT.md §6).
//
// Passive discovery index (GO-2024-3218 fallback, TRANSPORT.md §6):
// the node subscribes to /modelnet/1/have at construction and every
// statement the validator Accepts is indexed into the same capped,
// diversity-evicting records.Store the DHT admission path uses
// (per-key 64, per-peer 512 keys, global bounds, expiry pruning).
// Gossip is therefore a second discovery path, not just a hint:
// merged lookup (discovery.go) answers from this index when the DHT
// is empty, times out, or returns only unverifiable records, so
// kad-dht censorship alone cannot hide a gossiping provider.
// Indexing is best-effort under the caps — a statement the capped
// store refuses (full bucket, eviction budget) is still forwarded;
// local index pressure must not become a gossip penalty.
type Gossip struct {
	ps     *pubsub.PubSub
	topics map[string]*pubsub.Topic
	hostID peer.ID
	have   *haveLimiter
	index  *records.Store // passive /have index (discovery fallback)
	sub    *pubsub.Subscription
}

const maxGossipMessageBytes = 64 * 1024 // statements cap at 64 KiB; others TBD with schema

func NewGossip(ctx context.Context, h host.Host) (*Gossip, error) {
	ps, err := pubsub.NewGossipSub(ctx, h,
		pubsub.WithMessageSignaturePolicy(pubsub.StrictSign),
		pubsub.WithMaxMessageSize(maxGossipMessageBytes),
	)
	if err != nil {
		return nil, fmt.Errorf("node: gossipsub: %w", err)
	}
	g := &Gossip{ps: ps, topics: map[string]*pubsub.Topic{}, hostID: h.ID(),
		have: newHaveLimiter(), index: records.NewStore()}
	// Validator must be registered before joining the topic. On
	// Accept the statement is indexed (passive discovery fallback);
	// replay/stale/rate-ignored messages never reach the index.
	err = ps.RegisterTopicValidator(transport.TopicHave,
		func(_ context.Context, _ peer.ID, msg *pubsub.Message) pubsub.ValidationResult {
			if msg.ReceivedFrom == g.hostID && msg.GetFrom() == g.hostID {
				// Our own publish: verify + index, but bypass the
				// replay/rate limiter. A provider that published
				// before the mesh formed must be able to republish
				// the same envelope or the fallback index on late
				// peers never sees it; receivers' limiters still
				// ignore replays/stale seq on their side. Remote
				// replays of our messages arrive with ReceivedFrom
				// set to the relaying peer and get
				// the full limiter.
				if ValidateHaveMessage(msg.GetFrom(), msg.Data) != pubsub.ValidationAccept {
					return pubsub.ValidationReject
				}
				g.indexHave(msg.GetFrom(), msg.Data)
				return pubsub.ValidationAccept
			}
			result := g.have.validate(msg.GetFrom(), msg.Data, time.Now())
			if result == pubsub.ValidationAccept {
				g.indexHave(msg.GetFrom(), msg.Data)
			}
			return result
		})
	if err != nil {
		return nil, fmt.Errorf("node: have topic validator: %w", err)
	}
	// Subscribe passively from construction: the index only helps
	// if statements were collected before the DHT lookup fails.
	topic, err := g.Topic(transport.TopicHave)
	if err != nil {
		return nil, fmt.Errorf("node: have topic join: %w", err)
	}
	sub, err := topic.Subscribe()
	if err != nil {
		return nil, fmt.Errorf("node: have topic subscribe: %w", err)
	}
	g.sub = sub
	go g.drainHave(ctx, sub)
	return g, nil
}

// ValidateHaveMessage is the /modelnet/1/have admission check,
// factored out for unit tests: payload must be a provider statement
// envelope that verifies, originated by the statement's own peer.
func ValidateHaveMessage(from peer.ID, data []byte) pubsub.ValidationResult {
	stmt, err := statement.Verify(data, time.Time{})
	if err != nil {
		return pubsub.ValidationReject
	}
	if string(stmt.Peer) != string(from) {
		return pubsub.ValidationReject
	}
	return pubsub.ValidationAccept
}

// indexHave admits one validator-accepted /have envelope into the
// capped discovery index. The originator binding is re-checked
// here (statement peer == message originator) so no caller can
// index a third party's statement as gossip; store refusal under
// caps is silent (see type doc).
func (g *Gossip) indexHave(from peer.ID, data []byte) {
	stmt, err := statement.Verify(data, time.Time{})
	if err != nil || !bytes.Equal(stmt.Peer, []byte(from)) {
		return
	}
	_, _ = g.index.Put(data, time.Time{})
}

// drainHave consumes the /have subscription. Accepted messages
// were already indexed by the validator; indexing again here is
// idempotent (equal-seq byte-identical re-put) and covers any
// delivery path that bypasses the validator hook. The goroutine
// ends with the node ctx or Close.
func (g *Gossip) drainHave(ctx context.Context, sub *pubsub.Subscription) {
	for {
		msg, err := sub.Next(ctx)
		if err != nil {
			return
		}
		if msg.GetFrom() == g.hostID {
			continue // own statement: indexed at PublishHave
		}
		g.indexHave(msg.GetFrom(), msg.Data)
	}
}

// HaveIndex is the passive /have discovery index (capped store).
func (g *Gossip) HaveIndex() *records.Store { return g.index }

// IndexedProviders returns live indexed statements claiming one
// §4.2 key — the gossip leg of merged discovery, exposed for
// operators/tests. Verified on admission, expired pruned.
func (g *Gossip) IndexedProviders(key []byte) []*statement.Statement {
	return g.index.ProvidersForKey(key, time.Time{})
}

// Close cancels the /have subscription.
func (g *Gossip) Close() {
	if g.sub != nil {
		g.sub.Cancel()
	}
}

// Topic joins (once) and returns a ModelNet topic handle.
func (g *Gossip) Topic(name string) (*pubsub.Topic, error) {
	if t, ok := g.topics[name]; ok {
		return t, nil
	}
	known := false
	for _, t := range transport.Topics {
		if t == name {
			known = true
		}
	}
	if !known {
		return nil, fmt.Errorf("node: unknown ModelNet topic %q", name)
	}
	t, err := g.ps.Join(name)
	if err != nil {
		return nil, err
	}
	g.topics[name] = t
	return t, nil
}

// PublishHave gossips a signed provider statement envelope on
// /modelnet/1/have. It verifies locally first — never gossip a
// statement our own validator would reject — and refuses statements
// that are not the local peer's (the validator binds originator to
// statement peer, so another peer's statement could never pass).
func (g *Gossip) PublishHave(ctx context.Context, envelope []byte) error {
	stmt, err := statement.Verify(envelope, time.Time{})
	if err != nil {
		return err
	}
	if !bytes.Equal(stmt.Peer, []byte(g.hostID)) {
		return fmt.Errorf("node: refusing to gossip another peer's statement")
	}
	// Index our own statement too: merged lookup then includes us
	// without a DHT round-trip, same as DHT self-records would.
	_, _ = g.index.Put(envelope, time.Time{})
	t, err := g.Topic(transport.TopicHave)
	if err != nil {
		return err
	}
	return t.Publish(ctx, envelope)
}

// haveLimiter is the stateful /have admission state: replay cache,
// per-(peer,artifact) seq high-water mark, and rate windows. All
// maps are bounded; pruning drops expired/oldest entries in batches.
type haveLimiter struct {
	mu       sync.Mutex
	seen     map[[32]byte]time.Time // envelope hash -> first accepted
	seq      map[string]haveSeq     // peer|artifact -> high-water
	perPeer  map[peer.ID]*rateWindow
	global   rateWindow
	maxSeen  int
	maxSeq   int
	maxPeers int
}

type haveSeq struct {
	seq     uint64
	expires uint64
}

type rateWindow struct {
	start time.Time
	count int
}

const (
	havePerPeerPerMinute = 30
	haveGlobalPerMinute  = 600
)

func newHaveLimiter() *haveLimiter {
	return &haveLimiter{
		seen:     map[[32]byte]time.Time{},
		seq:      map[string]haveSeq{},
		perPeer:  map[peer.ID]*rateWindow{},
		maxSeen:  16384,
		maxSeq:   16384,
		maxPeers: 4096,
	}
}

func (l *haveLimiter) validate(from peer.ID, data []byte, now time.Time) pubsub.ValidationResult {
	stmt, err := statement.Verify(data, now)
	if err != nil {
		return pubsub.ValidationReject
	}
	if !bytes.Equal(stmt.Peer, []byte(from)) {
		return pubsub.ValidationReject
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	hash := sha256.Sum256(data)
	if _, replay := l.seen[hash]; replay {
		return pubsub.ValidationIgnore // exact replay: do not re-forward
	}
	seqKey := string(stmt.Peer) + "|" + string(stmt.Artifact)
	if prev, ok := l.seq[seqKey]; ok && stmt.Seq <= prev.seq {
		// Stale or equal-seq (different bytes; identical handled
		// above) re-injection: ignore, never roll census hints back.
		return pubsub.ValidationIgnore
	}
	// Per-peer check FIRST, global second, and charge neither
	// window until both pass (gate F4). Charging the global window
	// before the per-peer check let one PeerId exhaust the shared
	// 600/min budget with messages that were then Ignored for
	// exceeding its own 30/min — silencing every honest peer's
	// /have for the rest of the window, renewably, for free.
	w := l.perPeer[from]
	if w == nil {
		if len(l.perPeer) >= l.maxPeers {
			l.pruneLocked(now)
			if len(l.perPeer) >= l.maxPeers {
				return pubsub.ValidationIgnore
			}
		}
		w = &rateWindow{}
		l.perPeer[from] = w
	}
	if !rateCheck(w, now, havePerPeerPerMinute) {
		return pubsub.ValidationIgnore
	}
	if !rateCheck(&l.global, now, haveGlobalPerMinute) {
		return pubsub.ValidationIgnore
	}
	// Both windows admit: this message will be Accepted, so now —
	// and only now — charge both. The global window therefore
	// counts accepted messages only.
	w.count++
	l.global.count++
	// Accept: record replay/seq state (bounded).
	if len(l.seen) >= l.maxSeen || len(l.seq) >= l.maxSeq {
		l.pruneLocked(now)
	}
	if len(l.seen) < l.maxSeen {
		l.seen[hash] = now
	}
	if len(l.seq) < l.maxSeq {
		l.seq[seqKey] = haveSeq{seq: stmt.Seq, expires: stmt.Expires}
	} else if _, ok := l.seq[seqKey]; ok {
		l.seq[seqKey] = haveSeq{seq: stmt.Seq, expires: stmt.Expires}
	}
	return pubsub.ValidationAccept
}

// rateCheck reports whether w's current minute window admits one
// more message, WITHOUT charging the window (gate F4: check-then-
// charge, so a message rejected by one limit is never counted
// against the other). It rolls an expired window over, which is
// the only state it mutates. The caller charges w.count++ itself
// once every limit has admitted the message.
func rateCheck(w *rateWindow, now time.Time, limit int) bool {
	if now.Sub(w.start) >= time.Minute {
		w.start = now
		w.count = 0
	}
	return w.count < limit
}

// pruneLocked drops expired seq marks, replay entries older than the
// max statement TTL, and stale rate windows. If still over a cap,
// drops oldest replay entries (replay protection degrades gracefully
// under flood instead of growing memory).
func (l *haveLimiter) pruneLocked(now time.Time) {
	nowUnix := now.Unix()
	for k, v := range l.seq {
		if nowUnix >= int64(v.expires) {
			delete(l.seq, k)
		}
	}
	cutoff := now.Add(-statement.RecordTTLSeconds * time.Second)
	for h, t := range l.seen {
		if t.Before(cutoff) {
			delete(l.seen, h)
		}
	}
	for p, w := range l.perPeer {
		if now.Sub(w.start) >= time.Minute {
			delete(l.perPeer, p)
		}
	}
	for len(l.seen) >= l.maxSeen && len(l.seen) > 0 {
		var oldest [32]byte
		var oldestT time.Time
		first := true
		for h, t := range l.seen {
			if first || t.Before(oldestT) {
				oldest, oldestT, first = h, t, false
			}
		}
		delete(l.seen, oldest)
		// Batch: stop once comfortably below cap.
		if len(l.seen) < l.maxSeen-1024 {
			break
		}
	}
}
