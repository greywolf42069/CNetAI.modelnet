package node

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"time"

	"github.com/libp2p/go-libp2p"
	"github.com/libp2p/go-libp2p/core/crypto"
	"github.com/libp2p/go-libp2p/core/host"
	"github.com/libp2p/go-libp2p/core/network"
	"github.com/libp2p/go-libp2p/core/peer"
	"github.com/libp2p/go-libp2p/core/protocol"
	"github.com/libp2p/go-libp2p/p2p/discovery/mdns"
	rcmgr "github.com/libp2p/go-libp2p/p2p/host/resource-manager"
	"github.com/libp2p/go-libp2p/p2p/muxer/yamux"
	"github.com/libp2p/go-libp2p/p2p/net/connmgr"
	"github.com/libp2p/go-libp2p/p2p/protocol/circuitv2/relay"
	"github.com/libp2p/go-libp2p/p2p/security/noise"
	quic "github.com/libp2p/go-libp2p/p2p/transport/quic"
	"github.com/libp2p/go-libp2p/p2p/transport/tcp"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/statement"
	"modelnet/node-go/internal/transport"
)

// Node is a running ModelNet host: libp2p host + application stream
// handlers + DHT + gossip (see dht.go, gossip.go). Skeleton scope:
// construction and wiring are real; provider/job/epoch logic is not
// here (SPEC §5 lanes), and no NAT traversal has been measured
// between real machines — that is the Lane 3 done-criterion, still owed.
type Node struct {
	Host     host.Host
	Identity *identity.Identity
	Handlers *transport.Handlers
	DHT      *KadDHT
	Gossip   *Gossip

	cfg     Config
	ctx     context.Context // node-lifetime ctx; stream handlers derive from it (never Background)
	cancel  context.CancelFunc
	mdnsSvc interface{ Close() error }
	solicit *solicitationLimiter // outbound /have solicitation rate limits (discovery.go)
}

// New builds the host per TRANSPORT.md §1: Ed25519 identity, TCP+QUIC,
// Noise XX (/noise), yamux (/yamux/1.0.0), identify + ping (stock,
// on by default), NAT ladder per cfg.NAT. It registers the three
// application stream handlers, starts the private Kademlia DHT and
// Gossipsub, and dials bootstrap peers (best-effort: a dead bootstrap
// is not fatal, SPEC §3.2).
func New(ctx context.Context, id *identity.Identity, cfg Config, handlers *transport.Handlers) (*Node, error) {
	cfg = cfg.withDefaults()
	if handlers == nil {
		handlers = &transport.Handlers{}
	}
	priv, err := crypto.UnmarshalEd25519PrivateKey(id.PrivateKey())
	if err != nil {
		return nil, fmt.Errorf("node: identity key: %w", err)
	}
	// Sanity: the libp2p-derived PeerId must equal our stdlib-derived
	// one, or records and connections would disagree about who we are.
	libp2pID, err := peer.IDFromPublicKey(priv.GetPublic())
	if err != nil {
		return nil, fmt.Errorf("node: PeerId derivation: %w", err)
	}
	if libp2pID.String() != id.PeerIDString() {
		return nil, fmt.Errorf("node: PeerId mismatch libp2p=%s stdlib=%s", libp2pID, id.PeerIDString())
	}

	// Explicit resource fences (M7): libp2p's defaults exist but are
	// tuned for IPFS-scale peers (512 streams/peer). Ours cap
	// per-peer and per-ModelNet-protocol streams/connections/memory,
	// plus a connection-manager high-water mark.
	resourceMgr, err := newResourceManager()
	if err != nil {
		return nil, fmt.Errorf("node: resource manager: %w", err)
	}
	lowWater := cfg.MaxConnections * 5 / 6
	if lowWater < 1 {
		lowWater = 1
	}
	connMgr, err := connmgr.NewConnManager(lowWater, cfg.MaxConnections,
		connmgr.WithGracePeriod(time.Minute))
	if err != nil {
		return nil, fmt.Errorf("node: connection manager: %w", err)
	}

	opts := []libp2p.Option{
		libp2p.Identity(priv),
		libp2p.ResourceManager(resourceMgr),
		libp2p.ConnectionManager(connMgr),
		libp2p.ListenAddrStrings(cfg.ListenAddrs...),
		libp2p.Transport(tcp.NewTCPTransport),
		libp2p.Transport(quic.NewTransport),
		libp2p.Security(noise.ID, noise.New),
		libp2p.Muxer(yamux.ID, yamux.DefaultTransport),
		libp2p.UserAgent(cfg.UserAgent),
		libp2p.Ping(true),
	}
	if cfg.NAT.EnableRelayClient {
		opts = append(opts, libp2p.EnableRelay())
		if len(cfg.NAT.StaticRelays) > 0 {
			relays, err := parseAddrInfos(cfg.NAT.StaticRelays)
			if err != nil {
				return nil, err
			}
			opts = append(opts, libp2p.EnableAutoRelayWithStaticRelays(relays))
		}
		// Without static relays, AutoRelay needs a peer-source
		// function (go-libp2p panics without one); DHT/gossip-fed
		// relay discovery is a follow-up. The relay client above
		// can still dial relay multiaddrs learned from provider
		// statements.
	}
	if cfg.NAT.EnableRelayService {
		res := relay.DefaultResources()
		if cfg.NAT.RelayMaxReservations > 0 {
			res.MaxReservations = cfg.NAT.RelayMaxReservations
		}
		res.Limit = &relay.RelayLimit{
			Duration: cfg.NAT.RelayMaxDuration,
			Data:     cfg.NAT.RelayMaxDataBytes,
		}
		opts = append(opts, libp2p.EnableRelayService(relay.WithResources(res)))
	}
	if cfg.NAT.EnableHolePunching {
		opts = append(opts, libp2p.EnableHolePunching())
	}
	if cfg.NAT.EnableNATService {
		opts = append(opts, libp2p.EnableNATService())
	}
	// AutoNAT client is part of the default host (reachability events
	// drive DHT mode + AutoRelay). EnableAutoNAT=false is not wired
	// to a libp2p opt-out in this skeleton; flagged in README.

	h, err := libp2p.New(opts...)
	if err != nil {
		return nil, fmt.Errorf("node: libp2p host: %w", err)
	}
	nodeCtx, cancel := context.WithCancel(ctx)
	n := &Node{Host: h, Identity: id, Handlers: handlers, cfg: cfg, ctx: nodeCtx, cancel: cancel,
		solicit: newSolicitationLimiter()}

	for _, proto := range []string{transport.ProtoChunk, transport.ProtoManifest, transport.ProtoHave, transport.ProtoChallenge} {
		h.SetStreamHandler(protocol.ID(proto), n.streamHandler)
	}

	if !cfg.DisableDHT {
		dht, err := NewKadDHT(nodeCtx, h, cfg.DHTServerMode)
		if err != nil {
			cancel()
			h.Close()
			return nil, err
		}
		n.DHT = dht
	} // else DHT nil: discovery is gossip index + solicitation only

	gossip, err := NewGossip(nodeCtx, h)
	if err != nil {
		cancel()
		h.Close()
		return nil, err
	}
	n.Gossip = gossip

	if cfg.EnableMDNS {
		svc := mdns.NewMdnsService(h, "modelnet", mdnsNotifee{h: h, ctx: nodeCtx})
		if err := svc.Start(); err == nil {
			n.mdnsSvc = svc
		} // mDNS failure (no multicast) is not fatal
	}

	for _, addr := range cfg.BootstrapPeers {
		info, err := peer.AddrInfoFromString(addr)
		if err != nil {
			cancel()
			h.Close()
			return nil, fmt.Errorf("node: bootstrap peer %q: %w", addr, err)
		}
		dialCtx, cancel := context.WithTimeout(ctx, 15*time.Second)
		_ = h.Connect(dialCtx, *info) // best-effort by design
		cancel()
	}
	if n.DHT != nil {
		if err := n.DHT.Bootstrap(ctx); err != nil {
			cancel()
			h.Close()
			return nil, err
		}
	}
	return n, nil
}

func (n *Node) Close() error {
	if n.cancel != nil {
		n.cancel() // interrupts in-flight stream handlers via ctx watch
	}
	if n.mdnsSvc != nil {
		n.mdnsSvc.Close()
	}
	if n.Gossip != nil {
		n.Gossip.Close()
	}
	if n.DHT != nil {
		n.DHT.Close()
	}
	return n.Host.Close()
}

func (n *Node) PeerID() string { return n.Host.ID().String() }

func (n *Node) Addrs() []string {
	var out []string
	for _, a := range n.Host.Addrs() {
		out = append(out, fmt.Sprintf("%s/p2p/%s", a, n.Host.ID()))
	}
	return out
}

// Connect dials a peer multiaddr (…/p2p/<peerId>), including relay
// multiaddrs (…/p2p/<relay>/p2p-circuit/p2p/<peer>).
func (n *Node) Connect(ctx context.Context, multiaddr string) error {
	info, err := peer.AddrInfoFromString(multiaddr)
	if err != nil {
		return err
	}
	return n.Host.Connect(ctx, *info)
}

// FetchChunk is the client side of /modelnet/chunk/1.0.0: one stream,
// one varint-length-prefixed request, one response. The caller MUST
// pass leaves through transport.AdmitChunk before storing — fetching
// is not trusting.
func (n *Node) FetchChunk(ctx context.Context, peerID string, req transport.ChunkRequest) (transport.ChunkResponse, error) {
	pid, err := peer.Decode(peerID)
	if err != nil {
		return transport.ChunkResponse{}, err
	}
	reqBytes, err := transport.EncodeChunkRequest(req)
	if err != nil {
		return transport.ChunkResponse{}, err
	}
	respBytes, err := n.roundTrip(ctx, pid, transport.ProtoChunk, reqBytes,
		transport.MaxChunkLeaves*(256*1024+transport.MaxProofHashes*32)+4096)
	if err != nil {
		return transport.ChunkResponse{}, err
	}
	return transport.DecodeChunkResponse(respBytes)
}

// FetchManifest is the client side of /modelnet/manifest/1.0.0.
// DecodeManifestResponse enforces SHA-256(bytes) == artifactId.
func (n *Node) FetchManifest(ctx context.Context, peerID string, artifactID []byte) (transport.Status, []byte, error) {
	pid, err := peer.Decode(peerID)
	if err != nil {
		return 0, nil, err
	}
	reqBytes, err := transport.EncodeManifestRequest(artifactID)
	if err != nil {
		return 0, nil, err
	}
	respBytes, err := n.roundTrip(ctx, pid, transport.ProtoManifest, reqBytes, transport.MaxManifestBytes+4096)
	if err != nil {
		return 0, nil, err
	}
	return transport.DecodeManifestResponse(respBytes, artifactID)
}

// FetchHave is the client side of /modelnet/have/1.0.0. The returned
// envelope still needs statement.Verify — a have answer is a claim.
func (n *Node) FetchHave(ctx context.Context, peerID string, artifactID []byte) (transport.Status, []byte, error) {
	pid, err := peer.Decode(peerID)
	if err != nil {
		return 0, nil, err
	}
	reqBytes, err := transport.EncodeManifestRequest(artifactID) // same [artifactId] shape
	if err != nil {
		return 0, nil, err
	}
	respBytes, err := n.roundTrip(ctx, pid, transport.ProtoHave, reqBytes, statement.MaxStatementBytes+4096)
	if err != nil {
		return 0, nil, err
	}
	return transport.DecodeHaveResponse(respBytes)
}

// ChallengePeer is the challenger side of /modelnet/challenge/1.0.0:
// one stream, one seed-bound possession challenge. req.PeerID may be
// left empty (filled from peerID) but must not name a different peer.
// The response is NOT evidence until transport.VerifyChallengeResponse
// passes against the manifest file root — and one verified response
// is possession at one instant, not custody (see challenge.go limits).
func (n *Node) ChallengePeer(ctx context.Context, peerID string, req transport.ChallengeRequest) (transport.ChallengeResponse, error) {
	pid, err := peer.Decode(peerID)
	if err != nil {
		return transport.ChallengeResponse{}, err
	}
	if len(req.PeerID) == 0 {
		req.PeerID = []byte(pid)
	} else if string(req.PeerID) != string(pid) {
		return transport.ChallengeResponse{}, fmt.Errorf("node: challenge addressed to a different peer than %s", peerID)
	}
	reqBytes, err := transport.EncodeChallengeRequest(req)
	if err != nil {
		return transport.ChallengeResponse{}, err
	}
	respBytes, err := n.roundTrip(ctx, pid, transport.ProtoChallenge, reqBytes,
		transport.MaxChallengeResponseBytes+4096)
	if err != nil {
		return transport.ChallengeResponse{}, err
	}
	return transport.DecodeChallengeResponse(respBytes)
}

func (n *Node) roundTrip(ctx context.Context, pid peer.ID, proto string, req []byte, maxResp int) ([]byte, error) {
	// Bound the whole exchange even if the caller passed no deadline:
	// a peer that never answers must not hold the caller forever (M7).
	if _, hasDeadline := ctx.Deadline(); !hasDeadline {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, n.cfg.RequestTimeout)
		defer cancel()
	}
	s, err := n.Host.NewStream(ctx, pid, protocol.ID(proto))
	if err != nil {
		return nil, err
	}
	defer s.Close()
	stop := watchCtxReset(ctx, s)
	defer stop()
	if deadline, ok := ctx.Deadline(); ok {
		_ = s.SetDeadline(deadline)
	}
	if err := writeFrame(s, req); err != nil {
		s.Reset()
		return nil, err
	}
	if err := s.CloseWrite(); err != nil {
		return nil, err
	}
	return readFrame(s, maxResp)
}

// watchCtxReset resets the stream when ctx is cancelled, interrupting
// blocked stream I/O that deadlines alone would only cut at expiry.
// Returns a stop func for the watcher goroutine.
func watchCtxReset(ctx context.Context, s network.Stream) func() {
	done := make(chan struct{})
	go func() {
		select {
		case <-ctx.Done():
			s.Reset()
		case <-done:
		}
	}()
	return func() { close(done) }
}

func (n *Node) streamHandler(s network.Stream) {
	defer s.Close()
	// Handler ctx derives from the node-lifetime ctx with a bounded
	// request timeout — never context.Background() (M7): node
	// shutdown and timeouts cancel source work and stream I/O.
	ctx, cancel := context.WithTimeout(n.ctx, n.cfg.RequestTimeout)
	defer cancel()
	stop := watchCtxReset(ctx, s)
	defer stop()
	adapter := &streamAdapter{s: s, ctx: ctx,
		readTimeout: n.cfg.StreamReadTimeout, writeTimeout: n.cfg.StreamWriteTimeout}
	if err := n.Handlers.ServeStream(ctx, adapter); err != nil {
		s.Reset()
	}
}

// streamAdapter presents a libp2p stream as transport.Stream:
// uvarint length-prefixed frames (TRANSPORT.md §3 framing). Every
// read/write sets a fresh deadline (min of ctx deadline and the
// configured per-operation timeout) so slow-loris streams die (M7).
type streamAdapter struct {
	s            network.Stream
	ctx          context.Context
	readTimeout  time.Duration
	writeTimeout time.Duration
}

func (a *streamAdapter) RemotePeer() string { return a.s.Conn().RemotePeer().String() }
func (a *streamAdapter) Protocol() string   { return string(a.s.Protocol()) }
func (a *streamAdapter) deadline(timeout time.Duration) time.Time {
	d := time.Now().Add(timeout)
	if cd, ok := a.ctx.Deadline(); ok && cd.Before(d) {
		return cd
	}
	return d
}
func (a *streamAdapter) ReadRequest(maxBytes int) ([]byte, error) {
	_ = a.s.SetReadDeadline(a.deadline(a.readTimeout))
	return readFrame(a.s, maxBytes)
}
func (a *streamAdapter) WriteResponse(b []byte) error {
	_ = a.s.SetWriteDeadline(a.deadline(a.writeTimeout))
	return writeFrame(a.s, b)
}

// newResourceManager builds the explicit libp2p ResourceManager:
// stock defaults + stock service limits, tightened per-peer and for
// the ModelNet application/DHT/gossip protocols (M7).
func newResourceManager() (network.ResourceManager, error) {
	limits := rcmgr.DefaultLimits
	libp2p.SetDefaultServiceLimits(&limits)
	// Per-peer: half the stock stream allowance, bounded memory.
	limits.PeerBaseLimit.StreamsInbound = 128
	limits.PeerBaseLimit.StreamsOutbound = 128
	limits.PeerBaseLimit.Streams = 256
	limits.PeerBaseLimit.Memory = 32 << 20
	limits.PeerLimitIncrease.StreamsInbound = 0
	limits.PeerLimitIncrease.StreamsOutbound = 0
	limits.PeerLimitIncrease.Streams = 0
	limits.PeerLimitIncrease.Memory = 0
	// Application protocols mirror the BUSY shedding caps: 64
	// concurrent serves node-wide, 8 per peer.
	appLimit := rcmgr.BaseLimit{StreamsInbound: 64, StreamsOutbound: 64, Streams: 128, Memory: 128 << 20}
	appPeerLimit := rcmgr.BaseLimit{StreamsInbound: 8, StreamsOutbound: 8, Streams: 16, Memory: 16 << 20}
	for _, proto := range []protocol.ID{transport.ProtoChunk, transport.ProtoManifest, transport.ProtoHave, transport.ProtoChallenge} {
		limits.AddProtocolLimit(proto, appLimit, rcmgr.BaseLimitIncrease{})
		limits.AddProtocolPeerLimit(proto, appPeerLimit, rcmgr.BaseLimitIncrease{})
	}
	// Private Kademlia: many small RPCs, bounded per peer.
	limits.AddProtocolLimit(protocol.ID(transport.ProtoKad),
		rcmgr.BaseLimit{StreamsInbound: 128, StreamsOutbound: 128, Streams: 256, Memory: 32 << 20},
		rcmgr.BaseLimitIncrease{})
	limits.AddProtocolPeerLimit(protocol.ID(transport.ProtoKad),
		rcmgr.BaseLimit{StreamsInbound: 16, StreamsOutbound: 16, Streams: 32, Memory: 4 << 20},
		rcmgr.BaseLimitIncrease{})
	// Gossipsub mesh protocols.
	for _, proto := range []protocol.ID{"/meshsub/1.0.0", "/meshsub/1.1.0", "/meshsub/1.2.0", "/floodsub/1.0.0"} {
		limits.AddProtocolLimit(proto,
			rcmgr.BaseLimit{StreamsInbound: 128, StreamsOutbound: 128, Streams: 256, Memory: 32 << 20},
			rcmgr.BaseLimitIncrease{})
		limits.AddProtocolPeerLimit(proto,
			rcmgr.BaseLimit{StreamsInbound: 4, StreamsOutbound: 4, Streams: 8, Memory: 4 << 20},
			rcmgr.BaseLimitIncrease{})
	}
	return rcmgr.NewResourceManager(rcmgr.NewFixedLimiter(limits.AutoScale()))
}

func writeFrame(w io.Writer, payload []byte) error {
	var hdr [binary.MaxVarintLen64]byte
	n := binary.PutUvarint(hdr[:], uint64(len(payload)))
	if _, err := w.Write(hdr[:n]); err != nil {
		return err
	}
	_, err := w.Write(payload)
	return err
}

func readFrame(r io.Reader, maxBytes int) ([]byte, error) {
	length, err := binary.ReadUvarint(byteReader{r})
	if err != nil {
		return nil, err
	}
	if length > uint64(maxBytes) {
		return nil, fmt.Errorf("node: frame %d bytes exceeds cap %d", length, maxBytes)
	}
	buf := make([]byte, length)
	if _, err := io.ReadFull(r, buf); err != nil {
		return nil, err
	}
	return buf, nil
}

type byteReader struct{ r io.Reader }

func (b byteReader) ReadByte() (byte, error) {
	var one [1]byte
	_, err := io.ReadFull(b.r, one[:])
	return one[0], err
}

type mdnsNotifee struct {
	h   host.Host
	ctx context.Context
}

func (m mdnsNotifee) HandlePeerFound(info peer.AddrInfo) {
	ctx, cancel := context.WithTimeout(m.ctx, 15*time.Second)
	defer cancel()
	_ = m.h.Connect(ctx, info)
}

func parseAddrInfos(addrs []string) ([]peer.AddrInfo, error) {
	var out []peer.AddrInfo
	for _, a := range addrs {
		info, err := peer.AddrInfoFromString(a)
		if err != nil {
			return nil, fmt.Errorf("node: relay addr %q: %w", a, err)
		}
		out = append(out, *info)
	}
	if len(out) == 0 {
		return nil, errors.New("node: no relay addrs")
	}
	return out, nil
}
