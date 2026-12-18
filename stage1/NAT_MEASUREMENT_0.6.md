# NAT two-machine measurement — 0.6 attempt (2026-12-17)

Claim discipline: **NAT traversal between real machines is NOT proven.**
This file records what was measured, so the gap is evidence, not vibes.

## Machines available
- Lotus VM (this workspace): private addr 198.19.0.2, egress via
  intercepting HTTP proxy, public egress IP differs per request path.
- Google Cloud Shell (gshell): real GCP machine, $HOME nearly full,
  egress heavily restricted.

## Measurements
1. **VM inbound**: listener on 0.0.0.0:14001; gshell `curl` to the VM's
   public egress IP timed out (rc=28), no accept. Inbound blocked.
2. **VM outbound libp2p**: go-libp2p dial to IPFS bootstrap relays
   (147.135.44.132 / 51.81.93.51 / 54.38.47.166 :4001, IPs via DoH
   because local DNS is fake-IP) — TCP connects, Noise negotiation
   fails: "message did not have trailing newline" = egress proxy
   intercepting non-HTTP TCP. HTTP CONNECT tunnel to :4001 timed out.
3. **gshell outbound libp2p**: same static binary scp'd to gshell /tmp;
   dials to all three bootstrap relays i/o timeout. Port probe from
   gshell: 22 OK; 80/443/4001 direct FAIL (HTTP only via proxy).

## Conclusion
Both machines sit behind egress proxies that kill raw libp2p TCP.
Circuit-relay v2 reservation, AutoRelay, and DCUtR hole-punching are
configured in node-go (see TRANSPORT.md) but cannot be exercised
end-to-end from this infrastructure. Loopback two-node verified-chunk
fetch against the persistent slice store is proven (lane A tests);
that is not NAT evidence and is not claimed as such.

## What unblocks it (any one)
- A public relay operator (e.g. Phoenix's Oracle box running
  `-relay-service -nat-service` with a public multiaddr) + one
  residential peer; or
- Two residential machines running the node binary with
  `-static-relays` pointing at a public relay; or
- WebSocket/WSS transport through HTTPS egress (design decision,
  not yet taken).

Until then: "relay/DCUtR configured, NAT unmeasured" — the 1.0
checklist box stays empty and visible.
