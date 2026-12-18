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
    census PossessionTranscript carrying the responses themselves (so
    the census re-verifies proofs + digest; no challenger trust or
    allowlist is needed on this path).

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
is refused — rotate_epoch_seed() first. After the round the seed may
be published for audit; transcripts expire by TTL and a new round's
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
    signed statement are bounded — short window, unpredictable sample,
    duplicate-PeerId endpoints lose their diversity hint, relay IP is
    what gets diversity-credited — not eliminated. Repeated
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

import http.client
import ipaddress
import json
import secrets
import ssl
import time
import urllib.parse
from dataclasses import dataclass, field

from . import census as _census
from . import peer as _peer
from . import transport as _transport
from .manifest import (decode_and_validate, artifact_id as _artifact_id,
                       expected_leaf_length)

DEFAULT_TIMEOUT = 10.0
# Challenge issue window: peer refuses expired/over-long windows
# (peer.MAX_CHALLENGE_WINDOW_SECONDS caps it at 300). 60s is generous
# for 64 leaves over a slow link and short against fetch-on-demand.
DEFAULT_CHALLENGE_WINDOW_SECONDS = 60
DEFAULT_CHALLENGE_COUNT = 8
DEFAULT_TRANSCRIPT_TTL = 3600
MAX_ENDPOINTS_PER_ROUND = 512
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


def _fetch(endpoint, method, path, body, cap, timeout):
    """One HTTP request on a fresh connection.

    Returns (status, body_bytes, observed_ip, observed_port) where the
    observed address is getpeername() of the very socket that carried
    the response — measured, never read from headers/body. Redirects
    are returned as-is (callers treat non-200 as failure); the body
    read is bounded at cap+1 with a declared-length pre-check."""
    scheme, host, port, prefix = _parse_endpoint(endpoint)
    if scheme == "https":
        conn = http.client.HTTPSConnection(
            host, port, timeout=timeout,
            context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.connect()
        peername = conn.sock.getpeername()
        observed_ip, observed_port = str(peername[0]), int(peername[1])
        headers = {"Accept": "application/octet-stream",
                   "Connection": "close"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, prefix + path, body=body, headers=headers)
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
        data = resp.read(cap + 1)
        if len(data) > cap:
            raise ObserverError(f"response too large: > {cap} bytes")
        return resp.status, data, observed_ip, observed_port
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


class Challenger:
    """Issues fresh seed-bound possession challenges to live peers.

    epoch_seed: secret seed material for this census round. Default is
    fresh CSPRNG bytes; pass explicit material only if it was secret
    until challenge issuance (a public/predictable seed lets peers
    pre-store exactly the sampled leaves — module docstring). One
    assignment is challenged at most once per epoch seed."""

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
        self._issued = set()       # assignments challenged this seed
        self._accepted = {}        # transcript key -> expires_at
        self._epoch_seed = None
        self.rotate_epoch_seed(epoch_seed)

    @property
    def epoch_seed(self) -> bytes:
        return self._epoch_seed

    def rotate_epoch_seed(self, epoch_seed=None):
        """Start a new census round's seed material. Default: fresh
        CSPRNG bytes. Explicit material must be 16..64 bytes and —
        for the sample to be unpredictable — secret until issuance.
        The accepted-transcript replay registry survives rotation."""
        if epoch_seed is None:
            epoch_seed = secrets.token_bytes(32)
        if not isinstance(epoch_seed, (bytes, bytearray)) \
                or not 16 <= len(epoch_seed) <= 64:
            raise ObserverError("epoch_seed must be 16..64 bytes")
        self._epoch_seed = bytes(epoch_seed)
        self._issued = set()
        return self._epoch_seed

    @staticmethod
    def _transcript_key(t):
        return (bytes(t.peer), bytes(t.artifact_id), t.file_index,
                t.range_lo, t.range_hi, bytes(t.challenge_seed),
                bytes(t.responses_digest))

    def _register(self, transcript, now) -> bool:
        """Replay registry: True first time a transcript is accepted,
        False on any re-presentation. Expired entries are pruned."""
        self._accepted = {k: exp for k, exp in self._accepted.items()
                          if exp > now}
        key = self._transcript_key(transcript)
        if key in self._accepted:
            return False
        if len(self._accepted) >= MAX_TRANSCRIPT_REGISTRY:
            raise ObserverError("transcript registry full")
        self._accepted[key] = transcript.expires_at
        return True

    def accept_transcript(self, transcript, now=None, file_roots=None,
                          file_leaf_counts=None) -> bool:
        """Accept an externally presented transcript as evidence:
        census-valid (binding, freshness, authenticated responses)
        AND never accepted before. A replayed transcript — however
        genuine originally — returns False."""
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
                       now=None) -> ChallengeOutcome:
        """Challenge one live peer for one claimed range.

        Verifies, in order: response status, response peer identity ==
        the statement PeerId addressed, sampled indices == the seed's
        deterministic sample, exact leaf lengths (when file_size is
        given), every Merkle proof against file_root, and the holder
        signature binding (peer, artifact, file, range, seed, nonce,
        window, responses). Only then mints + registers the census
        transcript. Raises ObserverError on any failure — a failed
        challenge mints nothing."""
        peer_id = bytes(peer_id)
        artifact_id = bytes(artifact_id)
        assignment = (peer_id, artifact_id, file_index, range_lo,
                      range_hi, self.challenge_count)
        if assignment in self._issued:
            raise ObserverError(
                "assignment already challenged under this epoch seed; "
                "rotate_epoch_seed() for a fresh unpredictable sample")
        seed = _census.possession_challenge_seed(
            self._epoch_seed, artifact_id, peer_id, file_index,
            range_lo, range_hi, self.challenge_count)
        indices = _census.sampled_leaf_indices(
            seed, self.challenge_count, range_lo, range_hi)
        nonce = secrets.token_bytes(32)
        issued = int(self._clock()) if now is None else int(now)
        expires = issued + self.window_seconds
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
        # Burn the assignment before sending: a failed/timed-out
        # attempt must not become a free retry against the same
        # predictable sample.
        self._issued.add(assignment)
        started = time.monotonic()
        status, body, observed_ip, observed_port = _fetch(
            endpoint, "POST", "/challenge",
            json.dumps(req).encode(),
            _peer.MAX_CHALLENGE_RESPONSE_BYTES, self.timeout)
        elapsed = time.monotonic() - started
        if status != 200:
            raise ObserverError(
                f"challenge refused by {endpoint}: HTTP {status} "
                f"{body[:120]!r}")
        if elapsed > self.window_seconds:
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
            seed, nonce, responses)
        payload = _peer.challenge_signing_payload(
            peer_id, artifact_id, file_index, range_lo, range_hi,
            seed, nonce, issued, expires, digest)
        try:
            pubkey = _transport.pubkey_from_peer_id(peer_id)
        except _transport.TransportError:
            raise ObserverError("peer_id is not an inlined Ed25519 "
                                "libp2p PeerId")
        if not _transport.ed25519_verify(pubkey, payload, signature):
            raise ObserverError(
                "challenge response signature does not verify under "
                "the statement peer identity")
        verified_at = int(self._clock()) if now is None else int(now)
        try:
            transcript = _census.build_possession_transcript(
                peer_id, artifact_id, file_index, range_lo, range_hi,
                epoch_seed=self._epoch_seed,
                challenge_count=self.challenge_count,
                verified_at=verified_at, ttl=self.transcript_ttl,
                responses=responses, file_root=file_root,
                file_leaf_count=file_leaf_count)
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
    absence is reported, never silently dropped."""
    artifact_id: bytes
    file_leaf_counts: tuple
    file_roots: tuple
    epoch_seed: bytes
    statements: tuple = ()
    operator_hints: dict = field(default_factory=dict)
    transcripts: tuple = ()
    observations: tuple = ()
    failures: tuple = ()        # (endpoint, reason) pairs
    local_test_mode: bool = False
    measured_at: int = 0        # latest measurement instant in round

    def census(self, now=None):
        return _census.census_from_statements(
            list(self.statements), self.artifact_id,
            list(self.file_leaf_counts), now=now,
            operator_hints=dict(self.operator_hints),
            possession_transcripts=list(self.transcripts),
            challenge_epoch_seed=self.epoch_seed,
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
                 fetch_have=True):
        self.challenger = challenger or Challenger(
            timeout=timeout, clock=clock)
        self.local_test_mode = bool(local_test_mode)
        self.timeout = _check_timeout(timeout)
        self._clock = clock
        self.fetch_have = bool(fetch_have)

    # -- single-peer observation ------------------------------------------

    def observe_peer(self, endpoint, artifact_id, now=None) \
            -> PeerObservation:
        """Fetch + verify a peer's signed statement for one artifact,
        measuring the serving socket's IP. /have is fetched
        best-effort as a self-reported cross-check only."""
        artifact_id = bytes(artifact_id)
        if len(artifact_id) != 32:
            raise ObserverError("artifact_id must be 32 bytes")
        now = int(self._clock()) if now is None else int(now)
        status, body, observed_ip, observed_port = _fetch(
            endpoint, "GET", f"/statement/{artifact_id.hex()}", None,
            MAX_STATEMENT_RESPONSE_BYTES, self.timeout)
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
                    MAX_HAVE_RESPONSE_BYTES, self.timeout)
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
        for endpoint in endpoints:
            try:
                observations.append(
                    self.observe_peer(endpoint, artifact_id, now=now))
            except ObserverError as e:
                failures.append((endpoint, str(e)))

        # Group by PeerId; withhold hint on conflicting measurements.
        by_peer = {}
        for obs in observations:
            by_peer.setdefault(obs.peer_id, []).append(obs)
        statements, hints, transcripts = [], {}, []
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
                try:
                    # Fresh issuance instant per challenge (now=None):
                    # a long round must not issue challenges already
                    # expired against the peer's clock.
                    outcome = self.challenger.challenge_peer(
                        obs.endpoint, peer_id=peer_id,
                        artifact_id=artifact_id, file_index=fi,
                        range_lo=lo, range_hi=hi,
                        file_root=roots[fi], file_leaf_count=counts[fi],
                        file_size=sizes[fi])
                except ObserverError as e:
                    failures.append((obs.endpoint, str(e)))
                    continue
                if outcome.observed_ip != obs.observed_ip:
                    # Possession proven from a different address than
                    # the statement was measured on: crediting the
                    # statement IP's diversity to another endpoint's
                    # bytes is exactly the relay shape. Discard.
                    failures.append((
                        obs.endpoint,
                        f"challenge served from {outcome.observed_ip}, "
                        f"statement from {obs.observed_ip}; "
                        f"transcript discarded"))
                    continue
                transcripts.append(outcome.transcript)

        measured_at = max(
            [now] + [o.observed_at for o in observations]
            + [t.verified_at for t in transcripts])
        return CensusInputs(
            artifact_id=artifact_id, file_leaf_counts=counts,
            file_roots=roots, epoch_seed=self.challenger.epoch_seed,
            statements=tuple(statements), operator_hints=hints,
            transcripts=tuple(transcripts),
            observations=tuple(observations),
            failures=tuple(failures),
            local_test_mode=self.local_test_mode,
            measured_at=measured_at)
