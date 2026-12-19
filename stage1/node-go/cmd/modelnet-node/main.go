// Command modelnet-node is the ModelNet Stage 1 node: Ed25519
// identity, libp2p host (TCP+QUIC, Noise, yamux), private Kademlia,
// Gossipsub StrictSign, NAT ladder, the /modelnet/{have,chunk,
// manifest} stream handlers, and a persistent slice store
// (internal/slicestore) serving real bytes.
//
// The store is on by default (-store, default ~/.modelnet/store):
// manifests/leaves persist across restarts, re-verify fail-closed
// on load, and corrupt data is quarantined, never served.
// -ingest <file> (repeatable) publishes local files as one artifact;
// -fetch <artifactIdHex> pulls an artifact from the first
// -bootstrap peer through verify-before-store. Held artifacts'
// provider statements are published (gossip + DHT) at startup and
// after ingest/fetch. -oneshot exits after ingest/fetch instead of
// serving (scripting/tests).
//
// HONESTY: no NAT traversal between real machines has been measured
// (Lane 3 done-criterion, still owed); fetch is single-bootstrap-
// peer (discovery-driven multi-peer fetch is a later lane). Stack
// call (go-libp2p) is assumed, pending Wolf — see README.
package main

import (
	"context"
	"encoding/hex"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"modelnet/node-go/internal/identity"
	"modelnet/node-go/internal/node"
	"modelnet/node-go/internal/slicestore"
	"modelnet/node-go/internal/statement"
	"modelnet/node-go/internal/transport"
)

type stringList []string

func (l *stringList) String() string { return strings.Join(*l, ",") }
func (l *stringList) Set(v string) error {
	*l = append(*l, v)
	return nil
}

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
	storeDir := flag.String("store",
		filepath.Join(home, ".modelnet", "store"),
		"persistent slice store directory (0700; manifests/leaves re-verify on load, corrupt data quarantined)")
	storeQuota := flag.Int64("store-quota-bytes", 0,
		"disk quota for the slice store in bytes, layout inodes charged (0 = unlimited); growth over quota is refused fail-closed")
	maxServeBytesPerSec := flag.Int64("max-serve-bytes-per-sec", 0,
		"cap chunk-serving egress in bytes/sec via token bucket (0 = unlimited, the default; set it on capped connections — see PROVIDER_RISK.md)")
	var ingestFiles stringList
	flag.Var(&ingestFiles, "ingest",
		"file to publish into the store (repeatable; all files form one artifact, path = base name)")
	fetchID := flag.String("fetch", "",
		"artifactId (64 hex chars) to fetch from the first -bootstrap peer through verify-before-store")
	fetchMaxBytes := flag.Uint64("fetch-max-bytes", 1<<30,
		"refuse -fetch if the artifact total exceeds this many bytes (0 = no cap beyond store quota)")
	oneshot := flag.Bool("oneshot", false,
		"exit after -ingest/-fetch (and startup publish) instead of serving")
	flag.Parse()
	if *maxServeBytesPerSec < 0 {
		log.Fatalf("-max-serve-bytes-per-sec must be >= 0 (0 = unlimited)")
	}
	if *storeQuota < 0 {
		log.Fatalf("-store-quota-bytes must be >= 0 (0 = unlimited)")
	}

	if *fetchID != "" && *bootstrap == "" {
		log.Fatalf("-fetch needs a -bootstrap peer to fetch from")
	}
	var fetchArtifactID []byte
	if *fetchID != "" {
		decoded, err := hex.DecodeString(*fetchID)
		if err != nil || len(decoded) != 32 {
			log.Fatalf("-fetch artifactId must be 64 hex chars: %q", *fetchID)
		}
		fetchArtifactID = decoded
	}

	id, err := identity.LoadOrCreateWithPassphrase(*identityPath, os.Getenv(*passphraseEnv))
	if err != nil {
		log.Fatalf("identity: %v", err)
	}

	store, err := slicestore.Open(*storeDir, slicestore.Options{QuotaBytes: *storeQuota})
	if err != nil {
		log.Fatalf("store: %v", err)
	}
	rep := store.LoadReport()
	fmt.Printf("store: %s (usage %d bytes, quota %d; load: %d manifests, %d leaves, "+
		"%d leaves quarantined, %d manifests dropped, %d symlinks refused)\n",
		store.Dir(), store.UsageBytes(), store.QuotaBytes(),
		rep.Manifests, rep.LeavesLoaded, rep.LeavesQuarantined,
		rep.ManifestsDropped, rep.SymlinksRefused)

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	if len(ingestFiles) > 0 {
		artifactID, err := store.IngestFiles(ctx, ingestFiles, 0)
		if err != nil {
			log.Fatalf("ingest: %v", err)
		}
		held, total, _ := store.HeldCounts(artifactID[:])
		fmt.Printf("ingested artifactId: %s (%d/%d leaves held)\n",
			hex.EncodeToString(artifactID[:]), held, total)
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
		Leaves: store, Manifests: store, Have: store,
		// Possession challenges sign under the node identity and
		// serve leaves/proofs from the slice store.
		ChallengeSigner:     id,
		MaxServeBytesPerSec: *maxServeBytesPerSec,
	}

	n, err := node.New(ctx, id, cfg, handlers)
	if err != nil {
		log.Fatalf("node: %v", err)
	}
	defer n.Close()
	store.SetHaveIdentity(id, n.Addrs, nil)

	fmt.Printf("modelnet-node (go-libp2p assumed, stack call pending Wolf)\n")
	fmt.Printf("peer id: %s\n", n.PeerID())
	for _, a := range n.Addrs() {
		fmt.Printf("listen:  %s\n", a)
	}
	fmt.Printf("protocols: %s %s %s %s %s + identify/ping/noise/yamux/gossipsub\n",
		transport.ProtoChunk, transport.ProtoManifest, transport.ProtoHave, transport.ProtoChallenge, transport.ProtoKad)
	fmt.Printf("nat ladder:")
	for _, step := range node.NATLadder {
		fmt.Printf(" %s ->", step.Name)
	}
	fmt.Printf(" (unmeasured between real NATs)\n")
	printHeld(store)

	publishHeld(ctx, n, store)

	if fetchArtifactID != nil {
		if err := fetchFromBootstrap(ctx, n, store, cfg.BootstrapPeers[0],
			fetchArtifactID, *fetchMaxBytes); err != nil {
			log.Fatalf("fetch: %v", err)
		}
		printHeld(store)
		publishHeld(ctx, n, store)
	}

	if *oneshot {
		fmt.Println("oneshot: done")
		return
	}
	if *maxServeBytesPerSec > 0 {
		fmt.Printf("serve bandwidth cap: %d bytes/sec (chunk egress token bucket)\n",
			*maxServeBytesPerSec)
	} else {
		fmt.Printf("serve bandwidth cap: unlimited (-max-serve-bytes-per-sec 0)\n")
	}
	fmt.Printf("serving: persistent store (%d artifacts)\n", len(store.ArtifactIDs()))
	<-ctx.Done()
	fmt.Println("shutting down")
}

func printHeld(store *slicestore.Store) {
	for _, artifactID := range store.ArtifactIDs() {
		held, total, _ := store.HeldCounts(artifactID[:])
		fmt.Printf("held: %s (%d/%d leaves)\n",
			hex.EncodeToString(artifactID[:]), held, total)
	}
}

// publishHeld announces every held artifact's provider statement on
// gossip + DHT and puts small manifests in the DHT. Failures are
// logged, never fatal: serving does not depend on discovery.
func publishHeld(ctx context.Context, n *node.Node, store *slicestore.Store) {
	for _, artifactID := range store.ArtifactIDs() {
		env, ok := store.HaveStatement(ctx, artifactID[:])
		if !ok {
			continue
		}
		stmt, err := statement.Verify(env, time.Time{})
		if err != nil {
			log.Printf("publish %x: own statement does not verify: %v", artifactID, err)
			continue
		}
		if n.DHT != nil && n.DHT.RoutingTableSize() == 0 {
			// Lone/first node: DHT publish cannot succeed with an
			// empty routing table. Gossip-announce only and say so
			// once, instead of a stack of DHT errors per artifact.
			if err := n.Gossip.PublishHave(ctx, env); err != nil {
				log.Printf("publish %x: gossip have: %v", artifactID, err)
			}
			fmt.Printf("publish %x: gossip only (DHT routing table empty)\n", artifactID)
			continue
		}
		if err := n.PublishProviderStatement(ctx, stmt, env); err != nil {
			log.Printf("publish %x: %v", artifactID, err)
		}
		if n.DHT != nil {
			if body, ok := store.Manifest(ctx, artifactID[:]); ok &&
				len(body) <= statement.MaxManifestDHTBytes {
				if err := n.DHT.PutManifest(ctx, artifactID[:], body); err != nil {
					log.Printf("put manifest %x: %v", artifactID, err)
				}
			}
		}
	}
}

// fetchFromBootstrap pulls one artifact from the bootstrap peer.
// The peer is untrusted: FetchArtifact verifies manifest hash and
// every leaf proof before storing.
func fetchFromBootstrap(ctx context.Context, n *node.Node, store *slicestore.Store,
	bootstrapAddr string, artifactID []byte, maxBytes uint64) error {
	peerID, err := peerIDFromMultiaddr(bootstrapAddr)
	if err != nil {
		return err
	}
	dialCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	if err := n.Connect(dialCtx, bootstrapAddr); err != nil {
		return fmt.Errorf("connect bootstrap %s: %w", bootstrapAddr, err)
	}
	res, err := slicestore.FetchArtifact(ctx, store, n, peerID, artifactID,
		slicestore.FetchOptions{MaxBytes: maxBytes})
	if res != nil {
		fmt.Printf("fetch %s: %d leaves fetched, %d already held, %d bytes\n",
			hex.EncodeToString(artifactID), res.LeavesFetched,
			res.LeavesSkipped, res.BytesFetched)
	}
	return err
}

// peerIDFromMultiaddr extracts the final /p2p/<peerId> component
// (relay addrs carry several; the last is the target peer).
func peerIDFromMultiaddr(addr string) (string, error) {
	parts := strings.Split(addr, "/")
	for i := len(parts) - 2; i >= 0; i-- {
		if parts[i] == "p2p" && parts[i+1] != "" {
			return parts[i+1], nil
		}
	}
	return "", fmt.Errorf("bootstrap addr %q has no /p2p/<peerId> component", addr)
}
