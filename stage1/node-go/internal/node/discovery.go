package node

// Merged provider discovery — the shipped GO-2024-3218 fallback
// (TRANSPORT.md §6). Stock kad-dht has no upstream fix for content
// censorship: Sybil identities positioned near a record key (or an
// eclipsed routing table) can make valid provider records
// unfindable. Discovery therefore has three legs, passive first:
//
//  1. Gossip index: /modelnet/1/have statements the validator
//     Accepted, indexed into the capped diversity store (gossip.go).
//     Subscribing reveals far less interest than asking.
//  2. DHT: stock kad-dht FindProviders, bounded by
//     Config.DiscoveryDHTTimeout so censorship cannot hang lookup.
//  3. Direct solicitation (last resort, artifact known): bounded,
//     diversity-chosen /modelnet/have/1.0.0 queries to already-known
//     peers, only when legs 1+2 return nothing usable.
//
// Legs 1+2 run merged on every lookup: results merge by
// (peer, artifact), highest seq wins, equal-seq ties break by
// smallest envelope bytes (gate M2), capped at the per-key bucket
// size with diversity round-robin selection. DHT empty, timeout,
// error, or only-unverifiable records therefore fall back to gossip
// index results automatically. Every statement from every leg is
// re-verified (signature/expiry/schema) and must claim the queried
// key before use — a censored or lying source wastes time, it
// cannot inject a provider. Solicited answers additionally bind to
// the queried peer (a peer answers for itself, like the gossip
// originator rule) and are indexed under the same caps.
//
// Honest limits (TRANSPORT.md §6): this bounds, not eliminates,
// censorship — it helps only for providers who gossip or answer
// /have, only while the gossip mesh itself is not eclipsed, and
// statements are ≤24h claims, so the index is a freshness-bounded
// cache, not an archive. Possession is still proven by challenges,
// never by discovery.

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"net"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/libp2p/go-libp2p/core/peer"

	"modelnet/node-go/internal/records"
	"modelnet/node-go/internal/statement"
	"modelnet/node-go/internal/transport"
)

// PublishProviderStatement announces this node's own statement on
// every discovery leg available: gossip /have (passive index on
// every subscriber) and, unless disabled, the DHT. Providers must
// gossip for the fallback to find them — publishing only to the
// DHT re-creates the single-path censorship exposure. The
// statement must be the local peer's (both legs enforce it).
func (n *Node) PublishProviderStatement(ctx context.Context, stmt *statement.Statement, envelope []byte) error {
	var errs []error
	if err := n.Gossip.PublishHave(ctx, envelope); err != nil {
		errs = append(errs, fmt.Errorf("gossip have: %w", err))
	}
	if n.DHT != nil {
		if err := n.DHT.PublishStatement(ctx, stmt, envelope); err != nil {
			errs = append(errs, fmt.Errorf("dht publish: %w", err))
		}
	}
	return errors.Join(errs...)
}

// FindProviders is merged discovery for one §4.2 key: DHT and
// gossip index queried and merged (see package comment above).
// Direct solicitation needs an artifactId (the /have protocol
// queries by artifact, and a key is a hash), so key-only lookup
// runs legs 1+2; use FindProvidersForArtifact/ForLeaf for all three.
func (n *Node) FindProviders(ctx context.Context, key []byte) ([]*statement.Statement, error) {
	return n.findMerged(ctx, key, nil, nil)
}

// FindProvidersForArtifact is merged discovery under the artifact
// key (census view), with direct solicitation if DHT+gossip both
// come up empty.
func (n *Node) FindProvidersForArtifact(ctx context.Context, artifactID []byte) ([]*statement.Statement, error) {
	if len(artifactID) != 32 {
		return nil, errors.New("node: artifactId must be 32 bytes")
	}
	return n.findMerged(ctx, statement.ArtifactKey(artifactID), artifactID, nil)
}

// FindProvidersForLeaf is the fetcher's merged one-lookup path:
// range-shard key for the needed leaf, filtered to statements
// actually covering it, solicitation if nothing covering is found.
func (n *Node) FindProvidersForLeaf(ctx context.Context, artifactID []byte,
	fileIndex, leafIndex uint64) ([]*statement.Statement, error) {
	if len(artifactID) != 32 {
		return nil, errors.New("node: artifactId must be 32 bytes")
	}
	if fileIndex >= statement.MaxFilesPerArtifact ||
		leafIndex >= statement.MaxLeavesPerFile {
		return nil, errors.New("node: file/leaf index out of bounds")
	}
	key := statement.RangeKey(artifactID, uint32(fileIndex),
		uint32(leafIndex/statement.ShardLeaves))
	return n.findMerged(ctx, key, artifactID, func(stmt *statement.Statement) bool {
		return stmt.Covers(fileIndex, leafIndex)
	})
}

func (n *Node) findMerged(ctx context.Context, key, artifactID []byte,
	filter func(*statement.Statement) bool) ([]*statement.Statement, error) {
	if len(key) != 32 {
		return nil, errors.New("node: provider key must be 32 bytes")
	}
	// DHT leg in parallel with the (instant) index read; bounded so
	// a censored/slow DHT leg cannot hang the fallback.
	type dhtResult struct {
		found []providerEnvelope
		err   error
	}
	var dhtCh chan dhtResult
	if n.DHT != nil {
		dhtCh = make(chan dhtResult, 1)
		dhtCtx := ctx
		var cancel context.CancelFunc
		if n.cfg.DiscoveryDHTTimeout > 0 {
			dhtCtx, cancel = context.WithTimeout(ctx, n.cfg.DiscoveryDHTTimeout)
		}
		go func() {
			if cancel != nil {
				defer cancel()
			}
			found, err := n.DHT.findProviderEnvelopes(dhtCtx, key)
			dhtCh <- dhtResult{found, err}
		}()
	}
	indexed := n.indexEnvelopes(key)
	var dhtFound []providerEnvelope
	var dhtErr error
	if dhtCh != nil {
		res := <-dhtCh
		dhtFound, dhtErr = res.found, res.err
	}
	if err := ctx.Err(); err != nil {
		return nil, err // caller cancelled: not a fallback case
	}
	merged := mergeProviderEnvelopes(filter, dhtFound, indexed)
	if len(merged) == 0 && artifactID != nil && n.cfg.SolicitationFanout > 0 {
		solicited := n.solicitProviders(ctx, key, artifactID, filter)
		merged = mergeProviderEnvelopes(filter, solicited)
		if err := ctx.Err(); err != nil {
			return nil, err
		}
	}
	if len(merged) > 0 {
		return merged, nil // fallback (or DHT) found providers
	}
	if dhtErr != nil {
		// Nothing found anywhere and the DHT leg failed/timed out:
		// report the failure rather than a false "no providers".
		return nil, fmt.Errorf("node: provider discovery: dht leg failed and gossip/solicitation found nothing: %w", dhtErr)
	}
	return nil, nil
}

// indexEnvelopes reads the gossip index for one key, re-verifying
// every envelope and its key claim (stored bytes are never trusted
// blindly, even our own index).
func (n *Node) indexEnvelopes(key []byte) []providerEnvelope {
	var out []providerEnvelope
	for _, env := range n.Gossip.index.EnvelopesForKey(key, time.Time{}) {
		stmt, err := statement.Verify(env, time.Time{})
		if err != nil || !statementClaimsKey(stmt, key) {
			continue
		}
		out = append(out, providerEnvelope{stmt, env})
	}
	return out
}

// mergeProviderEnvelopes merges verified statements by
// (peer, artifact): highest seq wins, equal-seq smallest envelope
// wins (deterministic, arrival-order independent). The result is
// capped at the per-key bucket size; over-cap selection is
// diversity round-robin (minority diversity groups first) so a
// same-group flood from one leg cannot push diverse providers
// from another leg out of the merged view. Output is sorted by
// peer bytes for determinism.
func mergeProviderEnvelopes(filter func(*statement.Statement) bool,
	lists ...[]providerEnvelope) []*statement.Statement {
	best := map[string]providerEnvelope{}
	for _, list := range lists {
		for _, pe := range list {
			if filter != nil && !filter(pe.stmt) {
				continue
			}
			id := string(pe.stmt.Peer) + "|" + string(pe.stmt.Artifact)
			prev, ok := best[id]
			if !ok || pe.stmt.Seq > prev.stmt.Seq ||
				(pe.stmt.Seq == prev.stmt.Seq && bytes.Compare(pe.envelope, prev.envelope) < 0) {
				best[id] = pe
			}
		}
	}
	all := make([]providerEnvelope, 0, len(best))
	for _, pe := range best {
		all = append(all, pe)
	}
	if len(all) > statement.MaxRecordsPerKey {
		all = diversityCap(all, statement.MaxRecordsPerKey)
	}
	sort.Slice(all, func(i, j int) bool {
		return bytes.Compare(all[i].stmt.Peer, all[j].stmt.Peer) < 0
	})
	out := make([]*statement.Statement, len(all))
	for i, pe := range all {
		out[i] = pe.stmt
	}
	return out
}

// diversityCap selects cap entries by round-robin over diversity
// groups (records.DiversityGroup: payout, else addr prefix, else
// peer-unique), minority groups first, peer-sorted within group.
func diversityCap(all []providerEnvelope, cap int) []providerEnvelope {
	groups := map[string][]providerEnvelope{}
	for _, pe := range all {
		g := records.DiversityGroup(pe.stmt)
		groups[g] = append(groups[g], pe)
	}
	keys := make([]string, 0, len(groups))
	for g, members := range groups {
		sort.Slice(members, func(i, j int) bool {
			return bytes.Compare(members[i].stmt.Peer, members[j].stmt.Peer) < 0
		})
		groups[g] = members
		keys = append(keys, g)
	}
	sort.Slice(keys, func(i, j int) bool {
		if len(groups[keys[i]]) != len(groups[keys[j]]) {
			return len(groups[keys[i]]) < len(groups[keys[j]])
		}
		return keys[i] < keys[j]
	})
	out := make([]providerEnvelope, 0, cap)
	for round := 0; len(out) < cap; round++ {
		progressed := false
		for _, g := range keys {
			if round < len(groups[g]) {
				out = append(out, groups[g][round])
				progressed = true
				if len(out) >= cap {
					break
				}
			}
		}
		if !progressed {
			break
		}
	}
	return out
}

// --- Direct solicitation (last resort) ---

const (
	solicitationQueryTimeout = 15 * time.Second
	// Outbound rate limits: one peer is asked about one artifact at
	// most once a minute (a NOT_HAVE is not re-polled in a loop),
	// and total solicitations are globally bounded. Inbound /have
	// serving is bounded by the handlers' BUSY shedding (64/8).
	solicitationPerPeerArtifactInterval = time.Minute
	solicitationGlobalPerMinute         = 240
	solicitationMaxTracked              = 4096
	// Candidate scan bound: peerstore size is not ours to trust.
	solicitationMaxCandidates = 1024
)

// solicitationLimiter is bounded outbound solicitation state.
type solicitationLimiter struct {
	mu     sync.Mutex
	last   map[string]time.Time // peer|artifact -> last query
	global rateWindow
}

func newSolicitationLimiter() *solicitationLimiter {
	return &solicitationLimiter{last: map[string]time.Time{}}
}

// allow charges one solicitation of peerID for artifactID if both
// the per-(peer,artifact) interval and the global window admit it.
func (l *solicitationLimiter) allow(peerID peer.ID, artifactID []byte, now time.Time) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	if len(l.last) >= solicitationMaxTracked {
		for k, t := range l.last {
			if now.Sub(t) >= solicitationPerPeerArtifactInterval {
				delete(l.last, k)
			}
		}
		if len(l.last) >= solicitationMaxTracked {
			return false
		}
	}
	key := string(peerID) + "|" + string(artifactID)
	if t, ok := l.last[key]; ok && now.Sub(t) < solicitationPerPeerArtifactInterval {
		return false
	}
	if !rateCheck(&l.global, now, solicitationGlobalPerMinute) {
		return false
	}
	l.global.count++
	l.last[key] = now
	return true
}

// solicitProviders queries a bounded, diversity-chosen fanout of
// already-known peers (connected first, then peerstore) over
// /modelnet/have/1.0.0. Answers are verified, bound to the queried
// peer and artifact, must claim the key and pass filter, and are
// indexed under the gossip caps. Individual failures are silent:
// solicitation is a fallback, not a promise.
func (n *Node) solicitProviders(ctx context.Context, key, artifactID []byte,
	filter func(*statement.Statement) bool) []providerEnvelope {
	candidates := n.solicitationCandidates(n.cfg.SolicitationFanout)
	type result struct{ pe providerEnvelope }
	results := make(chan result, len(candidates))
	var wg sync.WaitGroup
	now := time.Now()
	for _, id := range candidates {
		if !n.solicit.allow(id, artifactID, now) {
			continue
		}
		wg.Add(1)
		go func(id peer.ID) {
			defer wg.Done()
			qCtx, cancel := context.WithTimeout(ctx, solicitationQueryTimeout)
			defer cancel()
			status, env, err := n.FetchHave(qCtx, id.String(), artifactID)
			if err != nil || status != transport.StatusOK {
				return
			}
			stmt, err := statement.Verify(env, time.Time{})
			if err != nil ||
				!bytes.Equal(stmt.Peer, []byte(id)) ||
				!bytes.Equal(stmt.Artifact, artifactID) ||
				!statementClaimsKey(stmt, key) ||
				(filter != nil && !filter(stmt)) {
				return
			}
			_, _ = n.Gossip.index.Put(env, time.Time{})
			results <- result{providerEnvelope{stmt, env}}
		}(id)
	}
	wg.Wait()
	close(results)
	var out []providerEnvelope
	for r := range results {
		out = append(out, r.pe)
	}
	return out
}

// solicitationCandidates picks up to fanout known peers, diversity
// round-robin over observed addr prefixes (connected peers first
// within a group), deterministic by peer ID. Self is excluded;
// the candidate scan itself is bounded.
func (n *Node) solicitationCandidates(fanout int) []peer.ID {
	if fanout <= 0 {
		return nil
	}
	connected := map[peer.ID]bool{}
	for _, id := range n.Host.Network().Peers() {
		connected[id] = true
	}
	seen := map[peer.ID]bool{n.Host.ID(): true}
	var ids []peer.ID
	add := func(id peer.ID) {
		if !seen[id] && len(ids) < solicitationMaxCandidates {
			seen[id] = true
			ids = append(ids, id)
		}
	}
	// Connected peers first (no dial cost, known-live), then
	// peerstore peers (bootstrap/relay/peer-exchange contacts with
	// addrs FetchHave can dial).
	connIDs := make([]peer.ID, 0, len(connected))
	for id := range connected {
		connIDs = append(connIDs, id)
	}
	sort.Slice(connIDs, func(i, j int) bool { return connIDs[i] < connIDs[j] })
	for _, id := range connIDs {
		add(id)
	}
	storeIDs := n.Host.Peerstore().Peers()
	sort.Slice(storeIDs, func(i, j int) bool { return storeIDs[i] < storeIDs[j] })
	for _, id := range storeIDs {
		if len(n.Host.Peerstore().Addrs(id)) > 0 {
			add(id)
		}
	}
	// Group by observed addr prefix; peer-unique when unknown.
	groups := map[string][]peer.ID{}
	for _, id := range ids {
		g := n.peerDiversityGroup(id)
		groups[g] = append(groups[g], id)
	}
	keys := make([]string, 0, len(groups))
	for g, members := range groups {
		sort.Slice(members, func(i, j int) bool {
			if connected[members[i]] != connected[members[j]] {
				return connected[members[i]]
			}
			return members[i] < members[j]
		})
		groups[g] = members
		keys = append(keys, g)
	}
	sort.Strings(keys)
	var out []peer.ID
	for round := 0; len(out) < fanout; round++ {
		progressed := false
		for _, g := range keys {
			if round < len(groups[g]) {
				out = append(out, groups[g][round])
				progressed = true
				if len(out) >= fanout {
					break
				}
			}
		}
		if !progressed {
			break
		}
	}
	return out
}

// peerDiversityGroup is the addr-prefix group of a known peer from
// its connection/peerstore addrs (/24 v4, /64 v6), else peer-unique.
func (n *Node) peerDiversityGroup(id peer.ID) string {
	var addrStrs []string
	for _, conn := range n.Host.Network().ConnsToPeer(id) {
		addrStrs = append(addrStrs, conn.RemoteMultiaddr().String())
	}
	for _, a := range n.Host.Peerstore().Addrs(id) {
		addrStrs = append(addrStrs, a.String())
	}
	for _, a := range addrStrs {
		parts := strings.Split(a, "/")
		for i := 0; i+1 < len(parts); i++ {
			switch parts[i] {
			case "ip4":
				if ip := net.ParseIP(parts[i+1]); ip != nil && ip.To4() != nil {
					return "ip4:" + ip.Mask(net.CIDRMask(24, 32)).String() + "/24"
				}
			case "ip6":
				if ip := net.ParseIP(parts[i+1]); ip != nil && ip.To4() == nil {
					return "ip6:" + ip.Mask(net.CIDRMask(64, 128)).String() + "/64"
				}
			}
		}
	}
	return "peer:" + string(id)
}
