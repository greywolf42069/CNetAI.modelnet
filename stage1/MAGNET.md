# Magnet sponsorship — canonical derivation

Contract unchanged: `sponsor(bytes32 artifactId, string manifestURI)`.
A magnet URI fits `manifestURI` directly. `artifactId` derives from the
infohash canonically:

- **btih v2** (BitTorrent v2, SHA-256 infohash, 64 hex):
  `artifactId = infohash` (the 32 bytes themselves).
- **btih v1** (SHA-1 infohash, 40 hex or 32-char base32):
  `artifactId = keccak256("modelnet:btih:v1:" || raw 20 infohash bytes)`.
  Domain separation prevents a v1 id colliding with a native SHA-256
  artifact id or a v2 infohash.
- **Hybrid** magnets (both xt values): v2 wins; v1 is preserved in the
  stored canonical magnet as a second `xt`.
- **Stored URI** is canonicalized: `magnet:?xt=urn:btih:<hash>[&xt=...][&dn=<name>]`.
  Trackers (`tr`), peers (`x.pe`), and other params are stripped — length,
  privacy, and no third-party endpoints riding on-chain.
- Frontend parses, displays version/name/derived id/canonical form before
  sending, and the confirm dialog restates it. Indexers verify by
  re-deriving from the stored magnet and comparing to `artifactId`.
