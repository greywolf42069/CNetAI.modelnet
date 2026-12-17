// Command modelnet-node is the ModelNet Stage 1 node skeleton:
// Ed25519 identity, libp2p host (TCP+QUIC, Noise, yamux), private
// Kademlia, Gossipsub StrictSign, NAT ladder, and the
// /modelnet/{have,chunk,manifest} stream handlers.
//
// SKELETON HONESTY: it serves NOT_HAVE for everything — no slice
// store is wired yet (that lane owns persistence), so this binary
// proves host/DHT/gossip construction and prints its addresses; it
// does not hold or fetch real bytes, and no NAT traversal between
// real machines has been measured (Lane 3 done-criterion, still owed).
// Stack call (go-libp2p) is assumed, pending Wolf — see README.
package main

import (
	"context"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/node"
	"modelnet/node-go/internal/transport"
)

// emptySources: honest NOT_HAVE until the slice-store lane wires in.
type emptySources struct{}

func (emptySources) Leaf(context.Context, []byte, uint64, uint64) ([]byte, [][]byte, bool) {
	return nil, nil, false
}
func (emptySources) Manifest(context.Context, []byte) ([]byte, bool)      { return nil, false }
func (emptySources) HaveStatement(context.Context, []byte) ([]byte, bool) { return nil, false }

func main() {
	home, _ := os.UserHomeDir()
	identityPath := flag.String("identity",
		filepath.Join(home, ".modelnet", "identity.seed"),
		"path to Ed25519 identity seed file (created 0600 in a 0700 dir if absent)")
	passphraseEnv := flag.String("identity-passphrase-env", identity.PassphraseEnv,
		"env var holding the keystore passphrase; if set, the seed is encrypted at rest (AES-256-GCM + PBKDF2) and a legacy plaintext seed is migrated")
	listen := flag.String("listen", "",
		"comma-separated listen multiaddrs (default: loopback TCP+QUIC :4001 v4+v6)")
	publicListen := flag.Bool("public-listen", false,
		"listen on all interfaces (0.0.0.0/:: :4001) instead of loopback; explicit opt-in for public nodes")
	bootstrap := flag.String("bootstrap", "",
		"comma-separated bootstrap peer multiaddrs (…/p2p/<peerId>); none shipped by default")
	staticRelays := flag.String("static-relays", "",
		"comma-separated circuit relay multiaddrs for AutoRelay")
	relayService := flag.Bool("relay-service", false,
		"offer circuit relay v2 reservations (publicly reachable nodes only)")
	natService := flag.Bool("nat-service", false,
		"answer AutoNAT dial-backs for other peers (publicly reachable nodes only)")
	dhtServer := flag.Bool("dht-server", false,
		"force Kademlia server mode (default: auto, AutoNAT-driven)")
	noDHT := flag.Bool("no-dht", false,
		"disable Kademlia; discovery via gossip /have index + direct solicitation only (GO-2024-3218 fallback)")
	mdns := flag.Bool("mdns", false, "LAN discovery via mDNS (opt-in: auto-connects to LAN peers found)")
	flag.Parse()

	id, err := identity.LoadOrCreateWithPassphrase(*identityPath, os.Getenv(*passphraseEnv))
	if err != nil {
		log.Fatalf("identity: %v", err)
	}

	cfg := node.DefaultConfig()
	if *publicListen {
		cfg.ListenAddrs = node.PublicListenAddrs
	}
	if *listen != "" {
		cfg.ListenAddrs = strings.Split(*listen, ",")
	}
	if *bootstrap != "" {
		cfg.BootstrapPeers = strings.Split(*bootstrap, ",")
	}
	if *staticRelays != "" {
		cfg.NAT.StaticRelays = strings.Split(*staticRelays, ",")
	}
	cfg.NAT.EnableRelayService = *relayService
	cfg.NAT.EnableNATService = *natService
	cfg.DHTServerMode = *dhtServer
	cfg.DisableDHT = *noDHT
	cfg.EnableMDNS = *mdns

	// BUSY shedding is mandatory with safe defaults (64 global /
	// 8 per peer across all protocols); zero values select them.
	handlers := &transport.Handlers{
		Leaves: emptySources{}, Manifests: emptySources{}, Have: emptySources{},
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	n, err := node.New(ctx, id, cfg, handlers)
	if err != nil {
		log.Fatalf("node: %v", err)
	}
	defer n.Close()

	fmt.Printf("modelnet-node skeleton (go-libp2p assumed, stack call pending Wolf)\n")
	fmt.Printf("peer id: %s\n", n.PeerID())
	for _, a := range n.Addrs() {
		fmt.Printf("listen:  %s\n", a)
	}
	fmt.Printf("protocols: %s %s %s %s + identify/ping/noise/yamux/gossipsub\n",
		transport.ProtoChunk, transport.ProtoManifest, transport.ProtoHave, transport.ProtoKad)
	fmt.Printf("nat ladder:")
	for _, step := range node.NATLadder {
		fmt.Printf(" %s ->", step.Name)
	}
	fmt.Printf(" (unmeasured between real NATs)\n")
	fmt.Printf("serving: NOT_HAVE for all artifacts (no slice store wired yet)\n")

	<-ctx.Done()
	fmt.Println("shutting down")
}
