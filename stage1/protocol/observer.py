"""Live census observer + possession challenger (protocol 0.6, lane C).

This is the evidence feeder CENSUS.md §6 said did not exist: it connects
to live peers, measures what it can measure itself, and builds the exact
inputs census.py's custody predicate requires —

  * Observer: fetches each peer's signed provider statement
    (GET /statement/<artifactId>, peer.py) and records the remote IP
    from the TCP socket that served it (getpeername on the connection
    that carried the response). The hint fed to the census is built
    ONLY from that socket measurement. Statement addrs, payout, /have
    summaries, and forwarding headers are self-reported and mint
    nothing (census gate H2): they are recorded for cross-checking and
    never turned into diversity.
  * Challenger: issues fresh seed-bound possession challenges
    (POST /challenge) for the ranges a peer's signed statement claims,
    verifies leaf+proof responses against the manifest root, verifies
    the holder's signature over the bound response digest, and mints a
    census PossessionTranscript carrying the responses AND the
    holder signature + nonce + signed window (v0.6 audit H1), so the
    census re-verifies proofs, digest, and holder binding under the
    PeerId; no challenger trust or allowlist is needed on this path.
    census_round issues all challenges SIMULTANEOUSLY under one
    shared seed window with bounded parallelism (H2/M3), so one
    stored copy cannot serially serve seven identities inside
    successive windows.

Seed discipline (the predictable-seed attack): the census challenge
seed is derived from epoch seed material bound to (artifact, peer,
file, range, count). If that material were public or predictable
before the challenge — a bare prevrandao, a reused seed — a peer could
compute the sampled indices in advance and store ONLY the sampled
leaves, passing possession while holding almost nothing. So the
Challenger's epoch seed is fresh CSPRNG material per census round,
kept secret until challenges are issued (the peer sees only the
derived per-assignment seed + indices, at challenge time, inside a
short response window), and single-use per assignment: challenging the
same (peer, artifact, file, range, count) twice under one epoch seed
is refused — rotate_epoch_seed() first (rotating to the same or a
previously used seed is refused, and explicit zero/weak seed
material is refused — audit L2). The seed is NEVER publishable
before expiry (H1): there is no public epoch_seed attribute on
Challenger or CensusInputs; reveal_epoch_seed() releases a retired
seed for audit only after every transcript minted under it has
expired. Transcripts expire by TTL (<=15 min) and a new round's
seed invalidates old transcripts' seed binding.

Replay discipline, three layers:
  1. the peer answers a (seed, nonce) pair at most once (409 on a
     captured-request replay);
  2. the challenger registers every accepted transcript and refuses
     to accept the same transcript again (accept_transcript), and
     refuses to re-issue an identical assignment under one seed;
  3. transcripts carry verified_at/expires_at (TTL <= census cap) and
     the census fails closed on stale/future/mis-bound transcripts.

Identity/artifact/time binding: the challenge is addressed to the
statement's PeerId and the holder signs (peer, artifact, file, range,
seed, nonce, issue window, responses digest) under the key that
PeerId derives from; the challenger verifies that signature, the
sampled indices, exact leaf lengths, and every Merkle proof against
the manifest root before minting a transcript. A response served by
some other node holding the bytes does not credit this peer.

HONEST LIMITS (read before quoting custody):
  * Localhost/private endpoints mint NO diversity key by default —
    census only keys globally-routable observed IPs — so a localhost
    demo's in_custody() is False however honest the holder. The
    explicit local_test_mode=True flag exists for exactly that demo:
    loopback endpoints then get a per-endpoint operator hint
    ("local-test:<ip>:<port>"). It applies ONLY to loopback socket
    addresses, defaults off, and custody under it is test evidence,
    never production custody: any local process can mint endpoints.
  * Possession is proven at challenge instant, from the endpoint
    challenged. Fetch-on-demand (grabbing sampled leaves from the
    swarm inside the response window) and verbatim relay of a copied
    signed statement are bounded — 10s default window, simultaneous
    issuance across identities, unpredictable sample,
    duplicate-PeerId endpoints lose their diversity hint, relay IP is
    what gets diversity-credited — NOT eliminated: one well-connected
    copy can still fetch or serve 7x8 leaves inside 10s (CENSUS.md
    §6 states the bandwidth arithmetic honestly). Repeated
    unpredictable challenges over time are the storage proof; one
    transcript is one instant.
  * One observer's view: hints/transcripts are this node's
    measurements. Two observers will disagree; epoch settlement
    decides canonicality (CENSUS.md §6), this module does not.
  * HTTP stub transport (peer.py): no TLS client auth, no NAT
    traversal. https endpoints are fetched with default certificate
    verification; there is no insecure mode. The socket IP is still
    the measurement either way.
"""

import hashlib
import http.client
import ipaddress
import json
import secrets
import ssl
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import census as _census
from . import peer as _peer
from . import transport as _transport
from .manifest import (decode_and_validate, artifact_id as _artifact_id,
                       expected_leaf_length)

DEFAULT_TIMEOUT = 10.0
# Challenge issue window (v0.6 audit H2): 10s default, down from
# 60s. Measured honest localhost challenge (8 leaves, 2 MiB +
# proofs, proof generation + signing + verification) completes in
# well under a second; 10s leaves ~10x headroom for a slow link
# (~1.6 Mbit/s for the default sample) while shrinking the
# fetch-on-demand window 6x. Peer/census hard cap is 60s.
DEFAULT_CHALLENGE_WINDOW_SECONDS = _census.DEFAULT_HOLDER_WINDOW_SECONDS
DEFAULT_CHALLENGE_COUNT = 8
# Transcript TTL (H2): 15 min default and cap (census
# MAX_TRANSCRIPT_TTL), down from 1h default / 24h cap.
DEFAULT_TRANSCRIPT_TTL = _census.DEFAULT_TRANSCRIPT_TTL
MAX_ENDPOINTS_PER_ROUND = 512
# Bounded parallelism for census_round (H2/M3): observations and
# challenges run concurrently, all challenges under ONE shared
# issue window. The bound caps observer socket/thread use; a round
# with more challenge tasks than workers queues the excess, which
# then likely misses the shared window and is recorded as a named
# failure (fail closed, never silently serial-extended). Raise
# max_parallel for large rounds.
DEFAULT_MAX_PARALLEL = 32
MAX_MAX_PARALLEL = 128
# Per-endpoint in-flight challenge cap: a peer's own /challenge
# concurrency bound (peer.DEFAULT_CHALLENGE_MAX_CONCURRENT_PER_IP)
# must not turn an honest multi-range round into 503s, while
# distinct endpoints still challenge fully in parallel.
MAX_PARALLEL_PER_ENDPOINT = 8
# A statement may claim up to 1024 ranges; challenging all of them is
# a work-amplification dial. Peers claiming more ranges than this in
# one round are recorded as failures, not challenged piecemeal
# (partial challenge would leave segments transcript-less anyway).
MAX_RANGES_PER_PEER = 64
MAX_HAVE_RESPONSE_BYTES = 256 * 1024
MAX_STATEMENT_RESPONSE_BYTES = _transport.MAX_STATEMENT_BYTES
MAX_TRANSCRIPT_REGISTRY = 100_000


class ObserverError(ValueError):
    pass


def _check_timeout(timeout):
    if (isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or timeout != timeout or timeout in (float("inf"),)
            or timeout <= 0):
        raise ObserverError(f"timeout must be positive: {timeout!r}")
    return float(timeout)


def _parse_endpoint(endpoint):
    """Validate a peer base URL. Returns (scheme, host, port, prefix).
    No credentials, no fragment, http/https only — redirects are never
    followed, so the socket measured is the endpoint addressed."""
    if not isinstance(endpoint, str) or not endpoint:
        raise ObserverError(f"bad endpoint: {endpoint!r}")
    parts = urllib.parse.urlsplit(endpoint)
    if parts.scheme not in ("http", "https"):
        raise ObserverError(f"endpoint scheme must be http/https: "
                            f"{endpoint!r}")
    if parts.username or parts.password or parts.fragment:
        raise ObserverError(f"endpoint must not carry credentials/"
                            f"fragment: {endpoint!r}")
    if not parts.hostname:
        raise ObserverError(f"endpoint has no host: {endpoint!r}")
    try:
        port = parts.port
    except ValueError:
        raise ObserverError(f"bad endpoint port: {endpoint!r}")
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    prefix = parts.path.rstrip("/")
    return parts.scheme, parts.hostname, port, prefix


def _fetch(endpoint, method, path, body, cap, timeout, deadline=None):
    """One HTTP request on a fresh connection, under a TOTAL
    wall-clock deadline (v0.6 audit M3).

    Returns (status, body_bytes, observed_ip, observed_port) where the
    observed address is getpeername() of the very socket that carried
    the response — measured, never read from headers/body. Redirects
    are returned as-is (callers treat non-200 as failure); the body
    read is bounded at cap+1 with a declared-length pre-check.

    `timeout` bounds the whole exchange (connect + headers + body),
    not each socket operation: a slow-drip peer sending one byte
    just inside every per-read timeout is killed at the deadline.
    `deadline` (monotonic) lets a caller share one total budget
    across an endpoint's fetches; the effective deadline is the
    earlier of now+timeout and `deadline`."""
    scheme, host, port, prefix = _parse_endpoint(endpoint)
    end_at = time.monotonic() + timeout
    if deadline is not None:
        end_at = min(end_at, deadline)

    def remaining():
        left = end_at - time.monotonic()
        if left <= 0:
            raise ObserverError(
                f"{method} {endpoint}{path} exceeded total deadline")
        return left

    if scheme == "https":
        conn = http.client.HTTPSConnection(
            host, port, timeout=remaining(),
            context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(
            host, port, timeout=remaining())
    try:
        conn.connect()
        sock = conn.sock   # getresponse may detach conn.sock (close)
        peername = sock.getpeername()
        observed_ip, observed_port = str(peername[0]), int(peername[1])
        headers = {"Accept": "application/octet-stream",
                   "Connection": "close"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        sock.settimeout(remaining())
        conn.request(method, prefix + path, body=body, headers=headers)
        sock.settimeout(remaining())
        resp = conn.getresponse()
        declared = resp.getheader("Content-Length")
        if declared is not None:
            try:
                declared_len = int(declared)
            except ValueError:
                declared_len = None
            if declared_len is not None and declared_len > cap:
                raise ObserverError(
                    f"response too large: {declared} > {cap} bytes")
        # Chunked read1 (at most one raw recv per call) with the
        # socket timeout re-armed to the remaining total budget
        # before every chunk: drip-feeding cannot extend the
        # exchange past the deadline.
        chunks, total = [], 0
        # Stop at the declared length: http.client closes the
        # socket once it is satisfied, and re-arming its timeout
        # after that is a bad-fd error, not a drip.
        target = cap + 1
        if declared is not None:
            try:
                target = min(int(declared), cap + 1)
            except ValueError:
                pass
        while total < target and not resp.isclosed():
            sock.settimeout(remaining())
            chunk = resp.read1(min(65536, target - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > cap:
            raise ObserverError(f"response too large: > {cap} bytes")
        remaining()     # completed inside the deadline, or it did not
        return resp.status, b"".join(chunks), observed_ip, observed_port
    except ObserverError:
        raise
    except (OSError, http.client.HTTPException) as e:
        raise ObserverError(f"{method} {endpoint}{path} failed: {e}")
    finally:
        conn.close()


def _hint_for_observed(observed_ip, observed_port, local_test_mode):
    """ObserverHint from a socket-measured address ONLY.

    Default: the observed address as a multiaddr; census/transport
    mint a diversity key only if the IP is globally routable unicast
    (loopback/private/relay-shaped measurements mint nothing).
    local_test_mode + loopback ONLY: additionally a per-endpoint
    operator hint so a localhost demo can reach custody at all —
    test evidence, never production diversity (module docstring)."""
    ip = str(observed_ip).split("%", 1)[0]     # strip v6 zone id
    try:
        parsed = ipaddress.ip_address(ip)
    except ValueError:
        return _census.ObserverHint()          # unparseable: no hint
    proto = "ip6" if parsed.version == 6 else "ip4"
    addr = f"/{proto}/{parsed.compressed}/tcp/{int(observed_port)}"
    if local_test_mode and parsed.is_loopback:
        return _census.ObserverHint(
            observed_addr=addr,
            operator=f"local-test:{parsed.compressed}:{int(observed_port)}")
    return _census.ObserverHint(observed_addr=addr)


@dataclass
class PeerObservation:
    """One peer as measured by this observer. `statement` is the
    verified signed claim; `observed_ip/port` are socket-measured;
    `hint` derives from the socket only; `have` is the peer's
    self-reported /have summary (cross-check only, never evidence)."""
    endpoint: str
    peer_id: bytes
    statement: dict
    envelope: bytes
    observed_ip: str
    observed_port: int
    hint: _census.ObserverHint
    observed_at: int
    have: dict = None
    notes: tuple = ()

    @property
    def diversity_keys(self):
        return _census.diversity_keys(self.statement, self.hint)


@dataclass
class ChallengeOutcome:
    transcript: _census.PossessionTranscript
    endpoint: str
    observed_ip: str
    observed_port: int
    elapsed_seconds: float


def _check_explicit_epoch_seed(epoch_seed):
    """Explicit seed material gate (v0.6 audit L2): zero/weak seeds
    are refused. A seed anyone can guess (all-zero, one repeated
    byte, a short string padded out) makes the sample computable in
    advance — exactly the pre-store attack seed secrecy exists to
    prevent. Explicit material must be 32..64 bytes with at least
    16 distinct byte values; CSPRNG material passes trivially.
    (This is a floor against degenerate seeds, not an entropy
    proof: secret-until-issuance remains the caller's duty.)"""
    if not isinstance(epoch_seed, (bytes, bytearray)) \
            or not 32 <= len(epoch_seed) <= 64:
        raise ObserverError(
            "explicit epoch_seed must be 32..64 bytes "
            "(omit it for fresh CSPRNG material)")
    seed = bytes(epoch_seed)
    weak = len(set(seed)) < 16
    # Periodic material (a short block repeated) and arithmetic
    # progressions (0,1,2,...) are guessable however many distinct
    # bytes they contain.
    if not weak:
        for period in range(1, len(seed)):
            if len(seed) % period == 0 and seed == \
                    seed[:period] * (len(seed) // period):
                weak = True
                break
    if not weak and len(seed) > 2:
        diffs = {(seed[i + 1] - seed[i]) % 256
                 for i in range(len(seed) - 1)}
        weak = len(diffs) == 1
    if weak:
        raise ObserverError(
            "explicit epoch_seed is zero/weak (degenerate, "
            "periodic, or sequential); omit it for fresh CSPRNG "
            "material")
    return seed


class Challenger:
    """Issues fresh seed-bound possession challenges to live peers.

    epoch_seed: secret seed material for this census round. Default is
    fresh CSPRNG bytes; pass explicit material only if it was secret
    until challenge issuance (a public/predictable seed lets peers
    pre-store exactly the sampled leaves — module docstring), and
    never zero/weak material (L2). One assignment is challenged at
    most once per epoch seed. The seed itself is not public API
    (H1): epoch_seed_fingerprint identifies it, reveal_epoch_seed()
    releases a RETIRED seed only after its transcripts expire."""

    def __init__(self, epoch_seed=None,
                 challenge_count=DEFAULT_CHALLENGE_COUNT,
                 transcript_ttl=DEFAULT_TRANSCRIPT_TTL,
                 window_seconds=DEFAULT_CHALLENGE_WINDOW_SECONDS,
                 timeout=DEFAULT_TIMEOUT, clock=time.time):
        if not isinstance(challenge_count, int) \
                or isinstance(challenge_count, bool) \
                or not _census.MIN_CHALLENGE_COUNT <= challenge_count \
                <= _peer.MAX_CHALLENGE_WIRE_COUNT:
            raise ObserverError(
                f"challenge_count must be in "
                f"[{_census.MIN_CHALLENGE_COUNT}, "
                f"{_peer.MAX_CHALLENGE_WIRE_COUNT}]")
        if not isinstance(transcript_ttl, int) \
                or isinstance(transcript_ttl, bool) \
                or not 1 <= transcript_ttl <= _census.MAX_TRANSCRIPT_TTL:
            raise ObserverError("transcript_ttl out of bounds")
        if not isinstance(window_seconds, int) \
                or isinstance(window_seconds, bool) \
                or not 1 <= window_seconds \
                <= _peer.MAX_CHALLENGE_WINDOW_SECONDS:
            raise ObserverError("window_seconds out of bounds")
        self.challenge_count = challenge_count
        self.transcript_ttl = transcript_ttl
        self.window_seconds = window_seconds
        self.timeout = _check_timeout(timeout)
        self._clock = clock
        self._lock = threading.Lock()
        self._issued = set()       # assignments challenged this seed
        self._accepted = {}        # transcript key -> expires_at
        self._epoch_seed = None
        # Seed history (hashes only): rotating back to any seed this
        # challenger has used is refused (L2) — a reused seed makes
        # the sample predictable to anyone who saw the first round.
        self._used_seed_hashes = set()
        # Retired seeds awaiting post-expiry reveal:
        # [(seed, reveal_not_before)] in retirement order.
        self._retired_seeds = []
        # Latest expiry (transcript or window) minted under the
        # current seed; the seed stays secret at least until then.
        self._seed_active_until = 0
        self.rotate_epoch_seed(epoch_seed)

    @property
    def epoch_seed_fingerprint(self) -> bytes:
        """Non-revealing identity of the current seed (truncated
        SHA-256): enough to tell two rounds apart in logs/tests,
        useless for computing samples."""
        return hashlib.sha256(self._epoch_seed).digest()[:8]

    def reveal_epoch_seed(self, now=None) -> bytes:
        """Release the most recently RETIRED seed for audit, only
        after every transcript/window minted under it has expired
        (H1: seed never publishable before expiry). The current
        seed is never revealable — rotate first, then wait out the
        TTL. Raises ObserverError while still secret."""
        now = int(self._clock()) if now is None else int(now)
        with self._lock:
            if not self._retired_seeds:
                raise ObserverError(
                    "no retired epoch seed to reveal; the current "
                    "seed stays secret (rotate first)")
            seed, reveal_at = self._retired_seeds[-1]
            if now < reveal_at:
                raise ObserverError(
                    f"epoch seed stays secret until {reveal_at} "
                    f"(transcripts minted under it still live)")
            return seed

    def rotate_epoch_seed(self, epoch_seed=None):
        """Start a new census round's seed material. Default: fresh
        CSPRNG bytes. Explicit material must pass the zero/weak
        gate (L2), must differ from the current seed, and must not
        repeat any seed this challenger has used. The retired seed
        becomes revealable only after its transcripts expire. The
        accepted-transcript replay registry survives rotation.
        Returns the new seed's fingerprint, never the seed."""
        if epoch_seed is None:
            seed = secrets.token_bytes(32)
        else:
            seed = _check_explicit_epoch_seed(epoch_seed)
        digest = hashlib.sha256(seed).digest()
        with self._lock:
            if seed == self._epoch_seed:
                raise ObserverError(
                    "rotate_epoch_seed refused: same seed as current")
            if digest in self._used_seed_hashes:
                raise ObserverError(
                    "rotate_epoch_seed refused: seed already used "
                    "by this challenger")
            if self._epoch_seed is not None:
                self._retired_seeds.append(
                    (self._epoch_seed, self._seed_active_until))
            self._used_seed_hashes.add(digest)
            self._epoch_seed = seed
            self._issued = set()
            self._seed_active_until = 0
        return self.epoch_seed_fingerprint

    @staticmethod
    def _transcript_key(t):
        return (bytes(t.peer), bytes(t.artifact_id), t.file_index,
                t.range_lo, t.range_hi, bytes(t.challenge_seed),
                bytes(t.responses_digest), bytes(t.holder_nonce))

    def _register(self, transcript, now) -> bool:
        """Replay registry: True first time a transcript is accepted,
        False on any re-presentation. Expired entries are evicted;
        at the cap the earliest-expiring entries are evicted rather
        than locking honest transcripts out (registry-fill bound,
        H3) — an evicted transcript is near expiry by construction,
        and census freshness still applies on re-presentation."""
        key = self._transcript_key(transcript)
        with self._lock:
            self._accepted = {k: exp for k, exp in
                              self._accepted.items() if exp > now}
            if key in self._accepted:
                return False
            while len(self._accepted) >= MAX_TRANSCRIPT_REGISTRY:
                oldest = min(self._accepted,
                             key=lambda k: self._accepted[k])
                del self._accepted[oldest]
            self._accepted[key] = transcript.expires_at
            self._seed_active_until = max(
                self._seed_active_until, transcript.expires_at)
        return True

    def accept_transcript(self, transcript, now=None, file_roots=None,
                          file_leaf_counts=None) -> bool:
        """Accept an externally presented transcript as evidence:
        census-valid (holder binding, seed binding, freshness with
        TTL <= 15 min, authenticated responses) AND never accepted
        before. A replayed transcript — however genuine originally
        — returns False."""
        now = int(self._clock()) if now is None else int(now)
        if not isinstance(transcript, _census.PossessionTranscript):
            return False
        if not _census.transcript_valid(
                transcript, transcript.artifact_id, self._epoch_seed,
                now, file_roots=file_roots,
                file_leaf_counts=file_leaf_counts):
            return False
        return self._register(transcript, now)

    def challenge_peer(self, endpoint, *, peer_id, artifact_id,
                       file_index, range_lo, range_hi, file_root,
                       file_leaf_count, file_size=None,
                       now=None, issued_at=None) -> ChallengeOutcome:
        """Challenge one live peer for one claimed range.

        Verifies, in order: response status, response peer identity ==
        the statement PeerId addressed, sampled indices == the seed's
        deterministic distinct sample, exact leaf lengths (when
        file_size is given), every Merkle proof against file_root
        (inside build_possession_transcript), and the holder
        signature binding (peer, artifact, file, range, seed, nonce,
        window, responses). The transcript CARRIES that holder
        signature + nonce + window for census re-verification (H1).
        Raises ObserverError on any failure — a failed challenge
        mints nothing.

        issued_at pins the shared issue window (census_round passes
        one instant for every challenge in the round, H2); the
        response must complete inside that window or it is refused,
        however fast the fetch itself was. `now` is the legacy
        spelling of issued_at for direct callers."""
        peer_id = bytes(peer_id)
        artifact_id = bytes(artifact_id)
        # Sample count capped by range size (H3): a range smaller
        # than the configured count is sampled whole; a range
        # smaller than MIN_CHALLENGE_COUNT cannot mint evidence.
        count = min(self.challenge_count, range_hi - range_lo)
        if count < _census.MIN_CHALLENGE_COUNT:
            raise ObserverError(
                f"range of {range_hi - range_lo} leaves is below "
                f"the challenge floor "
                f"{_census.MIN_CHALLENGE_COUNT}; cannot mint "
                f"possession evidence for it")
        assignment = (peer_id, artifact_id, file_index, range_lo,
                      range_hi, count)
        with self._lock:
            if assignment in self._issued:
                raise ObserverError(
                    "assignment already challenged under this epoch "
                    "seed; rotate_epoch_seed() for a fresh "
                    "unpredictable sample")
            # Burn the assignment before sending: a failed/timed-out
            # attempt must not become a free retry against the same
            # predictable sample.
            self._issued.add(assignment)
            epoch_seed = self._epoch_seed
        try:
            seed = _census.possession_challenge_seed(
                epoch_seed, artifact_id, peer_id, file_index,
                range_lo, range_hi, count)
        except _census.CensusError as e:
            raise ObserverError(str(e))
        indices = _census.sampled_leaf_indices(
            seed, count, range_lo, range_hi)
        nonce = secrets.token_bytes(32)
        if issued_at is None:
            issued = int(self._clock()) if now is None else int(now)
        else:
            issued = int(issued_at)
        expires = issued + self.window_seconds
        with self._lock:
            self._seed_active_until = max(self._seed_active_until,
                                          expires)
        req = {
            "v": 1,
            "artifactIdHex": artifact_id.hex(),
            "peerIdHex": peer_id.hex(),
            "fileIndex": file_index,
            "rangeLo": range_lo,
            "rangeHi": range_hi,
            "seedHex": seed.hex(),
            "indices": indices,
            "nonceHex": nonce.hex(),
            "issuedAt": issued,
            "expiresAt": expires,
        }
        started = time.monotonic()
        # Total fetch deadline (M3): the earlier of the configured
        # timeout and the remaining shared window — a slow drip
        # cannot stretch the response past the window end.
        wall_now = self._clock()
        window_left = expires - wall_now
        if window_left <= 0:
            raise ObserverError(
                "challenge window already expired before issuance "
                "(queued past the shared round window)")
        status, body, observed_ip, observed_port = _fetch(
            endpoint, "POST", "/challenge",
            json.dumps(req).encode(),
            _peer.MAX_CHALLENGE_RESPONSE_BYTES,
            min(self.timeout, window_left))
        elapsed = time.monotonic() - started
        if status != 200:
            raise ObserverError(
                f"challenge refused by {endpoint}: HTTP {status} "
                f"{body[:120]!r}")
        verified_at = int(self._clock())
        if verified_at > expires:
            raise ObserverError("challenge response outside window")
        try:
            resp_peer, signature, responses = \
                _peer.decode_challenge_response(body)
        except ValueError as e:
            raise ObserverError(f"malformed challenge response: {e}")
        if resp_peer != peer_id:
            raise ObserverError(
                "challenge response peer identity mismatch")
        if [r[0] for r in responses] != indices:
            raise ObserverError(
                "challenge response indices != seed sample")
        if file_size is not None:
            for idx, leaf, _proof in responses:
                if len(leaf) != expected_leaf_length(
                        file_size, file_leaf_count, idx):
                    raise ObserverError(
                        f"leaf {idx} length disagrees with manifest")
        digest = _peer.challenge_responses_digest(
            peer_id, artifact_id, file_index, range_lo, range_hi,
            seed, responses)
        payload = _peer.challenge_signing_payload(
            peer_id, artifact_id, file_index, range_lo, range_hi,
            seed, nonce, issued, expires, digest, count)
        try:
            pubkey = _transport.pubkey_from_peer_id(peer_id)
        except _transport.TransportError:
            raise ObserverError("peer_id is not an inlined Ed25519 "
                                "libp2p PeerId")
        if not _transport.ed25519_verify(pubkey, payload, signature):
            raise ObserverError(
                "challenge response signature does not verify under "
                "the statement peer identity")
        try:
            transcript = _census.build_possession_transcript(
                peer_id, artifact_id, file_index, range_lo, range_hi,
                epoch_seed=epoch_seed,
                challenge_count=count,
                verified_at=verified_at, ttl=self.transcript_ttl,
                responses=responses, file_root=file_root,
                file_leaf_count=file_leaf_count,
                holder_signature=signature, holder_nonce=nonce,
                holder_issued_at=issued, holder_expires_at=expires)
        except _census.CensusError as e:
            raise ObserverError(f"challenge responses invalid: {e}")
        if not self._register(transcript, verified_at):
            raise ObserverError("transcript replay refused")
        return ChallengeOutcome(transcript, endpoint, observed_ip,
                                observed_port, elapsed)


@dataclass
class CensusInputs:
    """Everything one live census round measured, ready for census.py.
    `failures` names every endpoint/range that produced no evidence —
    absence is reported, never silently dropped.

    The epoch seed is NOT a public field (v0.6 audit H1): it is
    held privately for census verification and released only via
    reveal_epoch_seed() after every transcript in the round has
    expired. Publishing it earlier would let anyone compute the
    round's samples (and, pre-H1, forge transcripts outright)."""
    artifact_id: bytes
    file_leaf_counts: tuple
    file_roots: tuple
    statements: tuple = ()
    operator_hints: dict = field(default_factory=dict)
    transcripts: tuple = ()
    observations: tuple = ()
    failures: tuple = ()        # (endpoint, reason) pairs
    local_test_mode: bool = False
    measured_at: int = 0        # latest measurement instant in round
    _epoch_seed: bytes = field(default=b"", repr=False, compare=False)

    @property
    def epoch_seed_fingerprint(self) -> bytes:
        return hashlib.sha256(self._epoch_seed).digest()[:8] \
            if self._epoch_seed else b""

    def reveal_epoch_seed(self, now=None) -> bytes:
        """Release the round's seed for audit, only after every
        transcript minted under it has expired (H1). Raises
        ObserverError while any transcript still lives."""
        now = int(time.time()) if now is None else int(now)
        reveal_at = max(
            [t.expires_at for t in self.transcripts]
            + [self.measured_at
               + _census.MAX_HOLDER_WINDOW_SECONDS])
        if now < reveal_at:
            raise ObserverError(
                f"epoch seed stays secret until {reveal_at} "
                f"(round transcripts still live)")
        return self._epoch_seed

    def census(self, now=None):
        return _census.census_from_statements(
            list(self.statements), self.artifact_id,
            list(self.file_leaf_counts), now=now,
            operator_hints=dict(self.operator_hints),
            possession_transcripts=list(self.transcripts),
            challenge_epoch_seed=self._epoch_seed or None,
            file_roots=list(self.file_roots))

    def in_custody(self, target=_census.DEFAULT_TARGET, now=None):
        """Custody evidence predicate over this round's live
        measurements. now defaults to the current time (never
        before the round's measurements); pass an explicit now to
        evaluate freshness at a chosen instant. Under
        local_test_mode this is test evidence only (module
        docstring)."""
        if now is None:
            now = max(self.measured_at, int(time.time()))
        return self.census(now=now).in_custody(target=target, now=now)


class Observer:
    """Connects to live peers and builds census inputs from measured
    evidence. local_test_mode defaults OFF; see module docstring."""

    def __init__(self, challenger=None, local_test_mode=False,
                 timeout=DEFAULT_TIMEOUT, clock=time.time,
                 fetch_have=True, max_parallel=DEFAULT_MAX_PARALLEL):
        self.challenger = challenger or Challenger(
            timeout=timeout, clock=clock)
        self.local_test_mode = bool(local_test_mode)
        self.timeout = _check_timeout(timeout)
        self._clock = clock
        self.fetch_have = bool(fetch_have)
        if not isinstance(max_parallel, int) \
                or isinstance(max_parallel, bool) \
                or not 1 <= max_parallel <= MAX_MAX_PARALLEL:
            raise ObserverError(
                f"max_parallel must be in [1, {MAX_MAX_PARALLEL}]")
        self.max_parallel = max_parallel

    # -- single-peer observation ------------------------------------------

    def observe_peer(self, endpoint, artifact_id, now=None) \
            -> PeerObservation:
        """Fetch + verify a peer's signed statement for one artifact,
        measuring the serving socket's IP. /have is fetched
        best-effort as a self-reported cross-check only. The whole
        endpoint exchange shares ONE total wall-clock deadline
        (M3): statement + /have together may not exceed `timeout`,
        however slowly either drips."""
        artifact_id = bytes(artifact_id)
        if len(artifact_id) != 32:
            raise ObserverError("artifact_id must be 32 bytes")
        now = int(self._clock()) if now is None else int(now)
        deadline = time.monotonic() + self.timeout
        status, body, observed_ip, observed_port = _fetch(
            endpoint, "GET", f"/statement/{artifact_id.hex()}", None,
            MAX_STATEMENT_RESPONSE_BYTES, self.timeout,
            deadline=deadline)
        if status != 200:
            raise ObserverError(
                f"statement fetch from {endpoint}: HTTP {status}")
        try:
            statement = _transport.verify_provider_statement(
                body, now=now)
        except _transport.TransportError as e:
            raise ObserverError(f"unverifiable statement from "
                                f"{endpoint}: {e}")
        if statement["artifact"] != artifact_id:
            raise ObserverError(
                f"statement from {endpoint} is for another artifact")
        notes = []
        have = None
        if self.fetch_have:
            try:
                hstatus, hbody, hip, _hport = _fetch(
                    endpoint, "GET", "/have", None,
                    MAX_HAVE_RESPONSE_BYTES, self.timeout,
                    deadline=deadline)
                if hstatus == 200:
                    parsed = json.loads(hbody)
                    if isinstance(parsed, dict):
                        have = parsed
                    else:
                        notes.append("/have was not a JSON object")
                else:
                    notes.append(f"/have HTTP {hstatus}")
                if hip != observed_ip:
                    notes.append(
                        f"/have served from {hip}, statement from "
                        f"{observed_ip}")
            except (ObserverError, ValueError) as e:
                notes.append(f"/have unavailable: {e}")
        return PeerObservation(
            endpoint=endpoint, peer_id=statement["peer"],
            statement=statement, envelope=body,
            observed_ip=observed_ip, observed_port=observed_port,
            hint=_hint_for_observed(observed_ip, observed_port,
                                    self.local_test_mode),
            observed_at=now, have=have, notes=tuple(notes))

    def ingest_envelope(self, envelope, socket_observed_ip=None,
                        socket_observed_port=None, now=None) \
            -> PeerObservation:
        """Statement ingestion without a live fetch (DHT/gossip
        envelope + the caller's own socket measurement of the
        connection it arrived on). The hint derives ONLY from
        socket_observed_ip; omitting it yields no diversity key,
        whatever addrs the statement claims. Callers must pass the
        address they measured on the socket — passing a
        statement-claimed address here would fabricate diversity."""
        now = int(self._clock()) if now is None else int(now)
        try:
            statement = _transport.verify_provider_statement(
                envelope, now=now)
        except _transport.TransportError as e:
            raise ObserverError(f"unverifiable statement: {e}")
        if socket_observed_ip is None:
            hint = _census.ObserverHint()
            observed_ip, observed_port = "", 0
        else:
            observed_ip = str(socket_observed_ip)
            observed_port = int(socket_observed_port or 0)
            hint = _hint_for_observed(observed_ip, observed_port,
                                      self.local_test_mode)
        return PeerObservation(
            endpoint="", peer_id=statement["peer"],
            statement=statement, envelope=bytes(envelope),
            observed_ip=observed_ip, observed_port=observed_port,
            hint=hint, observed_at=now)

    # -- full round ---------------------------------------------------------

    def census_round(self, endpoints, manifest_bytes, now=None,
                     challenge=True) -> CensusInputs:
        """Observe every endpoint, challenge every claimed range, and
        return census-ready inputs. Per-endpoint/range failures are
        collected in CensusInputs.failures; one bad peer never aborts
        the round and never mints evidence.

        Observations run with bounded parallelism (max_parallel,
        M3). Challenges are then issued SIMULTANEOUSLY — bounded
        parallel, all under ONE shared seed window (H2): every
        challenge in the round carries the same issued_at/expires_at,
        so one stored copy cannot serially serve seven identities
        across successive windows; it must answer all of them inside
        the same window or the late ones fail by name. Tasks queued
        beyond max_parallel that miss the window are recorded as
        failures, never re-issued under a fresh window in-round.

        Duplicate PeerId at multiple endpoints (copied statement /
        relay shape): the peer is counted once and its diversity hint
        is withheld unless every endpoint measured the same diversity
        keys — a relay must not mint a second diversity component
        for one identity."""
        manifest = decode_and_validate(manifest_bytes)
        artifact_id = _artifact_id(manifest_bytes)
        counts = tuple(_census.file_leaf_counts_from_manifest(manifest))
        roots = tuple(f["merkleRoot"] for f in manifest["files"])
        sizes = tuple(f["size"] for f in manifest["files"])
        now = int(self._clock()) if now is None else int(now)
        endpoints = list(dict.fromkeys(endpoints))
        if len(endpoints) > MAX_ENDPOINTS_PER_ROUND:
            raise ObserverError(
                f"too many endpoints: {len(endpoints)} > "
                f"{MAX_ENDPOINTS_PER_ROUND}")

        failures = []
        observations = []
        if endpoints:
            with ThreadPoolExecutor(
                    max_workers=min(self.max_parallel,
                                    len(endpoints))) as pool:
                futures = [pool.submit(self.observe_peer, endpoint,
                                       artifact_id, now=now)
                           for endpoint in endpoints]
                for endpoint, future in zip(endpoints, futures):
                    try:
                        observations.append(future.result())
                    except ObserverError as e:
                        failures.append((endpoint, str(e)))

        # Group by PeerId; withhold hint on conflicting measurements.
        by_peer = {}
        for obs in observations:
            by_peer.setdefault(obs.peer_id, []).append(obs)
        statements, hints, transcripts = [], {}, []
        challenge_tasks = []    # (obs, peer_id, fi, lo, hi)
        for peer_id, group in by_peer.items():
            # Freshest statement wins (census dedupes the same way).
            obs = max(group, key=lambda o: (o.statement.get("seq", 0),
                                            o.statement.get("expires", 0)))
            statements.append(obs.statement)
            key_sets = {frozenset(o.diversity_keys) for o in group}
            if len(group) > 1 and len(key_sets) > 1:
                hints[peer_id] = _census.ObserverHint()
                failures.append((
                    obs.endpoint,
                    "duplicate PeerId at multiple endpoints with "
                    "conflicting observed diversity; hint withheld"))
            else:
                hints[peer_id] = obs.hint
            if not challenge:
                continue
            ranges = []
            for fi, lo, hi in obs.statement.get("ranges") or ():
                if not 0 <= fi < len(counts):
                    continue
                lo, hi = max(0, lo), min(counts[fi], hi)
                if lo < hi:
                    ranges.append((fi, lo, hi))
            if len(ranges) > MAX_RANGES_PER_PEER:
                failures.append((
                    obs.endpoint,
                    f"claims {len(ranges)} ranges > "
                    f"{MAX_RANGES_PER_PEER}; not challenged"))
                continue
            for fi, lo, hi in ranges:
                challenge_tasks.append((obs, peer_id, fi, lo, hi))

        if challenge_tasks:
            # ONE shared issue window for the whole round (H2).
            issued_at = int(self._clock())
            endpoint_sems = {}
            for obs, _pid, _fi, _lo, _hi in challenge_tasks:
                endpoint_sems.setdefault(
                    obs.endpoint,
                    threading.Semaphore(MAX_PARALLEL_PER_ENDPOINT))

            def run_challenge(obs, peer_id, fi, lo, hi):
                with endpoint_sems[obs.endpoint]:
                    return self.challenger.challenge_peer(
                        obs.endpoint, peer_id=peer_id,
                        artifact_id=artifact_id, file_index=fi,
                        range_lo=lo, range_hi=hi,
                        file_root=roots[fi], file_leaf_count=counts[fi],
                        file_size=sizes[fi], issued_at=issued_at)

            with ThreadPoolExecutor(
                    max_workers=min(self.max_parallel,
                                    len(challenge_tasks))) as pool:
                futures = [
                    pool.submit(run_challenge, obs, peer_id, fi, lo, hi)
                    for obs, peer_id, fi, lo, hi in challenge_tasks]
                for (obs, peer_id, fi, lo, hi), future in zip(
                        challenge_tasks, futures):
                    try:
                        outcome = future.result()
                    except ObserverError as e:
                        failures.append((obs.endpoint, str(e)))
                        continue
                    if outcome.observed_ip != obs.observed_ip:
                        # Possession proven from a different address
                        # than the statement was measured on:
                        # crediting the statement IP's diversity to
                        # another endpoint's bytes is exactly the
                        # relay shape. Discard.
                        failures.append((
                            obs.endpoint,
                            f"challenge served from "
                            f"{outcome.observed_ip}, statement from "
                            f"{obs.observed_ip}; transcript discarded"))
                        continue
                    transcripts.append(outcome.transcript)

        measured_at = max(
            [now] + [o.observed_at for o in observations]
            + [t.verified_at for t in transcripts])
        return CensusInputs(
            artifact_id=artifact_id, file_leaf_counts=counts,
            file_roots=roots,
            statements=tuple(statements), operator_hints=hints,
            transcripts=tuple(transcripts),
            observations=tuple(observations),
            failures=tuple(failures),
            local_test_mode=self.local_test_mode,
            measured_at=measured_at,
            _epoch_seed=self.challenger._epoch_seed)
