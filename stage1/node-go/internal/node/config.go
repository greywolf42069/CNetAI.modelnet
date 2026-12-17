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
	ListenAddrs    []string // multiaddrs; default TCP+QUIC on all interfaces
	BootstrapPeers []string // multiaddrs with /p2p/<peerId>
	EnableMDNS     bool     // LAN discovery
	DHTServerMode  bool     // force kad server; default auto (AutoNAT-driven)
	NAT            NATConfig
	UserAgent      string
}

func DefaultConfig() Config {
	return Config{
		ListenAddrs: []string{
			"/ip4/0.0.0.0/tcp/4001",
			"/ip4/0.0.0.0/udp/4001/quic-v1",
			"/ip6/::/tcp/4001",
			"/ip6/::/udp/4001/quic-v1",
		},
		EnableMDNS: true,
		NAT:        DefaultNATConfig(),
		UserAgent:  "modelnet-node-go/0.1.0-skeleton",
	}
}

// Kademlia parameters, stock PROPOSED (TRANSPORT.md §4.2).
const (
	DHTBucketSize  = 20 // k
	DHTConcurrency = 3  // alpha
)
