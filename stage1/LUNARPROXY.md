# ModelNet × lunarproxy — Integration Spec (Stage 1 design lane)

Status: DESIGN / PROPOSED. Nothing here is built, deployed, or a partnership.
lunarproxy is Vitalik Buterin's personal open-source project; ModelNet is an
independent project that can interoperate with it the way any OpenAI-compatible
client or endpoint can. Credit where due, no fake affiliation, ever.

## 0. Verified facts about lunarproxy (read 2026-12-16)

Source: `github.com/vbuterin/lunarproxy` (README + config.go read directly;
announced by Vitalik on X 2026-12-15, "still very alpha software").

- **What it is:** one compact local daemon (Go, standard library only, no
  external dependencies) fronting three pluggable backends — **zkAPI**
  (private paid inference), **Tor** (system daemon), **ShadeNet** (local
  CONNECT proxy) — behind a single **OpenAI-compatible API**.
- **API surface:** serves `http://127.0.0.1:8790/v1` by default.
  `POST/GET /v1/*` reverse-proxied to the local `zkapi-clientd` daemon
  (SSE streaming preserved, unbuffered flushing, 15s SSE keep-alive
  comments); `GET /v1/models` stale-while-revalidate cached (persisted
  `models-cache.json`, background refresh every 10 min); `GET /healthz`.
  Optional `Authorization: Bearer <api_key>` on `/v1/*`. JSON 502 when the
  zkapi daemon is down.
- **Provider model — two modes:**
  1. **zkAPI mode** (`--zkapi-mode mainnet|testnet`): inference is bought
     from zkAPI providers; payment privacy via zkAPI notes/leases on
     Ethereum (mainnet or Sepolia testnet). `lunarproxy deposit` wraps the
     funding flow; resumable; never prints tokens.
  2. **Direct mode** (`--zkapi-mode none --direct-api-url URL
     [--direct-api-key]`): any OpenAI-compatible endpoint becomes the
     backend. Trailing `/v1` accepted; without a direct key the client's
     `Authorization` header passes through. Direct endpoints may ride the
     selected transport; ShadeNet requires HTTPS (CONNECT-only proxy).
- **Transport:** `--transport tor|shadenet|direct`. Tor = system daemon
  SOCKS (default 127.0.0.1:9050), not managed by lunarproxy. ShadeNet =
  local proxy (default 127.0.0.1:8118), spawned/supervised if configured,
  stake-to-join membership (`shadenet register-member`, bond at risk).
  lunarproxy never downgrades a transport; zkAPI cover traffic and MCP
  delegation remain Tor-only.
- **Local prompt rewriter:** `--rewriter-url` / `--rewriter-model` point at
  a local OpenAI-compatible LLM (Vitalik's example: Qwen-class local
  model). Strategies: `simple`, `chain` (default; translate through
  Chinese/English and back), `chain-style-a/b`, `chain-double`,
  `semantic`. System/developer messages are replaced with a fixed
  canonical harness prompt before anything leaves the machine. The
  transcript lives in lunarproxy; daemon started with `--clear-rewriter`
  so rewriting happens exactly once. His published stress tests are
  honest about limits: stylometry still matched 75/100 authors after two
  translation rounds (down from 90/100 unrewritten) — rewriting raises
  the cost of attribution, it does not erase it.
- **Supervision/ops:** children supervised with pidfiles, restart budget
  (8×, capped backoff), parent-death signals, instance lock. Config at
  `~/.config/lunarproxy/config.json` (0600, dir 0700), override
  `LUNARPROXY_CONFIG`. Interactive setup wizard on first `start`.
- **No token, no company.** Personal project. Framed by Vitalik as a
  fallback for when closed providers don't offer TEEs.

## 1. The symbiote thesis

lunarproxy protects **the request**: who asked, who paid, how they write.
ModelNet protects **the model**: that the weights exist, are the real
weights, and stay servable after a host delists them.

Neither does the other's job. A private pipe to a model that got deleted
is useless; a perfectly replicated model you can only reach by doxxing
yourself to a provider is a trap. Together: delisted weights, replicated
by slice-serving peers, reached through a proxy that hides the asker.

**Symbiote, not competitor** — same doctrine as Hugging Face. We do not
fork lunarproxy, wrap it, or claim its roadmap. We make ModelNet a thing
lunarproxy users can point at, and lunarproxy a thing ModelNet citizens
can run in front of whatever they query.

## 2. Integration surfaces (ranked by honesty × effort)

### 2.1 ModelNet registry → local rewriter supply (ship first, Stage 1)

The rewriter is the one lunarproxy component that must run **locally** —
which means the user needs local weights, which means weights
distribution, which is literally ModelNet's job.

- A citizen pulls a rewriter-class model (Qwen-class instruct, GGUF) from
  the ModelNet registry by manifest hash, verifies chunks against the
  Merkle root, serves it locally (llama.cpp / ollama / any
  OpenAI-compatible local server), and points
  `--rewriter-url http://127.0.0.1:<port>/v1 --rewriter-model <name>` at it.
- **Delisted models as rewriters:** the MOST WANTED five include
  rewriter-capable instruct models. A model a host removed for being
  "too uncensored" is, for style-normalization purposes, a feature: the
  rewriter's job is to *not* sound like you, and a model with no
  corporate house style is a better blender. Sponsorship leaderboard can
  carry a "rewriter shelf" — most-endangered rewriter-class artifacts.
- **Slice-serving tie-in:** rewriter models are small (single-digit GB
  quantized). "SERVE A SLICE OF [REWRITER]" is a 7GB-tier campaign where
  the slice *is* most of the model. The peer mesh that keeps rewriters
  alive is the same mesh that keeps the fugitives alive.
- What ModelNet must publish for this: manifest + recommended quant +
  a copy-paste `lunarproxy config` snippet per rewriter artifact.
  No code dependency in either direction. This works the day Stage 1
  node software exists, and the *copy* works today (see §5).

### 2.2 ModelNet inference endpoint behind lunarproxy direct mode (Stage 1+)

Direct mode accepts any OpenAI-compatible endpoint. If/when ModelNet
peers serve inference (not just weights), the integration is a config
line, not a protocol:

```
lunarproxy config --zkapi-mode none \
  --direct-api-url https://<endpoint>/v1 \
  --transport tor
```

Honest constraints, stated plainly:

- **Weights ≠ inference.** Stage 1 as specced is distribution +
  replication (§5.7 slices). Serving tokens is a different market
  (latency, GPU, result verification) and is NOT smuggled into Stage 1
  by this document. This surface is a *door*, labeled as such.
- If inference serving ever happens, the provider side should be
  reachable over Tor/ShadeNet so lunarproxy's transport privacy is real
  end-to-end, and payment should be zkAPI-shaped (see §3) rather than
  API keys tied to identity.
- A community-run endpoint (not protocol-run) is the likely first form:
  a citizen with GPUs serves a MOST WANTED model, lunarproxy users point
  direct mode at it. ModelNet's role: the weights they serve came from
  the registry, hash-verified. No protocol endorsement of any endpoint.

### 2.3 zkAPI provider side (research, not a commitment)

zkAPI already has a provider market; ModelNet peers with hardware could
in principle register as zkAPI providers serving registry models. This
needs zkAPI's provider docs/protocol read first — **not yet done, do not
claim feasibility.** Parked as a research question (§6).

## 3. Payments: zkAPI per-request vs MNST citizenship

Complementary, not competing — they buy different things:

| | zkAPI | MNST seat |
|---|---|---|
| Buys | one inference request, privately | citizenship: forum gating, future host-pay multiplier, job priority (pure staking earns zero; Stage 0 has no voting at all) |
| Privacy | payer unlinkable per request (notes/leases) | holder is public on-chain by design |
| Cadence | per-token/per-request, consumable | 1,071 ever, held |
| Failure mode it fixes | "provider knows who asked" | "nobody is paid to keep weights alive" |

Rules that keep them complementary:

- **Never** make MNST a per-request payment token. Seats are citizenship;
  the moment a seat is spent on inference, the nation-state frame dies
  and we're a worse zkAPI.
- Demand signal stays **ETH spent** (sponsorship + seat auction), per
  locked economics. zkAPI spend on third-party providers is not ModelNet
  demand and must not be counted as such.
- If ModelNet-side inference ever exists (§2.2), per-request payment
  should reuse zkAPI-style private payment rather than inventing a
  ModelNet payment rail. We are not building a second zkAPI.
- ShadeNet's stake-to-join bond is a useful precedent for slice-provider
  bonds (§5.2/§5.7): skin-in-the-game for network membership, slashing
  for abuse. Note the pattern; our bond design stays ours.

## 4. Transport alignment: Tor/ShadeNet vs libp2p

- Stage 1 node stack is libp2p + Gossipsub + Kademlia (SPEC §3). That is
  a **distribution** network: peers are known to each other, chunks are
  public, replication is advertised. Privacy of *who holds what* is not
  a Stage 1 goal — custody is proven publicly on purpose.
- lunarproxy transports protect **request origin**. Different layer,
  different threat. Do not bolt Tor onto chunk transfer and call it
  privacy; bulk weight transfer over Tor is slow and rude to the Tor
  network.
- Where they compose: a citizen's *queries* (to remote models, to a
  future inference endpoint, to registry indexers) can ride
  Tor/ShadeNet via lunarproxy; their *replication* rides libp2p in the
  open. One machine, two postures, no confusion about which is which.
- ShadeNet watch item: stake-bonded anonymity transport on Ethereum is
  the closest cousin to ModelNet's bond economics. If ShadeNet matures,
  "serve a slice, route through ShadeNet" is a citizen bundle worth
  documenting. Research only; no dependency.

## 5. Site copy draft — "Works with lunarproxy" (DRAFT, Wolf gate to publish)

Placement: manifesto window footer or constitution-adjacent section.
No partnership claim; credit Vitalik; alpha honesty.

> **WORKS WITH LUNARPROXY**
>
> Vitalik's lunarproxy hides who asked: Tor or ShadeNet for the network,
> zkAPI for the payment, a local model rewriting your prompt so it
> doesn't sound like you.
>
> ModelNet hides nothing. It does the opposite job: the weights
> themselves, replicated by citizens, hash-verified, impossible to
> delist.
>
> His proxy needs a local model to do the rewriting. Local models need
> somewhere to live after a host deletes them. That's us.
>
> Pull a rewriter from the registry. Point lunarproxy at it. Ask the
> big models anything — they won't know it's you, and the model that
> disguised your voice can't be taken away.
>
> Symbiote, not competitor. lunarproxy is Vitalik's project, very alpha,
> no affiliation. We just think the two halves belong together.

Short variant (BBS /ann/ seed or treasury-window aside):

> lunarproxy protects the question. ModelNet protects the model.
> SERVE A SLICE OF THE REWRITER.

## 6. Open questions / research (not silently decided)

1. zkAPI provider protocol: can a ModelNet peer register as a provider
   serving registry weights? Read zkAPI docs before any claim.
2. Rewriter shelf curation: which MOST WANTED / registry artifacts are
   actually good rewriters (instruction-following + style flattening)?
   Needs a benchmark, ideally mirroring lunarproxy's own attribution
   stress tests — run *his* harness on *our* fugitives and publish
   numbers, good or bad.
3. Does the sponsorship leaderboard want a rewriter category, or is that
   scope creep before genesis? (Default: after genesis, data first.)
4. ShadeNet maturity watch: bond size, mainnet status, CONNECT-only
   constraint vs future inference endpoint transport.

## 7. Comms draft for Wolf (DRAFT ONLY — Wolf sends, or nobody does)

Reply angle under Vitalik's lunarproxy post, @5fakb48 voice:

> lunarproxy protects the question. we're building the other half:
> the model itself, replicated so it can't be delisted.
>
> your rewriter needs local weights. local weights need somewhere to
> live. december 25th.
>
> symbiote, not competitor. bark.

Standalone post variant:

> vitalik shipped a proxy so providers don't know who asked.
>
> nobody shipped the part where the model still exists after the host
> deletes it.
>
> that's the country. december 25th, noon CST. 🐕

Rules: no tagging spam, no implying endorsement, no "partnership"
language, one post not a thread war. If he replies, credit and keep it
short. Uncertain = "two weeks, absolutely."
