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
	"github.com/libp2p/go-libp2p/p2p/muxer/yamux"
	"github.com/libp2p/go-libp2p/p2p/protocol/circuitv2/relay"
	"github.com/libp2p/go-libp2p/p2p/security/noise"
	quic "github.com/libp2p/go-libp2p/p2p/transport/quic"
	"github.com/libp2p/go-libp2p/p2p/transport/tcp"

	"modelnet/node-go/internal/identity"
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

	mdnsSvc interface{ Close() error }
}

// New builds the host per TRANSPORT.md §1: Ed25519 identity, TCP+QUIC,
// Noise XX (/noise), yamux (/yamux/1.0.0), identify + ping (stock,
// on by default), NAT ladder per cfg.NAT. It registers the three
// application stream handlers, starts the private Kademlia DHT and
// Gossipsub, and dials bootstrap peers (best-effort: a dead bootstrap
// is not fatal, SPEC §3.2).
func New(ctx context.Context, id *identity.Identity, cfg Config, handlers *transport.Handlers) (*Node, error) {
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

	opts := []libp2p.Option{
		libp2p.Identity(priv),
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
	n := &Node{Host: h, Identity: id, Handlers: handlers}

	for _, proto := range []string{transport.ProtoChunk, transport.ProtoManifest, transport.ProtoHave} {
		h.SetStreamHandler(protocol.ID(proto), n.streamHandler)
	}

	dht, err := NewKadDHT(ctx, h, cfg.DHTServerMode)
	if err != nil {
		h.Close()
		return nil, err
	}
	n.DHT = dht

	gossip, err := NewGossip(ctx, h)
	if err != nil {
		h.Close()
		return nil, err
	}
	n.Gossip = gossip

	if cfg.EnableMDNS {
		svc := mdns.NewMdnsService(h, "modelnet", mdnsNotifee{h})
		if err := svc.Start(); err == nil {
			n.mdnsSvc = svc
		} // mDNS failure (no multicast) is not fatal
	}

	for _, addr := range cfg.BootstrapPeers {
		info, err := peer.AddrInfoFromString(addr)
		if err != nil {
			h.Close()
			return nil, fmt.Errorf("node: bootstrap peer %q: %w", addr, err)
		}
		dialCtx, cancel := context.WithTimeout(ctx, 15*time.Second)
		_ = h.Connect(dialCtx, *info) // best-effort by design
		cancel()
	}
	if err := n.DHT.Bootstrap(ctx); err != nil {
		h.Close()
		return nil, err
	}
	return n, nil
}

func (n *Node) Close() error {
	if n.mdnsSvc != nil {
		n.mdnsSvc.Close()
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
		transport.MaxChunkLeaves*(256*1024+64*32)+4096)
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
	respBytes, err := n.roundTrip(ctx, pid, transport.ProtoManifest, reqBytes, 16<<20)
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
	respBytes, err := n.roundTrip(ctx, pid, transport.ProtoHave, reqBytes, 128*1024)
	if err != nil {
		return 0, nil, err
	}
	return transport.DecodeHaveResponse(respBytes)
}

func (n *Node) roundTrip(ctx context.Context, pid peer.ID, proto string, req []byte, maxResp int) ([]byte, error) {
	s, err := n.Host.NewStream(ctx, pid, protocol.ID(proto))
	if err != nil {
		return nil, err
	}
	defer s.Close()
	if err := writeFrame(s, req); err != nil {
		s.Reset()
		return nil, err
	}
	if err := s.CloseWrite(); err != nil {
		return nil, err
	}
	return readFrame(s, maxResp)
}

func (n *Node) streamHandler(s network.Stream) {
	defer s.Close()
	adapter := &streamAdapter{s: s}
	if err := n.Handlers.ServeStream(context.Background(), adapter); err != nil {
		s.Reset()
	}
}

// streamAdapter presents a libp2p stream as transport.Stream:
// uvarint length-prefixed frames (TRANSPORT.md §3 framing).
type streamAdapter struct{ s network.Stream }

func (a *streamAdapter) RemotePeer() string { return a.s.Conn().RemotePeer().String() }
func (a *streamAdapter) Protocol() string   { return string(a.s.Protocol()) }
func (a *streamAdapter) ReadRequest(maxBytes int) ([]byte, error) {
	return readFrame(a.s, maxBytes)
}
func (a *streamAdapter) WriteResponse(b []byte) error { return writeFrame(a.s, b) }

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

type mdnsNotifee struct{ h host.Host }

func (m mdnsNotifee) HandlePeerFound(info peer.AddrInfo) {
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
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
