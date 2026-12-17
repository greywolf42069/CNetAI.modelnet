// Package node wires the stdlib core (identity, statement, records,
// transport) into a go-libp2p host: TCP+QUIC, Noise XX, yamux,
// identify/ping, private Kademlia (/modelnet/kad/1.0.0), Gossipsub
// StrictSign, and the TRANSPORT.md §5 NAT ladder (AutoNAT, circuit
// relay v2, DCUtR).
//
// STACK CALL PENDING: go-libp2p is ASSUMED here, per TRANSPORT.md §1
// ("most mature stack") and §7 step 1. Wolf has not locked the node
// language (SPEC §3.1 / §10.8: go-libp2p vs rust-libp2p OPEN). The
// stdlib core packages are stack-neutral and byte-pinned to the
// Python prototype either way; this package is the part that would
// be rewritten if Wolf picks Rust.
package node

import (
	"time"

	"modelnet/node-go/internal/transport"
)

// NATStep is one rung of the TRANSPORT.md §5 fallback ladder, in
// order. Every step is permissionless and replaceable; relays earn
// nothing in v1 and no relay is authoritative.
type NATStep struct {
	Name     string
	Protocol string // "" for direct dial
	Role     string
}

// NATLadder is the ordered traversal plan. Dial direct first, always;
// the relay is a rendezvous, not a data path; relayed transfer is the
// last resort for symmetric NAT / CGNAT.
var NATLadder = []NATStep{
	{"direct", "", "publicly reachable peers advertise listen multiaddrs via identify + DHT; dial direct first"},
	{"autonat", transport.ProtoAutoNAT, "ask peers to dial back; reachable -> advertise direct, unreachable -> relay + hole punch; also gates relay service"},
	{"circuit-relay-v2", transport.ProtoRelayHop, "NATed node reserves a slot on a public relay, advertises …/p2p/<relay>/p2p-circuit/p2p/<self>; end-to-end Noise, relay sees ciphertext + metadata only"},
	{"dcutr", transport.ProtoDCUtR, "over the relayed connection, coordinate simultaneous dials (QUIC/UDP preferred) and upgrade to direct, dropping the relay"},
	{"relayed-transfer", transport.ProtoRelayStop, "hole punch failed (symmetric NAT/CGNAT/UDP blocked): transfer over relay within data caps; valid-but-last-resort supply"},
}

// NATConfig toggles ladder rungs. Defaults follow TRANSPORT.md §5:
// relay client + hole punching on for everyone; relay *service* only
// for publicly reachable nodes (AutoNAT verdict gates it in
// production; here it is an explicit operator flag).
type NATConfig struct {
	EnableAutoNAT      bool // reachability detection (libp2p default service)
	EnableRelayClient  bool // circuit relay v2 client (dial/reserve via relays)
	EnableRelayService bool // offer relay reservations; public nodes only
	EnableHolePunching bool // DCUtR
	EnableNATService   bool // answer AutoNAT dial-backs for others; public nodes only
	StaticRelays       []string
	// Relay service abuse fences (PROPOSED stock limits, TRANSPORT.md
	// §5.3): a relay is a commons, and commons get fences, not owners.
	RelayMaxReservations int
	RelayMaxDuration     time.Duration
	RelayMaxDataBytes    int64
}

func DefaultNATConfig() NATConfig {
	return NATConfig{
		EnableAutoNAT:        true,
		EnableRelayClient:    true,
		EnableRelayService:   false,
		EnableHolePunching:   true,
		EnableNATService:     false,
		RelayMaxReservations: 128,
		RelayMaxDuration:     30 * time.Minute,
		RelayMaxDataBytes:    128 << 20, // 128 MiB per reservation
	}
}

// Config is the node operator surface. Bootstrap peers are
// convenience, not authority (SPEC §3.2): any one live peer address
// obtained out-of-band must suffice to join, and the network must
// survive every originally-listed bootstrap disappearing. There is
// deliberately no shipped default bootstrap list yet — operators pass
// peers explicitly until Lane 3 step 6 (two independent seed
// operators) exists.
type Config struct {
	// ListenAddrs: multiaddrs. Empty means the loopback default
	// (DefaultListenAddrs) — a node must opt in explicitly to
	// all-interfaces listening (LOW: default was 0.0.0.0/::).
	ListenAddrs    []string
	BootstrapPeers []string // multiaddrs with /p2p/<peerId>
	// EnableMDNS: LAN discovery + auto-connect to found peers.
	// Default OFF (opt-in): mDNS auto-connects to any LAN peer that
	// answers, which is a LAN-trust decision, not a default (LOW).
	EnableMDNS    bool
	DHTServerMode bool // force kad server; default auto (AutoNAT-driven)
	// DisableDHT runs without kad-dht at all: provider discovery is
	// then the gossip /have index + direct solicitation only
	// (TRANSPORT.md §6 fallback). Operator/test opt-out; default
	// DHT on, with the fallback merged into every lookup either way.
	DisableDHT bool
	// DiscoveryDHTTimeout bounds the DHT leg of a merged provider
	// lookup (discovery.go): DHT empty/timeout/unverifiable falls
	// back to the gossip index, so censorship cannot hang discovery
	// past this bound. Zero = default 10s; negative = no bound
	// beyond the caller's ctx.
	DiscoveryDHTTimeout time.Duration
	// SolicitationFanout bounds direct /modelnet/have/1.0.0 queries
	// when DHT+gossip both come up empty (last-resort discovery,
	// diversity-chosen known peers). Zero = default 8; values above
	// 32 clamp to 32; negative disables active solicitation
	// (passive-only: subscribing reveals less interest than asking).
	SolicitationFanout int
	NAT                NATConfig
	UserAgent          string

	// Stream deadlines (M7): every application stream read/write is
	// deadline-bound and ctx-cancellable. Zero = defaults below.
	StreamReadTimeout  time.Duration // default 15s to read one request frame
	StreamWriteTimeout time.Duration // default 30s to write one response frame
	RequestTimeout     time.Duration // default 60s client round-trip / handler ctx
	// MaxConnections is the connection-manager high-water mark
	// (trim above it). Zero = 192. ResourceManager hard limits are
	// always configured in New regardless (M7).
	MaxConnections int
}

// DefaultListenAddrs is loopback-only TCP+QUIC. Public nodes pass
// explicit all-interfaces addrs (binary: -public-listen or -listen).
var DefaultListenAddrs = []string{
	"/ip4/127.0.0.1/tcp/4001",
	"/ip4/127.0.0.1/udp/4001/quic-v1",
	"/ip6/::1/tcp/4001",
	"/ip6/::1/udp/4001/quic-v1",
}

// PublicListenAddrs is the explicit opt-in all-interfaces set.
var PublicListenAddrs = []string{
	"/ip4/0.0.0.0/tcp/4001",
	"/ip4/0.0.0.0/udp/4001/quic-v1",
	"/ip6/::/tcp/4001",
	"/ip6/::/udp/4001/quic-v1",
}

const (
	DefaultStreamReadTimeout  = 15 * time.Second
	DefaultStreamWriteTimeout = 30 * time.Second
	DefaultRequestTimeout     = 60 * time.Second
	DefaultMaxConnections     = 192

	DefaultDiscoveryDHTTimeout = 10 * time.Second
	DefaultSolicitationFanout  = 8
	MaxSolicitationFanout      = 32
)

func DefaultConfig() Config {
	return Config{
		ListenAddrs: append([]string(nil), DefaultListenAddrs...),
		EnableMDNS:  false,
		NAT:         DefaultNATConfig(),
		UserAgent:   "modelnet-node-go/0.1.0-skeleton",
	}
}

// withDefaults fills zero fields with safe defaults. Called by New so
// even a zero Config{} gets loopback listen, deadlines, and limits —
// never all-interfaces/unbounded by omission.
func (c Config) withDefaults() Config {
	if len(c.ListenAddrs) == 0 {
		c.ListenAddrs = append([]string(nil), DefaultListenAddrs...)
	}
	if c.StreamReadTimeout <= 0 {
		c.StreamReadTimeout = DefaultStreamReadTimeout
	}
	if c.StreamWriteTimeout <= 0 {
		c.StreamWriteTimeout = DefaultStreamWriteTimeout
	}
	if c.RequestTimeout <= 0 {
		c.RequestTimeout = DefaultRequestTimeout
	}
	if c.MaxConnections <= 0 {
		c.MaxConnections = DefaultMaxConnections
	}
	if c.UserAgent == "" {
		c.UserAgent = "modelnet-node-go/0.1.0-skeleton"
	}
	if c.DiscoveryDHTTimeout == 0 {
		c.DiscoveryDHTTimeout = DefaultDiscoveryDHTTimeout
	}
	if c.SolicitationFanout == 0 {
		c.SolicitationFanout = DefaultSolicitationFanout
	}
	if c.SolicitationFanout > MaxSolicitationFanout {
		c.SolicitationFanout = MaxSolicitationFanout
	}
	return c
}

// Kademlia parameters, stock PROPOSED (TRANSPORT.md §4.2).
const (
	DHTBucketSize  = 20 // k
	DHTConcurrency = 3  // alpha
)
