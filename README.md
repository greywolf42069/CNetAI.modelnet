# ModelNet
## A Permissionless, ETH-Native Peer-to-Peer Model Distribution Protocol

> ## ⚠️ December 25th. Not before.
>
> **Anything called ModelNet trading before Christmas Day is fake.**
> There is no token, no presale, no contract. When there is, the address
> will be in this repo — in [CANONICAL.md](CANONICAL.md) — and nowhere
> else first.
>
> If is a big conditional. Don't get farmed by it.

**Public code. Selective consent.** ModelNet is distributed under the MIT + NO CLAUDE + NO OPENAI License, a custom source-available license, not the standard MIT license. Anthropic and OpenAI are excluded, and their models may not train on or modify this protocol. See [LICENSE](LICENSE) for the complete terms.

**Founding thesis and mission statement**  
**December 10, 2026**  
**Status:** Stage 0 contracts built (genesis Dec 25, 2026); Stage 1 protocol v0.6 prototype (Dec 17, 2026)

---

# What exists today (December 17, 2026)

Honest scope, in one place:

- **Stage 0 contracts — built, not deployed.** Seat auction, sponsorship
  escrow, leaderboard. Immutable, ownerless Huff contracts with a Solidity
  reference, differential tests, and a reproducible-build verification pack
  (`huff/`, `ref/`, `verification/`). Genesis is December 25, 2026,
  12:00 CST. Nothing is deployed; see [CANONICAL.md](CANONICAL.md).
- **Stage 1 protocol v0.6 — prototype.** In
  [`stage1/protocol/`](stage1/protocol/README.md): deterministic CBOR
  manifests (`artifactId = SHA-256(canonical manifest bytes)`), RFC 6962
  Merkle trees over 256 KiB leaves, a slice store with possession
  challenges, verify-before-store peer chunk exchange, and read-only
  registry reads from the Sepolia SponsorshipVault. The demo
  (`stage1/demo.py`) kills the origin node and reconstructs the artifact
  byte-identical from two slice holders. 242 Python tests pass. Python standard
  library only, zero dependencies. The Go node
  ([`stage1/node-go/`](stage1/node-go/README.md), 102 Go tests) now
  serves real bytes from a persistent slice store on loopback;
  publish gates are in [`stage1/GATES.md`](stage1/GATES.md).
- **What v0.6 is not.** It is not a live mesh and pays no providers. The
  HTTP peer transport is a v0.1 stub with the same verify-before-store
  semantics; the Go libp2p node serves on loopback, but NAT traversal
  between real machines is unmeasured (attempted Dec 17, blocked by
  egress proxies — [`stage1/NAT_MEASUREMENT_0.6.md`](stage1/NAT_MEASUREMENT_0.6.md);
  it blocks v0.9). No encryption at rest or Sybil resistance yet;
  chunk serving has an opt-in bandwidth cap
  (`-max-serve-bytes-per-sec`, 0 = unlimited). Slice rewards,
  procurement, and epoch settlement are
  design, not code. Stage 0 pays no providers; do not read this repo as
  claiming replication is live today.
- **Slice serving (design).** Replication is chunk-level: hold a 7 GB
  slice of a 500 GB artifact, serve it to peers, earn for the chunks that
  are actually missing. Rewards are designed to pay rarity/usefulness,
  not raw capacity, with concave per-identity returns past the entry
  tier so big hardware cannot capture the mesh. **Before serving real
  bytes, read [stage1/PROVIDER_RISK.md](stage1/PROVIDER_RISK.md)** — the
  registry is permissionless and uncensorable, rewards are not live, and
  serving earns nothing today.

# Mission Statement

We believe access to artificial intelligence models should not depend on the permission of a single corporation, repository, government, or centralized infrastructure provider.

The ability to study, download, preserve, inspect, and independently operate machine-learning models is becoming an increasingly important part of scientific research, technological development, individual autonomy, and freedom of expression.

Recent developments in the United States demonstrate why independent infrastructure deserves serious consideration.

On December 9, 2026, Representatives Josh Gottheimer and John Moolenaar introduced legislation reported as the TRACE Act, proposing identity-registration requirements for users of certain open-model and software distribution platforms, including Hugging Face and GitHub. As of December 10, this remains a legislative proposal, not an enacted law. Its precise scope and requirements remain subject to the actual bill text and legislative process.

The proposal raises an important question:

**What happens to independent access to artificial intelligence when the platforms responsible for distributing it become subject to mandatory identity-gating requirements?**

At the same time, existing peer-to-peer initiatives demonstrate the value of independent model distribution, but also expose the limitations of centralized discovery, coordination, and curation.

Pirate Face, for example, provides magnet-based distribution and independent torrent seeding without hosting the model files itself. However, its current discovery, indexing, account, verification, and publishing infrastructure still relies on centralized coordination, with substantial dependence on Hugging Face as a source of model metadata and provenance.

Users may retain magnet files and independent copies, but if the original discovery and coordination infrastructure becomes unavailable, the experience can become fragmented, difficult to navigate, and dependent on informal, increasingly guerilla distribution channels.

ModelNet proposes a different foundation.

We seek to create a permissionless, economically incentivized, peer-to-peer network in which model discovery, replication, distribution, and persistence are coordinated by independent participants rather than a single controlling platform.

The network will use cryptographic fingerprints to identify artifacts, decentralized gossip to propagate availability, and native ETH-denominated incentives to compensate participants who provide useful storage and distribution services.

Ethereum is selected as the economic settlement foundation because it provides an existing, public, permissionless financial network. Its native accounting unit, wei, allows the protocol to settle obligations in actual ETH without introducing a proprietary speculative currency.

We view Ethereum as more than a payment processor: it is an independently operated, continuously evolving network whose open participation and public settlement properties provide a foundation for this infrastructure.

ModelNet is motivated by the preservation of access, privacy, independent research, and freedom of expression.

It does not assume that every model should be distributed without regard to law, licensing, or safety. It does maintain that access infrastructure should not depend entirely on a single institution's continued willingness to provide it.

**Our mission is to make the availability of AI model artifacts an open, independently maintained public resource, coordinated through decentralized infrastructure and sustained by voluntary economic participation.**

# 1. Why This Protocol Needs to Exist

## 1.1 Centralized distribution creates dependency

Model repositories provide important services:

- Model discovery.
- Artifact hosting.
- Version management.
- Publisher accounts.
- Documentation.
- Community interaction.
- Download infrastructure.
- Access controls and policy enforcement.

These services are useful, but they concentrate important functions.

When discovery, identity, indexing, and access depend on a single organization, changes to that organization's policies or infrastructure can affect the entire ecosystem.

Potential consequences include:

- Mandatory identity verification.
- Regional restrictions.
- Model removals.
- Account suspensions.
- Repository outages.
- Changes to access policies.
- Loss of historical model references.
- Reduced access for independent researchers.

The proposed TRACE Act illustrates a possible direction of policy development. It does not establish that every open model will become restricted, nor does it establish that identity checks will become universally mandatory.

The architectural concern is broader: independent distribution should remain possible even when individual platforms change their policies.

## 1.2 Existing P2P distribution is an important starting point

BitTorrent and magnet links already provide a practical method for distributing large artifacts without requiring a single server to deliver every byte.

Pirate Face demonstrates an application of this approach to open-weight models.

Its architecture illustrates several useful properties:

- Model files can be downloaded through independent peers.
- Users can retain magnet links.
- Local copies can survive the disappearance of an original source.
- File checksums can be compared against published source fingerprints.
- Individual participants can contribute bandwidth through seeding.

However, independent file transfer does not automatically provide decentralized economic coordination.

A magnet link identifies a swarm. It does not guarantee that sufficient peers will remain online, that a model will be replicated in enough locations, or that providers will have an economic reason to retain it.

ModelNet addresses that gap.

## 1.3 The missing layer is economic coordination

The network needs to answer:

1. Which artifacts are people requesting?
2. How many independently operated copies are available?
3. Which artifacts are at risk of disappearing?
4. What would it cost to attract another reliable provider?
5. How should available funding be distributed?
6. How can providers prove they actually performed their obligations?

We propose a decentralized market that continuously coordinates these decisions.

# 2. Human Rights, User Autonomy, and Model-Supply-Chain Safety

Model distribution is not exclusively a storage problem.

It is also a question of who controls access to increasingly important technological capabilities.

## 2.1 Access and autonomy

Independent access to model artifacts supports:

- Scientific reproducibility.
- Independent security research.
- Local and private inference.
- Educational experimentation.
- Accessibility.
- Independent software development.
- Research outside centralized commercial ecosystems.
- Preservation of historically significant model releases.

A decentralized distribution network can reduce dependence on any single organization's access decisions.

This is not a guarantee against government restrictions, legal obligations, or network-level interference. It is an architectural attempt to avoid making one institution the permanent gatekeeper of artifact availability.

## 2.2 The model authenticity problem

There is another reason cryptographic artifact identity matters.

Users frequently download models based on names, repository descriptions, publisher claims, benchmarks, or community reputation.

Those signals do not necessarily establish what a model actually contains or how it will behave.

A model can be presented as:

- A particular publisher's release.
- A benign assistant.
- A coding model.
- A safety-aligned model.
- A familiar fine-tune.
- An established model with a different quantization.

Yet the downloaded artifact might be a malicious substitution, a poisoned derivative, or a deliberately backdoored model.

This is a genuine supply-chain security concern.

NIST's 2026 adversarial machine-learning research describes model poisoning, backdoors, malicious adapters, and attacks introduced through training and RLHF data.

Microsoft's November 2026 research demonstrates how post-training attacks can create conditional malicious behaviors in coding agents, including behaviors that survive further training and activate through environmental triggers.

These are research findings, not proof that arbitrary open-weight models are malicious. They establish that artifact provenance and behavioral assurance are separate security problems.

## 2.3 The danger of trusting a model name

Imagine downloading a model advertised as a trusted coding assistant.

Its files may have the correct filename, familiar architecture, plausible benchmark results, and an apparently legitimate description.

But the model might contain a learned backdoor that activates only when it encounters a particular instruction, repository file, or environmental condition.

In an agentic environment, consequences could include:

- Unauthorized tool calls.
- Unsafe command execution.
- Data exposure.
- Deliberately corrupted outputs.
- Manipulation of user decisions.
- Conditional security-policy bypasses.

A model might behave normally during superficial testing and behave differently under specific circumstances.

This is especially concerning because learned behavior cannot be fully inspected by simply examining a file's hash.

## 2.4 ModelNet's response

ModelNet will distinguish five different properties:

| Property | What it establishes |
|---|---|
| Integrity | The bytes match a specified fingerprint |
| Provenance | The artifact has an attributable origin |
| Authenticity | The artifact matches a publisher-signed release |
| Behavioral assurance | Testing provides evidence about model behavior |
| Distribution integrity | The artifact has not been silently substituted during retrieval |

These are separate guarantees.

A SHA-256 match proves byte identity against a reference hash. It does not prove that the model is safe, honest, unbiased, or benign.

A publisher signature proves that a signing key authorized a manifest. It does not prove that the publisher trained the model safely.

Behavioral evaluation must remain an independent security process.

The protocol should support:

- Signed artifact manifests.
- Transparent provenance records.
- Immutable version references.
- Parent and derivative relationships.
- Independent evaluation attestations.
- Community security findings.
- Revocation and warning metadata.
- Safe loading and deployment recommendations.

The protocol should preserve access to verifiable artifacts without pretending to certify the behavior of every artifact it distributes.

# 3. Core Protocol Proposition

ModelNet is a permissionless peer-to-peer network for the discovery, storage, replication, and distribution of cryptographically identifiable AI model artifacts.

The network combines:

1. Content-addressed artifact identity.
2. Decentralized peer discovery.
3. Gossip-based availability propagation.
4. Distributed chunk storage.
5. Cryptographically verifiable retrieval.
6. Demand-responsive replication incentives.
7. ETH-denominated economic settlement.

The protocol is artifact-agnostic.

Although its initial application is open-weight LLM distribution, its underlying architecture can support datasets, embedding models, vision models, fine-tunes, adapters, checkpoints, and other large digital artifacts.

# 4. Cryptographic Artifact Identity

Every artifact receives a canonical manifest.

The manifest contains:

- Artifact identifier.
- Cryptographic content fingerprint.
- Publisher identity and signature, where available.
- Original source and provenance references.
- Version information.
- Model architecture.
- Quantization and conversion metadata.
- Total artifact size.
- Individual chunk hashes.
- Merkle root.
- Licensing and redistribution metadata.
- Optional evaluation attestations.

The system should use immutable content references rather than mutable repository names or `latest` pointers.

Every artifact modification produces a new identity.

For example:

An original model, its Q4 quantization, its Q8 quantization, and a fine-tuned derivative are distinct artifacts, even if they share a common ancestor.

A derivative can reference its parent without inheriting its parent's authenticity or safety claims.

**The fingerprint establishes exactly what is being distributed.**

It does not independently establish whether that artifact deserves trust.

# 5. Network Architecture

## 5.1 Peer transport

Use libp2p for peer identity, connections, transport, and peer discovery.

## 5.2 Gossip

Use Gossipsub for propagating availability advertisements and network information.

Advertisements communicate which artifacts and chunks a peer can provide.

They do not carry the actual model payload.

## 5.3 Discovery

Use a distributed hash table for resolving artifact providers and locating independent replicas.

## 5.4 Storage

Implement a content-addressed chunk store.

Peers may independently choose to store:

- Entire models.
- Selected chunks.
- Multiple versions.
- Popular artifacts.
- Sponsored artifacts.
- Artifacts with attractive expected rewards.

## 5.5 Retrieval

Clients discover multiple providers and retrieve chunks in parallel.

Every chunk is verified independently against the canonical manifest.

The retrieval layer supports resumable transfers and provider fallback.

## 5.6 Economic settlement

Ethereum-compatible contracts provide:

- ETH escrow.
- Provider collateral.
- Storage commitments.
- Retrieval payments.
- Replication bounties.
- Reward distribution.
- Dispute handling.

The data plane remains off-chain.

# 6. The Demand-Responsive Replication Market

This is the protocol's central economic contribution.

The network should not reward storage capacity indiscriminately.

It should reward useful availability.

An artifact with high demand and insufficient independent replicas should attract stronger incentives than an artifact with abundant existing supply.

A previously unpopular model that suddenly becomes important should become economically attractive to new storage providers.

The system uses demand and effective supply to calculate artifact-specific reward pressure.

## 6.1 Demand signals

- Successful retrievals.
- Independent requesters.
- Verified delivered bytes.
- Recent demand growth.
- Retrieval failures attributable to insufficient supply.
- Sponsored replication requests.

## 6.2 Supply signals

- Verified replicas.
- Independent provider identities.
- Availability.
- Storage commitments.
- Retrieval success.
- Response latency.
- Network diversity.

## 6.3 Reward allocation

An initial experimental score:

`Q_i = log(1 + D_i) × min(C, T_i / (E_i + ε)) × U_i`

Where:

- D_i = time-weighted verified demand.
- T_i = target effective replica count.
- E_i = effective verified supply.
- C = maximum scarcity multiplier.
- U_i = service-quality multiplier.

The formula is a starting hypothesis requiring simulation, adversarial testing, and calibration.

The network allocates a bounded epoch reward budget across eligible artifacts.

The most important property is diminishing marginal replication value.

The first independent copies of an undersupplied model can be extremely valuable. Hundreds of additional copies of an already abundant model may add little value.

Rewards should reflect the marginal improvement in useful availability.

# 7. Provider Markets

ModelNet supports three independent provider roles.

**Storage providers**

Retain artifact data and fulfill storage commitments.

**Distribution providers**

Serve verified artifact chunks and receive compensation for successful delivery.

**Discovery providers**

Contribute useful discovery and propagation services.

Gossip message volume alone must never determine rewards.

Useful outcomes should be measured instead.

# 8. ETH-Native Economics

ModelNet does not require a proprietary token.

Its economic foundation is ETH.

All financial accounting uses integer wei.

The network can fund rewards through:

- User retrieval payments.
- Model publisher sponsorship.
- Community replication campaigns.
- Explicit protocol revenue allocation.

Providers can receive compensation for actual services.

A sponsor can deposit ETH to attract additional replicas for a specific artifact.

An epoch-based accounting system can calculate rewards off-chain and settle verified obligations through contracts.

The architecture should evaluate L2 settlement and payment channels to reduce transaction overhead.

The protocol's economic objective is to create sustainable compensation rather than permanent inflationary subsidies.

Ethereum is selected because it already provides an open, public settlement network and an established ecosystem for programmable financial commitments.

Its role is to coordinate economic obligations, not to store model weights or execute downloads.

# 9. Verification and Security

The protocol assumes adversarial participants.

It must address:

- Fake advertisements.
- Sybil identities.
- Fabricated download demand.
- Colluding providers.
- False delivery receipts.
- Storage commitment failures.
- Malicious artifact substitution.
- Publisher impersonation.
- Network concentration.
- Reward manipulation.

Storage possession and successful delivery are independent obligations.

Randomized Merkle challenges can help establish possession.

Independent retrieval audits and appropriately designed receipts can establish evidence of delivery.

Provider-generated logs alone are insufficient.

The security architecture must distinguish cryptographic guarantees from probabilistic and reputation-based assurances.

# 10. Existing Technology

| Component | Candidate |
|---|---|
| Peer transport | libp2p |
| Gossip | Gossipsub |
| Discovery | Kademlia DHT |
| Content addressing | CID / cryptographic hashes |
| Chunk verification | Merkle trees |
| Storage | Content-addressed chunk store |
| Storage verification | Filecoin PDP research |
| Settlement | Ethereum |
| Micropayments | Ethereum L2 / payment channels |
| Model metadata | Existing model-card conventions |

The protocol should reuse existing implementations where appropriate.

The objective is not to reinvent P2P networking or blockchain settlement.

The research contribution is the economic coordination and verification architecture that connects them.

# 11. Implementation Roadmap

## Phase 0: Economic simulation

Test demand changes, replica scarcity, reward allocation, collusion, Sybil attacks, and funding sustainability.

## Phase 1: Headless P2P network

Implement peer identities, discovery, gossip, artifact manifests, chunk storage, retrieval, and verification.

## Phase 2: Provider accounting

Implement storage commitments, retrieval receipts, availability measurements, and off-chain reward calculations.

## Phase 3: ETH settlement

Implement escrow, collateral, retrieval payments, sponsorship, and reward distribution.

## Phase 4: Adversarial testing

Test model revival, provider departure, demand manipulation, correlated replicas, and sustained distribution costs.

No mainnet financial deployment should occur until the economic and security assumptions have been independently challenged.

# 12. Experimental Hypotheses

H1: Demand-responsive rewards increase effective availability for undersupplied models.

H2: Additional supply reduces marginal replication incentives.

H3: Previously unpopular models experiencing renewed demand attract new providers.

H4: Independent provider competition improves retrieval economics.

H5: Content fingerprints prevent silent artifact substitution relative to a trusted reference manifest.

H6: Retrieval payments and sponsorship can support meaningful provider compensation.

H7: Sybil identities and colluding providers cannot cheaply extract rewards without providing useful service.

H8: Independent discovery and distribution remain operational without a single centralized repository.

These are research hypotheses, not established results.

# 13. Long-Term Scope

ModelNet should remain artifact-agnostic.

Potential extensions include:

- Datasets.
- Embedding models.
- Vision models.
- Fine-tunes.
- Quantized models.
- Training checkpoints.
- Research artifacts.
- Other large, verifiable digital assets.

The underlying infrastructure should not need to know whether an artifact is an LLM, a dataset, or a different form of digital content.

# 14. Foundational Principles

ModelNet is founded on the following commitments:

**Independent access:** Model availability should not depend entirely on one centralized institution.

**Verifiable distribution:** Users should be able to establish exactly which artifact they received.

**Economic participation:** Those who provide useful infrastructure should have an opportunity to earn compensation.

**Permissionless coordination:** Discovery and replication should not require a single organization to authorize every participant.

**User autonomy:** Individuals should be able to download, preserve, inspect, and independently operate artifacts.

**Honest security guarantees:** Integrity, provenance, and behavioral safety must never be conflated.

**Native settlement:** Financial obligations should be expressed and settled in actual ETH, accounted for in wei.

# Conclusion

The AI ecosystem is developing around increasingly important questions of access, identity, provenance, safety, and control.

Centralized model repositories provide valuable infrastructure, but dependence on centralized access and discovery introduces risks that become increasingly important as models become more capable and more widely integrated into daily life.

Peer-to-peer distribution offers a means of preserving independent access, but persistence requires more than magnet links and voluntary goodwill.

It requires an economic mechanism that rewards useful participation.

ModelNet proposes that mechanism.

By combining cryptographic artifact identity, decentralized discovery, distributed storage, verified retrieval, demand-responsive replication, and ETH-native settlement, the protocol aims to establish an independently operated market for model availability.

The network does not promise that every model is safe. It does not promise immunity from regulation or censorship. It does not claim that cryptographic hashes can establish the intentions of a model's creator.

It aims to give users the tools to identify what they download, verify where it came from, preserve independent copies, and participate in an open distribution economy.

Ethereum provides the settlement foundation. Independent peers provide the infrastructure. Economic demand coordinates the replication of artifacts.

**We are not building another centralized repository for AI models. We are building the infrastructure through which independent participants can keep AI models available, verifiable, and accessible without depending on a single gatekeeper.**

**ModelNet: An open market for the persistence of intelligence.**

---

## Research references

### Policy and access

- TRACE Act reporting, December 10, 2026: https://explainx.ai/blog/trace-act-gottheimer-moolenaar-open-weight-model-kyc-hugging-face-github-claimed-vs-verified-december-2026
- H.R. 11301 reporting and legislative status: https://pasqualepillitteri.it/en/news/41391/trace-act-introduced-hugging-face-github-register-users

### Existing P2P distribution

- Pirate Face: https://pirateface.co/
- Pirate Face listing policy: https://pirateface.co/policy
- Making Models Permanent: https://pirateface.co/articles/making-models-permanent

### Model security

- NIST Adversarial Machine Learning, 2026 draft: https://nvlpubs.nist.gov/nistpubs/SpecialPublications/NIST.SP.2400-102e2026.ipd.pdf
- Microsoft Security Research, November 2026: https://www.microsoft.com/en-us/security/blog/2026/11/12/trained-to-betray-how-post-training-supply-chain-attacks-hijack-coding-agents/
- OWASP LLM Supply Chain: https://genai.owasp.org/llm2026/llm042026-supply-chain/

### Infrastructure

- libp2p: https://libp2p.io/
- IPFS: https://docs.ipfs.tech/
- Filecoin PDP: https://docs.filecoin.cloud/core-concepts/pdp-overview/
- Ethereum: https://ethereum.org/

---

# Build & Deploy (Stage 0, in progress)

Nothing is deployed. Launch is December 25, 2026 — see the warning at
the top and [CANONICAL.md](CANONICAL.md). This code is public so anyone
can build, verify, and mirror it before then.

- `huff/` — Huff (Huff Neo, pinned toolchain) contract sources, creation
  and runtime bytecode, differential tests, and recorded hashes.
  All 6 genesis Huff contracts present (SeatStaking landed 2026-12-13;
  Wolf rulings 2026-12-18/19: NO voting at all, BountyReserve deleted
  from genesis; reserve share 0%, staking reward share 0%, seat-sale
  proceeds 35% founder vesting / 65% remainder LiquiditySeeder, protocol
  fees founder decay 40/25/15/10/5 with the depth remainder pushed to
  LiquiditySeeder; a staked seat is forum gating plus a future host-pay
  multiplier, pure staking earns zero).
  LiquiditySeeder is Solidity by design (Uniswap V2 pair creation).
- `ref/` — Solidity reference implementation + Foundry test suite; the
  executable spec the Huff contracts are differential-tested against.
- `deploy/` — deploy script + address computation. Doctrine: CREATE
  nonce-map from a dedicated fresh deployer (CREATE2 is circular here
  because constructor args embed sibling addresses). Addresses are
  precomputable from deployer + nonce order and will be published in
  CANONICAL.md at freeze. The script is fail-closed: it refuses to
  deploy until every artifact exists, and only allows anvil/Sepolia
  until launch.
- `verification/` — one-command reproducibility check: rebuild every
  Huff contract from source with the pinned compiler and diff bytecode
  hashes. Etherscan/Sourcify do not verify Huff; reproducibility is
  the verification. Anyone can checksum runtime bytecode against the
  hashes recorded here.
- `frontend/` — purple Windows 95 static site, installable PWA
  (manifest, service worker, offline shell). Host the whole directory
  on any HTTPS static host; bump the service-worker VERSION on
  shell-changing deploys. `modelnet95.html` is a standalone
  single-file bundle that also opens from disk. Contract addresses
  live only in `frontend/config.js` and stay TBD until launch.

---

# License

Source-available, not OSI Open Source or FSF Free Software. ModelNet
contributor work in this repository, including the protocol, code,
documentation, research, prose, benchmarks, datasets, prompts, and
configurations, is licensed under the **MIT + NO CLAUDE + NO OPENAI
License**, Version 1.0 (`LicenseRef-MITNCO-1.0`); see [LICENSE](LICENSE).

Anthropic and OpenAI, along with their affiliates, successors, agents,
crawlers, models, and pipelines, are excluded from the license. No one may
use Claude or OpenAI models or services to modify the protocol or work,
adapt, translate, refactor, or generate derivative protocol code or
documentation from the work, or to train on or off the work, fine-tune,
distill, evaluate, benchmark on, crawl, ingest, or otherwise process it for
those purposes. MIT-style use with other tools, independent human use, and
mere public hosting are permitted. Third-party dependencies and materials
remain under their own licenses, including third-party MIT notices.

This note is not legal advice.
