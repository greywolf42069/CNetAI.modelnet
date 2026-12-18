# Provider risk — read this before you serve real bytes

**Status (December 17, 2026):** ModelNet Stage 0 genesis is December 25,
2026 (contracts only: seat auction, sponsorship escrow, leaderboard).
The Stage 1 protocol is v0.6 prototype code. **No rewards are live. Serving
a slice today earns nothing.** This page exists so that when real-byte
serving opens up, nobody walks into it uninformed.

This is a risk disclosure written by the project, in plain language. It is
**not legal advice**, and it is not a substitute for a lawyer who knows
your jurisdiction. If the stakes below matter to you, get your own advice
before you serve.

## What serving a slice actually means

- You store chunks of an artifact on your disk — the entry tier is a
  **7 GiB slice** — and you serve those chunks to any peer who asks.
- The artifact was put on the registry by **someone else** (a sponsor).
  Sponsoring is permissionless: anyone can pay to register an artifact
  hash. The protocol does not check who they are, whether they own the
  content, or whether the content is what its name claims.
- You verify chunks cryptographically before storing them (Merkle proofs
  against the manifest). That proves the bytes match the registered hash.
  It says nothing about whether the bytes are legal, licensed, safe, or
  honestly labeled.
- Serving is public by design. Your node publishes signed provider
  statements saying "this peer holds these ranges of this artifact," so
  that strangers can find you and download from you. Assume anything you
  serve is attributable to the machine and connection serving it.

## The registry cannot be censored — including by us

- Sponsorship records live in an immutable on-chain contract. There is no
  admin key, no pause button, and no takedown function. **Nobody — not
  the founders, not a court order served on the project — can remove an
  artifact from the registry.** That is the point of the design, and it
  cuts both ways.
- The registry is content-agnostic. It was built for open model weights,
  but nothing in the contract restricts it to models. A sponsored
  artifact could be a movie, a book, a software dump, leaked data, or
  something worse. Sponsorship can even reference a BitTorrent magnet
  (see [`MAGNET.md`](MAGNET.md)), which means the artifact universe is
  effectively "anything anyone has ever torrented."
- Practical consequence: **"the protocol only carries models" is not a
  defense available to you, because it isn't true.** What you serve is
  what you chose to hold. Choose deliberately, artifact by artifact,
  especially while tooling for inspecting what you're holding is young.

## "I only hold a slice" is not a shield you can rely on

- A slice is a range of 256 KiB chunks, not the whole file. But chunks
  are plain bytes, not encrypted or anonymized, and slices from several
  providers reassemble into the complete artifact. That reassembly is the
  product working as intended.
- Whether holding or serving a fragment counts as possession or
  distribution of the whole work is a legal question that **varies by
  jurisdiction and by content type**, and for some categories of illegal
  content the law is strict and unforgiving. Do not assume fragment =
  safe. If you would not be comfortable holding the whole artifact, do
  not hold a slice of it.
- You may also simply not know what you're holding. Manifests carry file
  names and sizes; names can lie. Until inspection tooling matures,
  treat unrecognized artifacts as unknown content, because they are.

## Jurisdiction variance is real

- Copyright terms, exceptions, intermediary-liability rules, data
  protection duties, and content prohibitions differ sharply between
  countries — and sometimes between states/provinces. Content that is
  lawful to host in one place can be unlawful in another, and serving
  peers worldwide means your exposure isn't only about where you sit.
- Model weights specifically sit in unsettled legal territory in many
  places (license terms, export controls, training-data disputes). "Open
  weights" does not automatically mean "free to redistribute everywhere
  forever." Licenses get re-read; that is literally the problem ModelNet
  exists to solve, and solving it technically does not settle it legally.
- Your ISP, hosting provider, employer, school, or landlord may impose
  their own rules on running a public file-serving node, separate from
  the law. Residential connections often prohibit or throttle exactly
  this kind of traffic.

## Takedown notices: what actually happens

- Copyright regimes like the US DMCA and the EU Digital Services Act are
  built around platforms that can remove content. **The ModelNet protocol
  cannot remove anything** — there is no operator with that power.
- What *can* happen: a rights holder or authority identifies your node
  (your IP address is visible to peers; see below) and sends a notice or
  complaint to you, your ISP, or your hosting provider. Your provider may
  act on it under its own terms — throttling, suspension, termination —
  regardless of the merits.
- What *you* can always do: **stop serving that artifact and delete your
  local copy.** That ends your involvement with those bytes. It does not
  remove the artifact from the registry or from other providers, and no
  one can make it do so.
- Safe-harbor protections that shield large platforms may or may not fit
  an individual slice provider; that depends on jurisdiction and facts we
  can't assess for you. Do not assume a platform's legal posture covers
  you.
- If you receive a notice or legal process about content you serve, that
  is a "talk to a lawyer" moment, not a "the protocol will handle it"
  moment. The protocol will not handle it. It can't.

## What the protocol does and doesn't ask of you

It **does** ask you to:

- store chunks on your disk and serve them to unauthenticated peers;
- publish signed statements binding your peer identity to the ranges you
  hold, and answer possession challenges proving you still hold them;
- spend your own bandwidth, disk, and electricity.

It does **not**:

- ask for your legal identity, KYC, or permission from anyone;
- verify licenses, ownership, or content legality on your behalf;
- moderate, curate, or vouch for any artifact in the registry;
- provide legal defense, indemnity, insurance, or a compliance team;
- guarantee payment. Rewards are design, not live code (see below).

Nobody is your employer or your platform here. That independence is the
point — and it means the risk sits with the operator: you.

## Operator hygiene

If you serve, at minimum:

- **Dedicated disk space.** Give the node its own directory or volume with
  a hard size cap, so a bug or a flood can't eat your system disk. Know
  how to delete everything it holds, and test that you can.
- **Bandwidth caps.** Serving is upload-heavy and continuous. Cap it in
  the node config — `-max-serve-bytes-per-sec <bytes>` puts a token
  bucket on chunk serving (0 = unlimited, which is the default, so
  set it explicitly on a capped connection) — and, if you can, at
  your router. Watch your ISP's data caps and fair-use terms;
  overage and throttling bills are yours.
- **IP exposure.** In libp2p-style peer networks, peers you serve and the
  DHT see your IP address and peer ID; provider records are public and
  signed. Assume your serving activity can be logged by anyone watching
  the network, and correlated over time. A relay can hide your IP from
  some peers, but the relay sees your traffic metadata and becomes a
  point of trust and failure. VPNs shift who sees what; they don't make
  serving anonymous, and they add their own terms-of-service questions.
  Do not serve from a connection you need to keep unassociated with this.
- **Logs.** Decide what your node logs, how long you keep it, and who
  could compel or steal it. Logs you don't keep can't leak; logs you do
  keep can also prove what you did and didn't serve. That's a tradeoff,
  not a default — make it on purpose.
- **Keys.** Your peer identity key signs your provider statements. Keep
  it off shared machines, back it up if your standing matters to you, and
  understand that a stolen key can impersonate your node.
- **Machine separation.** Prefer hardware that isn't also your daily
  driver holding your personal files. A public file-serving node is an
  attack surface; current prototype code has BUSY load shedding and
  the opt-in bandwidth cap above, but no production DoS hardening,
  and is for local/test use.

## Exit is always possible

- You can stop serving at any time: kill the process, delete the data
  directory, done. Nothing in the current code penalizes exit, locks your
  bytes, or requires anyone's permission to leave.
- Deleting your copy does not delete the artifact from the network —
  other providers keep serving it. Exit ends *your* exposure going
  forward; it does not rewrite history (past serving, logs held by
  others, notices already sent).
- Future reward rules may pay only for sustained availability — that's a
  payment condition, not an exit penalty — but those rules are not live
  and not final. Judge them when they exist, not before.

## Money: no income promise

- **Rewards are not live.** Stage 0 is contracts only and pays no
  providers. The v0.6 protocol pays nobody; epoch/reward code is
  accounting prototypes and design documents.
- Serving costs real money now — bandwidth, disk wear, electricity — and
  returns nothing now. Any future reward design (rarity/usefulness
  weighted, concave past the 7 GiB tier) is subject to change, may never
  launch, and may never cover your costs.
- Do not buy hardware, sign a hosting contract, or quit anything on the
  expectation of ModelNet income. If you serve today, serve because you
  want the bytes to survive and can afford the cost as a donation of
  resources.

## Before you serve real bytes, check

1. I know which artifacts I'm holding, and I'd defend holding each one
   whole, in my jurisdiction, under my ISP/host's terms.
2. My node has a capped disk allocation and capped bandwidth.
3. I understand my IP and peer ID are public while I serve.
4. I know how to stop serving and delete everything, and I've tested it.
5. I'm not counting on income. There isn't any.
6. If a notice or legal process arrives, I have a plan that isn't
   "the protocol will fix it."

If any line fails, don't serve yet. Run the demo, run the tests, read
[`SPEC.md`](SPEC.md) — and wait for tooling and rules that let you check
the boxes honestly.

---

*This page is part of the protocol documentation and will be updated as
serving tooling, reward rules, and network transport mature. It describes
risks as the project understands them on the date above; it is not legal
advice and creates no attorney–client relationship with anyone.*
