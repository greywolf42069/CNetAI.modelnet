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
material is refused — audit L2). Seed lifecycle (re-audit F4):
census_round claims one seed generation for the round — rotating
first if the current seed already served a round or any assignment —
and retires it when the round ends, so a second round always runs
under a fresh seed and no post-round assignment is issued under a
round's seed. The seed is NEVER publishable before expiry (H1):
there is no public epoch_seed attribute on Challenger or
CensusInputs; reveal_epoch_seed() releases a retired seed for audit
only after every transcript minted under it has expired, and a
successful reveal atomically retires/marks the seed revealed —
no assignment is ever issued under a revealed seed (in-flight
assignments block reveal until their potential transcript expiry).
Pruning a retired generation leaves a reveal-not-before tombstone
keyed by the seed hash, so bounding retained generations never
shortens the secrecy gate; if even the tombstone is gone,
CensusInputs falls back to measured_at + max holder window +
max transcript TTL before revealing.
Transcripts expire by TTL (<=15 min) and a new round's seed
invalidates old transcripts' seed binding for accept_transcript.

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
import heapq
import ipaddress
import json
import math
import secrets
import socket
import ssl
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, wait as _futures_wait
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
# Response head cap for the raw deadline reader (F1): status line +
# headers beyond this are refused, never buffered unboundedly while
# a peer drips them.
MAX_RESPONSE_HEADER_BYTES = 64 * 1024
# census_round future grace (F1): after the phase's own deadline
# budget (observation waves x timeout; challenge window), futures
# still running are abandoned and named as failures rather than
# pinning the round — the fetch watchdog should have killed them
# long before; this bounds even a thread pinned outside _fetch.
ROUND_FUTURE_GRACE_SECONDS = 5.0
# Declared Content-Length digit bound (final v0.6 audit F1): the
# digit count is checked BEFORE int(), so a head full of digits
# (5000-digit values trip Python's int-conversion limit and used
# to escape as a bare ValueError) is refused as malformed. 19
# digits covers every cap this client enforces with orders of
# magnitude to spare; longer is malformed, never converted.
MAX_CONTENT_LENGTH_DIGITS = 19
# Same bound for chunk-size hex digits (16 hex digits = 64 bits).
MAX_CHUNK_SIZE_DIGITS = 16


class ObserverError(ValueError):
    pass


def _peer_failure_reason(error):
    """Failure naming for census_round (final v0.6 audit F1): an
    ObserverError already names itself; any other per-peer
    exception is recorded with its type, never propagated — one
    bad peer never aborts the round."""
    if isinstance(error, ObserverError):
        return str(error)
    return f"unexpected {type(error).__name__}: {error}"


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
    host = parts.hostname
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        # Hostname: IDNA-encode to punycode ASCII (final v0.6
        # audit F1) so DNS, TLS SNI, and the Host header all carry
        # the same ASCII name. A raw unicode host used to reach
        # the iso-8859-1 request encode and escape as a bare
        # UnicodeEncodeError (or go out as wrong latin-1 bytes).
        # Invalid labels (empty/overlong) refuse here, named.
        try:
            host = host.encode("idna").decode("ascii")
        except (UnicodeError, ValueError):
            raise ObserverError(
                f"bad endpoint host: {endpoint!r}")
        if not host or any(c not in
                           "abcdefghijklmnopqrstuvwxyz"
                           "0123456789._-" for c in host):
            raise ObserverError(
                f"bad endpoint host: {endpoint!r}")
    prefix = parts.path.rstrip("/")
    return parts.scheme, host, port, prefix


def _deadline_remaining(end_at, label):
    left = end_at - time.monotonic()
    if left <= 0:
        raise ObserverError(f"{label} exceeded total deadline")
    return left


def _resolve_endpoint(host, port, end_at, label):
    """Resolve host to sockaddr list inside the total deadline (F1).

    IP literals skip DNS. Hostnames resolve on a daemon thread joined
    only until the deadline: getaddrinfo has no timeout parameter and
    a hanging resolver must not pin the observer past its budget —
    the abandoned thread's result is discarded when it returns."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.version == 6:
            return [(socket.AF_INET6, socket.SOCK_STREAM, 0, "",
                     (host, port, 0, 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "",
                 (host, port))]
    outcome = {}

    def resolve():
        try:
            outcome["addrs"] = socket.getaddrinfo(
                host, port, 0, socket.SOCK_STREAM)
        except (OSError, UnicodeError) as e:
            outcome["error"] = e

    thread = threading.Thread(target=resolve, daemon=True,
                              name="observer-dns")
    thread.start()
    thread.join(_deadline_remaining(end_at, label))
    if thread.is_alive():
        raise ObserverError(f"{label} exceeded total deadline "
                            f"(DNS resolution)")
    if "error" in outcome:
        raise ObserverError(f"{label} failed: {outcome['error']}")
    if not outcome.get("addrs"):
        raise ObserverError(f"{label} failed: no addresses for {host}")
    return outcome["addrs"]


class _DeadlineReader:
    """Buffered socket reader where EVERY recv re-arms the socket
    timeout to the remaining total budget (F1). This is the header
    slow-drip fix: http.client.getresponse() reads the status line
    and headers internally under one per-recv timeout set before the
    call, so a peer dripping one header byte just inside that
    timeout extends the exchange indefinitely. Here the head, the
    chunk framing, and the body all read through this reader, and a
    watchdog thread additionally shutdown()s the socket at the
    deadline to kill connect/TLS-handshake/send phases."""

    def __init__(self, sock, end_at, label):
        self._sock = sock
        self._end_at = end_at
        self._label = label
        self._buf = bytearray()
        self._eof = False

    def _fill(self):
        """One recv into the buffer. False at clean EOF."""
        if self._eof:
            return False
        try:
            self._sock.settimeout(
                _deadline_remaining(self._end_at, self._label))
            chunk = self._sock.recv(65536)
        except (socket.timeout, TimeoutError):
            raise ObserverError(
                f"{self._label} exceeded total deadline")
        except OSError as e:
            if time.monotonic() >= self._end_at:
                raise ObserverError(
                    f"{self._label} exceeded total deadline")
            raise ObserverError(f"{self._label} failed: {e}")
        if not chunk:
            if time.monotonic() >= self._end_at:
                raise ObserverError(
                    f"{self._label} exceeded total deadline")
            self._eof = True
            return False
        self._buf += chunk
        return True

    def read_exact(self, n):
        while len(self._buf) < n:
            if not self._fill():
                raise ObserverError(
                    f"{self._label} failed: incomplete response "
                    f"({len(self._buf)} of {n} bytes)")
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def read_line(self, cap):
        """One CRLF/LF-terminated line, terminator stripped."""
        while True:
            idx = self._buf.find(b"\n")
            if idx >= 0:
                if idx > cap:
                    raise ObserverError(
                        f"{self._label} failed: overlong line")
                line = bytes(self._buf[:idx]).rstrip(b"\r")
                del self._buf[:idx + 1]
                return line
            if len(self._buf) > cap:
                raise ObserverError(
                    f"{self._label} failed: overlong line")
            if not self._fill():
                raise ObserverError(
                    f"{self._label} failed: incomplete response")

    def read_head(self, cap):
        """Status line + headers up to the blank line, as text lines.
        Accepts CRLF or bare-LF framing; caps the whole head."""
        while True:
            crlf = self._buf.find(b"\r\n\r\n")
            lf = self._buf.find(b"\n\n")
            candidates = [(i, 4) for i in (crlf,) if i >= 0] + \
                [(i, 2) for i in (lf,) if i >= 0]
            if candidates:
                idx, sep = min(candidates)
                if idx + sep > cap:
                    raise ObserverError(
                        f"{self._label} failed: response head "
                        f"too large")
                head = bytes(self._buf[:idx])
                del self._buf[:idx + sep]
                return head.decode("iso-8859-1").splitlines()
            if len(self._buf) > cap:
                raise ObserverError(
                    f"{self._label} failed: response head too large")
            if not self._fill():
                raise ObserverError(
                    f"{self._label} failed: incomplete response head")

    def read_to_eof(self, cap):
        """Body with no length/chunking: read to close, bounded."""
        while len(self._buf) <= cap:
            if not self._fill():
                break
        if len(self._buf) > cap:
            raise ObserverError(
                f"response too large: > {cap} bytes")
        out = bytes(self._buf)
        self._buf.clear()
        return out


def _parse_response_head(lines, label):
    """(status, headers dict name->[values]) from head lines.
    Fail-closed: malformed status/header lines are refused, header
    folding is refused (obsolete, a smuggling shape)."""
    if not lines:
        raise ObserverError(f"{label} failed: empty response head")
    parts = lines[0].split(None, 2)
    # Exactly three ASCII status digits (final v0.6 audit F1):
    # "0200" is not a status code, unicode digits are not digits
    # here (isdigit()/int() accept e.g. Arabic-Indic), and a
    # thousands-of-digits status must refuse named, never reach
    # int() and escape as its conversion-limit ValueError.
    status_text = parts[1] if len(parts) >= 2 else ""
    if len(parts) < 2 or not parts[0].startswith("HTTP/") \
            or len(status_text) != 3 \
            or not all("0" <= c <= "9" for c in status_text) \
            or not 100 <= int(status_text) <= 599:
        raise ObserverError(
            f"{label} failed: malformed status line {lines[0]!r}")
    headers = {}
    for line in lines[1:]:
        if line[:1] in (" ", "\t") or ":" not in line:
            raise ObserverError(
                f"{label} failed: malformed header line {line!r}")
        name, value = line.split(":", 1)
        name = name.strip().lower()
        if not name or any(c in name for c in " \t"):
            raise ObserverError(
                f"{label} failed: malformed header name {name!r}")
        headers.setdefault(name, []).append(value.strip())
    return int(status_text), headers


def _fetch(endpoint, method, path, body, cap, timeout, deadline=None):
    """One HTTP request on a fresh connection, under a TOTAL
    wall-clock deadline (v0.6 audit M3, re-audit F1).

    Returns (status, body_bytes, observed_ip, observed_port) where the
    observed address is getpeername() of the very socket that carried
    the response — measured, never read from headers/body. Redirects
    are returned as-is (callers treat non-200 as failure); the body
    read is bounded at cap with a declared-length pre-check, and the
    response head is capped at MAX_RESPONSE_HEADER_BYTES.

    `timeout` bounds the WHOLE exchange — DNS, connect, TLS
    handshake, request send, status line, headers, chunk framing,
    and body — not each socket operation. Every recv/send re-arms
    its socket timeout to the remaining budget, DNS runs on a
    deadline-joined thread, and a watchdog thread shutdown()s the
    socket at the deadline, so a slow-drip peer (one header/body
    byte just inside every per-read timeout) is killed at the
    deadline in every phase. `deadline` (monotonic) lets a caller
    share one total budget across an endpoint's fetches; the
    effective deadline is the earlier of now+timeout and `deadline`."""
    scheme, host, port, prefix = _parse_endpoint(endpoint)
    end_at = time.monotonic() + timeout
    if deadline is not None:
        end_at = min(end_at, deadline)
    label = f"{method} {endpoint}{path}"

    # Watchdog: shutdown+close whatever socket is current at the
    # deadline. shutdown() (not close() alone) wakes a thread blocked
    # in connect/handshake/send/recv on Linux.
    holder = {}

    def watchdog():
        sock = holder.get("sock")
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    timer = threading.Timer(max(0.0, end_at - time.monotonic()),
                            watchdog)
    timer.daemon = True
    timer.start()
    try:
        addrs = _resolve_endpoint(host, port, end_at, label)
        sock = None
        last_error = None
        for family, socktype, proto, _canon, sockaddr in addrs:
            try:
                candidate = socket.socket(family, socktype, proto)
            except OSError as e:
                last_error = e
                continue
            holder["sock"] = candidate
            try:
                candidate.settimeout(
                    _deadline_remaining(end_at, label))
                candidate.connect(sockaddr)
                sock = candidate
                break
            except ObserverError:
                candidate.close()
                raise
            except OSError as e:
                last_error = e
                candidate.close()
                holder.pop("sock", None)
        if sock is None:
            if time.monotonic() >= end_at:
                raise ObserverError(
                    f"{label} exceeded total deadline")
            raise ObserverError(f"{label} failed: {last_error}")
        # getpeername/wrap_socket/encode failures are peer-shaped
        # failures, named as ObserverError (final v0.6 audit F1):
        # a watchdog-closed socket, a bad SNI name, or an
        # unencodable request line must never escape as a bare
        # OSError/ValueError/UnicodeEncodeError and abort a round.
        try:
            peername = sock.getpeername()
            observed_ip = str(peername[0])
            observed_port = int(peername[1])
        except (OSError, IndexError, TypeError, ValueError) as e:
            if time.monotonic() >= end_at:
                raise ObserverError(
                    f"{label} exceeded total deadline")
            raise ObserverError(f"{label} failed: {e}")
        if scheme == "https":
            try:
                context = ssl.create_default_context()
                tls_sock = context.wrap_socket(
                    sock, server_hostname=host,
                    do_handshake_on_connect=False)
            except (OSError, ValueError) as e:
                # SSLError is an OSError; a bad server_hostname
                # raises ValueError/UnicodeError (a ValueError).
                if time.monotonic() >= end_at:
                    raise ObserverError(
                        f"{label} exceeded total deadline")
                raise ObserverError(f"{label} failed: {e}")
            holder["sock"] = tls_sock
            try:
                tls_sock.settimeout(
                    _deadline_remaining(end_at, label))
                tls_sock.do_handshake()
            except ObserverError:
                raise
            except OSError as e:
                if time.monotonic() >= end_at:
                    raise ObserverError(
                        f"{label} exceeded total deadline")
                raise ObserverError(f"{label} failed: {e}")
            sock = tls_sock
        host_header = f"[{host}]:{port}" if ":" in host \
            else f"{host}:{port}"
        request_lines = [
            f"{method} {prefix}{path} HTTP/1.1",
            f"Host: {host_header}",
            "Accept: application/octet-stream",
            "Accept-Encoding: identity",
            "Connection: close",
            "User-Agent: modelnet-observer",
        ]
        if body is not None:
            request_lines.append("Content-Type: application/json")
            request_lines.append(f"Content-Length: {len(body)}")
        try:
            request = ("\r\n".join(request_lines)
                       + "\r\n\r\n").encode("iso-8859-1") \
                + (body or b"")
        except UnicodeEncodeError as e:
            raise ObserverError(
                f"{label} failed: request not encodable: {e}")
        view = memoryview(request)
        while view:
            try:
                sock.settimeout(_deadline_remaining(end_at, label))
                sent = sock.send(view)
            except (socket.timeout, TimeoutError):
                raise ObserverError(
                    f"{label} exceeded total deadline")
            except OSError as e:
                if time.monotonic() >= end_at:
                    raise ObserverError(
                        f"{label} exceeded total deadline")
                raise ObserverError(f"{label} failed: {e}")
            if sent <= 0:
                raise ObserverError(f"{label} failed: send closed")
            view = view[sent:]
        reader = _DeadlineReader(sock, end_at, label)
        # Skip informational heads (100 Continue etc.); 101 is a
        # protocol switch this client never asked for.
        for _ in range(6):
            lines = reader.read_head(MAX_RESPONSE_HEADER_BYTES)
            status, headers = _parse_response_head(lines, label)
            if status == 101:
                raise ObserverError(
                    f"{label} failed: unexpected 101 response")
            if not 100 <= status < 200:
                break
        else:
            raise ObserverError(
                f"{label} failed: too many informational responses")
        if status in (204, 304):
            body_bytes = b""
        else:
            transfer = ",".join(headers.get("transfer-encoding", []))
            codings = [c.strip().lower() for c in transfer.split(",")
                       if c.strip()]
            if codings and codings != ["identity"]:
                if codings[-1] != "chunked" or \
                        any(c not in ("identity", "chunked")
                            for c in codings):
                    raise ObserverError(
                        f"{label} failed: unsupported "
                        f"Transfer-Encoding {transfer!r}")
                chunks, total = [], 0
                while True:
                    size_line = reader.read_line(8192).decode(
                        "iso-8859-1")
                    size_text = size_line.split(";", 1)[0].strip()
                    # Digit count bounded before int() (F1), same
                    # as Content-Length: an 8KiB line of hex digits
                    # is malformed, never a giant int.
                    if not size_text \
                            or len(size_text) > MAX_CHUNK_SIZE_DIGITS \
                            or not all(c in "0123456789abcdefABCDEF"
                                       for c in size_text):
                        raise ObserverError(
                            f"{label} failed: malformed chunk size")
                    size = int(size_text, 16)
                    if size == 0:
                        trailer_bytes = 0
                        while True:
                            line = reader.read_line(8192)
                            trailer_bytes += len(line) + 2
                            if trailer_bytes > \
                                    MAX_RESPONSE_HEADER_BYTES:
                                raise ObserverError(
                                    f"{label} failed: trailers "
                                    f"too large")
                            if not line:
                                break
                        break
                    if total + size > cap:
                        raise ObserverError(
                            f"response too large: > {cap} bytes")
                    chunks.append(reader.read_exact(size))
                    total += size
                    if reader.read_exact(2) != b"\r\n":
                        raise ObserverError(
                            f"{label} failed: malformed chunk "
                            f"terminator")
                body_bytes = b"".join(chunks)
            elif "content-length" in headers:
                declared_values = []
                for value in headers["content-length"]:
                    declared_values.extend(
                        v.strip() for v in value.split(","))
                # ASCII digits only, count bounded BEFORE int()
                # (final v0.6 audit F1): a 5000-digit value used
                # to escape as int()'s conversion-limit
                # ValueError; unicode digits are not digits here.
                if not declared_values or not all(
                        v.isascii() and v.isdigit()
                        and len(v) <= MAX_CONTENT_LENGTH_DIGITS
                        for v in declared_values) \
                        or len(set(declared_values)) != 1:
                    raise ObserverError(
                        f"{label} failed: malformed Content-Length")
                declared_len = int(declared_values[0])
                if declared_len > cap:
                    raise ObserverError(
                        f"response too large: {declared_len} > "
                        f"{cap} bytes")
                body_bytes = reader.read_exact(declared_len)
            else:
                body_bytes = reader.read_to_eof(cap)
        _deadline_remaining(end_at, label)
        return status, body_bytes, observed_ip, observed_port
    finally:
        timer.cancel()
        sock = holder.get("sock")
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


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


class _SeedGeneration:
    """One epoch seed's lifecycle (re-audit F4). A generation is
    claimed by at most one census round, retired when that round
    ends (or on rotation), and revealed only after every transcript
    it could mint has expired. Assignments are burned per generation,
    so a pinned in-flight round keeps its sample discipline even if
    the challenger rotates underneath it, and no assignment is ever
    issued under a revealed generation."""
    __slots__ = ("gen_id", "seed", "issued", "active_until",
                 "inflight", "round_claimed", "retired", "revealed")

    def __init__(self, gen_id, seed):
        self.gen_id = gen_id
        self.seed = seed
        self.issued = set()        # assignments burned this seed
        # Latest transcript/window expiry minted under this seed;
        # the seed stays secret at least until then.
        self.active_until = 0
        # token -> challenge window end, for assignments issued but
        # not yet resolved: reveal must wait out their potential
        # transcript expiry (window end + TTL), not just transcripts
        # already registered.
        self.inflight = {}
        self.round_claimed = False
        self.retired = False
        self.revealed = False

    def reveal_not_before(self, transcript_ttl):
        at = self.active_until
        for window_end in self.inflight.values():
            at = max(at, window_end + transcript_ttl)
        return at


class Challenger:
    """Issues fresh seed-bound possession challenges to live peers.

    epoch_seed: secret seed material for the first round/batch.
    Default is fresh CSPRNG bytes; pass explicit material only if it
    was secret until challenge issuance (a public/predictable seed
    lets peers pre-store exactly the sampled leaves — module
    docstring), and never zero/weak material (L2). One assignment is
    challenged at most once per epoch seed. Seed lifecycle (F4):
    census_round claims a generation (rotating first if the current
    seed already served a round or any assignment) and retires it
    at round end, so every round runs under a fresh seed; a
    successful reveal retires/marks its seed revealed and no
    assignment is issued under a revealed seed. The seed itself is
    not public API (H1): epoch_seed_fingerprint identifies it,
    reveal_epoch_seed() releases a RETIRED seed only after its
    transcripts expire."""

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
        self._lock = threading.RLock()
        # Accepted-transcript replay registry (F6): dict + expiry
        # heap, so eviction is amortized O(log n) per entry instead
        # of a full dict rebuild + min() scan per registration.
        self._accepted = {}        # transcript key -> expires_at
        self._accepted_heap = []   # (expires_at, seq, key)
        self._accepted_seq = 0
        # Seed generations: current + retired (latest retired kept
        # for reveal; older generations pruned, hashes retained).
        self._current_gen = None
        self._generations = {}     # gen_id -> _SeedGeneration
        self._gen_counter = 0
        # Seed history (hashes only): rotating back to any seed this
        # challenger has used — revealed or not — is refused (L2).
        self._used_seed_hashes = set()
        self._revealed_seed_hashes = set()
        # Reveal-not-before tombstones for pruned generations
        # (final v0.6 audit F4): seed hash -> earliest reveal
        # instant. Pruning bounds retained generations; it must
        # never shorten a seed's secrecy gate, so the gate
        # survives the generation record that carried it.
        self._pruned_reveal_not_before = {}
        self.rotate_epoch_seed(epoch_seed)

    @property
    def epoch_seed_fingerprint(self) -> bytes:
        """Non-revealing identity of the current seed (truncated
        SHA-256): enough to tell two rounds apart in logs/tests,
        useless for computing samples."""
        return hashlib.sha256(self._current_gen.seed).digest()[:8]

    def _prune_generations_locked(self):
        """Bound retained generations: keep the current, the most
        recently retired (revealable), and any with in-flight
        assignments. Older retired seeds are dropped — their hashes
        stay in _used_seed_hashes, so they can never be re-adopted,
        and a reveal-not-before tombstone (F4) keeps their secrecy
        gate at exactly the instant the generation itself would
        have enforced: pruning never makes a seed revealable
        early. Tombstones expire once their instant has passed
        (reveal is then legitimate anyway)."""
        now = int(self._clock())
        for digest, at in list(
                self._pruned_reveal_not_before.items()):
            if at <= now:
                del self._pruned_reveal_not_before[digest]
        if len(self._generations) <= 64:
            return
        retired = [g for g in self._generations.values()
                   if g.retired and not g.inflight]
        retired.sort(key=lambda g: g.gen_id)
        keep_latest = retired[-1].gen_id if retired else None
        for gen in retired:
            if gen.gen_id != keep_latest:
                digest = hashlib.sha256(gen.seed).digest()
                at = gen.reveal_not_before(self.transcript_ttl)
                if at > now:
                    self._pruned_reveal_not_before[digest] = max(
                        at, self._pruned_reveal_not_before.get(
                            digest, 0))
                del self._generations[gen.gen_id]

    def _install_seed_locked(self, seed):
        if self._current_gen is not None:
            self._current_gen.retired = True
        self._gen_counter += 1
        gen = _SeedGeneration(self._gen_counter, seed)
        self._generations[gen.gen_id] = gen
        self._current_gen = gen
        self._used_seed_hashes.add(hashlib.sha256(seed).digest())
        self._prune_generations_locked()
        return gen

    def rotate_epoch_seed(self, epoch_seed=None):
        """Start a new seed generation. Default: fresh CSPRNG bytes.
        Explicit material must pass the zero/weak gate (L2), must
        differ from the current seed, and must not repeat any seed
        this challenger has used or revealed. The retired seed
        becomes revealable only after its transcripts expire. The
        accepted-transcript replay registry survives rotation.
        Returns the new seed's fingerprint, never the seed."""
        if epoch_seed is None:
            seed = secrets.token_bytes(32)
        else:
            seed = _check_explicit_epoch_seed(epoch_seed)
        digest = hashlib.sha256(seed).digest()
        with self._lock:
            if self._current_gen is not None \
                    and seed == self._current_gen.seed:
                raise ObserverError(
                    "rotate_epoch_seed refused: same seed as current")
            if digest in self._used_seed_hashes:
                raise ObserverError(
                    "rotate_epoch_seed refused: seed already used "
                    "by this challenger")
            self._install_seed_locked(seed)
        return self.epoch_seed_fingerprint

    def _begin_round(self):
        """Claim a seed generation for one census round (F4): if the
        current seed already served a round, any direct assignment,
        or was revealed, rotate to fresh CSPRNG material first. The
        claimed generation is pinned for the round's challenges."""
        with self._lock:
            gen = self._current_gen
            if gen.round_claimed or gen.issued or gen.revealed:
                self.rotate_epoch_seed()
                gen = self._current_gen
            gen.round_claimed = True
            return gen

    def _end_round(self, gen):
        """Retire a round's generation (F4): if it is still current,
        rotate immediately so no post-round assignment is issued
        under the round's seed; the next round starts fresh."""
        with self._lock:
            gen.retired = True
            if gen is self._current_gen:
                self.rotate_epoch_seed()
            self._prune_generations_locked()

    def _reveal_seed(self, seed, now, fallback_reveal_at=0) -> bytes:
        """Reveal one specific seed iff every transcript it could
        mint has expired; on success atomically retire it (rotating
        if still current) and mark it revealed, so no assignment is
        ever issued under a revealed seed (F4). An early attempt
        discloses nothing and retires nothing.

        Gate source, in order: a retained generation's exact
        reveal_not_before; else the pruned generation's tombstone
        (final v0.6 audit F4) maxed with the caller's conservative
        fallback (CensusInputs: measured_at + max holder window +
        max transcript TTL). The fallback applies ONLY when the
        generation record is gone — with the record present the
        exact instant governs, so an honest reveal at transcript
        expiry is not delayed by a worst-case bound. An already
        revealed seed is public; re-reveal is not re-gated."""
        with self._lock:
            gen = None
            for candidate in self._generations.values():
                if candidate.seed == seed:
                    gen = candidate
                    break
            digest = hashlib.sha256(seed).digest()
            if digest in self._revealed_seed_hashes:
                reveal_at = 0
            elif gen is not None:
                reveal_at = gen.reveal_not_before(
                    self.transcript_ttl)
            else:
                reveal_at = max(
                    fallback_reveal_at,
                    self._pruned_reveal_not_before.get(digest, 0))
            if now < reveal_at:
                raise ObserverError(
                    f"epoch seed stays secret until {reveal_at} "
                    f"(transcripts minted under it still live)")
            self._revealed_seed_hashes.add(digest)
            self._pruned_reveal_not_before.pop(digest, None)
            if gen is not None:
                gen.revealed = True
                gen.retired = True
                if gen is self._current_gen:
                    self.rotate_epoch_seed()
            elif self._current_gen.seed == seed:
                # Generation pruned but seed somehow current again
                # cannot happen (used-hash ban); retire defensively.
                self.rotate_epoch_seed()
            return seed

    def reveal_epoch_seed(self, now=None) -> bytes:
        """Release the most recently RETIRED seed for audit, only
        after every transcript/window minted under it has expired
        (H1: seed never publishable before expiry). The current
        seed is never revealable — rotate first (census_round
        retires its seed automatically), then wait out the TTL.
        Raises ObserverError while still secret."""
        now = int(self._clock()) if now is None else int(now)
        with self._lock:
            retired = [g for g in self._generations.values()
                       if g.retired]
            if not retired:
                raise ObserverError(
                    "no retired epoch seed to reveal; the current "
                    "seed stays secret (rotate first)")
            gen = max(retired, key=lambda g: g.gen_id)
            return self._reveal_seed(gen.seed, now)

    @staticmethod
    def _transcript_key(t):
        return (bytes(t.peer), bytes(t.artifact_id), t.file_index,
                t.range_lo, t.range_hi, bytes(t.challenge_seed),
                bytes(t.responses_digest), bytes(t.holder_nonce))

    def _register(self, transcript, now, gen=None) -> bool:
        """Replay registry: True first time a transcript is accepted,
        False on any re-presentation. Expired entries are evicted
        from the expiry heap (each entry popped once — amortized
        O(log n), F6, never a full-registry scan per call); at the
        cap the earliest-expiring entries are evicted rather than
        locking honest transcripts out (registry-fill bound, H3) —
        an evicted transcript is near expiry by construction, and
        census freshness still applies on re-presentation."""
        key = self._transcript_key(transcript)
        with self._lock:
            owner = gen if gen is not None else self._current_gen
            if owner.revealed or hashlib.sha256(
                    owner.seed).digest() \
                    in self._revealed_seed_hashes:
                # No evidence under a revealed seed — the hash
                # check covers a generation pruned before reveal,
                # whose object an in-flight challenge may still
                # hold unmarked (F4).
                return False
            heap = self._accepted_heap
            while heap and heap[0][0] <= now:
                expires, _seq, old_key = heapq.heappop(heap)
                if self._accepted.get(old_key) == expires:
                    del self._accepted[old_key]
            if key in self._accepted:
                return False
            while len(self._accepted) >= MAX_TRANSCRIPT_REGISTRY \
                    and heap:
                expires, _seq, old_key = heapq.heappop(heap)
                if self._accepted.get(old_key) == expires:
                    del self._accepted[old_key]
            self._accepted_seq += 1
            self._accepted[key] = transcript.expires_at
            heapq.heappush(
                heap, (transcript.expires_at, self._accepted_seq, key))
            owner.active_until = max(owner.active_until,
                                     transcript.expires_at)
        return True

    def accept_transcript(self, transcript, now=None, file_roots=None,
                          file_leaf_counts=None) -> bool:
        """Accept an externally presented transcript as evidence:
        census-valid (holder binding, seed binding to the CURRENT
        seed generation, freshness with TTL <= 15 min, authenticated
        responses) AND never accepted before. A replayed transcript
        — however genuine originally — returns False, as does one
        minted under a retired/revealed round seed."""
        now = int(self._clock()) if now is None else int(now)
        if not isinstance(transcript, _census.PossessionTranscript):
            return False
        with self._lock:
            gen = self._current_gen
            if gen.revealed:
                return False
        if not _census.transcript_valid(
                transcript, transcript.artifact_id, gen.seed,
                now, file_roots=file_roots,
                file_leaf_counts=file_leaf_counts):
            return False
        return self._register(transcript, now, gen=gen)

    def challenge_peer(self, endpoint, *, peer_id, artifact_id,
                       file_index, range_lo, range_hi, file_root,
                       file_leaf_count, file_size=None,
                       now=None, issued_at=None,
                       _round_gen=None) -> ChallengeOutcome:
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
        if issued_at is None:
            issued = int(self._clock()) if now is None else int(now)
        else:
            issued = int(issued_at)
        expires = issued + self.window_seconds
        nonce = secrets.token_bytes(32)
        token = object()
        with self._lock:
            gen = _round_gen if _round_gen is not None \
                else self._current_gen
            if gen.revealed or hashlib.sha256(gen.seed).digest() \
                    in self._revealed_seed_hashes:
                # Hash check covers a pinned generation pruned
                # before its seed was revealed (F4).
                raise ObserverError(
                    "epoch seed already revealed; refusing to issue "
                    "an assignment under a revealed seed")
            if assignment in gen.issued:
                raise ObserverError(
                    "assignment already challenged under this epoch "
                    "seed; rotate_epoch_seed() for a fresh "
                    "unpredictable sample")
            # Burn the assignment before sending: a failed/timed-out
            # attempt must not become a free retry against the same
            # predictable sample. In-flight registration blocks seed
            # reveal until this assignment's potential transcript
            # expiry (F4).
            gen.issued.add(assignment)
            gen.inflight[token] = expires
            gen.active_until = max(gen.active_until, expires)
            epoch_seed = gen.seed
        try:
            try:
                seed = _census.possession_challenge_seed(
                    epoch_seed, artifact_id, peer_id, file_index,
                    range_lo, range_hi, count)
            except _census.CensusError as e:
                raise ObserverError(str(e))
            indices = _census.sampled_leaf_indices(
                seed, count, range_lo, range_hi)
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
            if not self._register(transcript, verified_at, gen=gen):
                raise ObserverError("transcript replay refused")
            return ChallengeOutcome(transcript, endpoint, observed_ip,
                                    observed_port, elapsed)
        finally:
            with self._lock:
                gen.inflight.pop(token, None)


@dataclass
class CensusInputs:
    """Everything one live census round measured, ready for census.py.
    `failures` names every endpoint/range that produced no evidence —
    absence is reported, never silently dropped.

    The epoch seed is NOT a public field (v0.6 audit H1): it is
    held privately for census verification and released only via
    reveal_epoch_seed() after every transcript in the round has
    expired. Publishing it earlier would let anyone compute the
    round's samples (and, pre-H1, forge transcripts outright).
    Reveal forces retirement (F4): it delegates to the challenger
    that minted the round, which marks the seed revealed and
    rotates if it is somehow still current, so no assignment is
    ever issued under a revealed seed."""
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
    _challenger: object = field(default=None, repr=False,
                                compare=False)

    @property
    def epoch_seed_fingerprint(self) -> bytes:
        return hashlib.sha256(self._epoch_seed).digest()[:8] \
            if self._epoch_seed else b""

    def reveal_epoch_seed(self, now=None) -> bytes:
        """Release the round's seed for audit, only after every
        transcript minted under it has expired (H1). A successful
        reveal forces retirement in the minting challenger (F4):
        the seed is marked revealed and rotated away if still
        current, so no later assignment runs under it. Raises
        ObserverError while any transcript still lives (an early
        attempt discloses and retires nothing).

        Fallback gate (final v0.6 audit F4): if the challenger no
        longer holds the generation record (pruned; its tombstone
        still applies) or there is no challenger, the seed stays
        secret until measured_at + max holder window + max
        transcript TTL — the latest instant a transcript from an
        assignment issued around measurement could still live.
        With the generation record present its exact
        reveal_not_before governs instead."""
        now = int(time.time()) if now is None else int(now)
        reveal_at = max(
            [t.expires_at for t in self.transcripts]
            + [self.measured_at
               + _census.MAX_HOLDER_WINDOW_SECONDS
               + _census.MAX_TRANSCRIPT_TTL])
        if self._challenger is not None and self._epoch_seed:
            return self._challenger._reveal_seed(
                self._epoch_seed, now, fallback_reveal_at=reveal_at)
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
        the round and never mints evidence — per-peer exceptions of
        ANY type (not just ObserverError: a parser escape, a
        malformed statement shape, a socket race) are caught into
        failures in the observation, grouping, and challenge
        phases alike (final v0.6 audit F1).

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
        for one identity.

        Seed lifecycle (F4): the round claims one seed generation —
        rotating first if the current seed already served a round or
        any assignment — pins it for every challenge, and retires it
        when the round ends. A second round therefore always runs
        under a fresh seed, and no post-round assignment is issued
        under a round's seed. Future timeouts (F1): each phase waits
        only its deadline budget plus ROUND_FUTURE_GRACE_SECONDS;
        futures still running are abandoned (pool shutdown without
        waiting) and named as failures, never pinning the round."""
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

        gen = self.challenger._begin_round()
        try:
            failures = []
            observations = []
            if endpoints:
                workers = min(self.max_parallel, len(endpoints))
                pool = ThreadPoolExecutor(max_workers=workers)
                try:
                    futures = [pool.submit(self.observe_peer, endpoint,
                                           artifact_id, now=now)
                               for endpoint in endpoints]
                    # Phase budget: queued waves each get one endpoint
                    # deadline, plus grace; anything still running is
                    # abandoned and named, not awaited (F1).
                    waves = math.ceil(len(endpoints) / workers)
                    budget = waves * self.timeout \
                        + ROUND_FUTURE_GRACE_SECONDS
                    done, pending = _futures_wait(futures, timeout=budget)
                    for endpoint, future in zip(endpoints, futures):
                        if future in pending:
                            failures.append((
                                endpoint,
                                "observation exceeded round deadline; "
                                "abandoned"))
                            continue
                        try:
                            observations.append(future.result())
                        except Exception as e:
                            failures.append((
                                endpoint, _peer_failure_reason(e)))
                finally:
                    pool.shutdown(wait=False, cancel_futures=True)

            # Group by PeerId; withhold hint on conflicting measurements.
            by_peer = {}
            for obs in observations:
                by_peer.setdefault(obs.peer_id, []).append(obs)
            statements, hints, transcripts = [], {}, []
            challenge_tasks = []    # (obs, peer_id, fi, lo, hi)
            for peer_id, group in by_peer.items():
                # Per-peer grouping is failure-isolated too (F1): a
                # malformed statement shape from one peer is named
                # and skipped, never aborting the round. Outputs
                # commit only once the whole peer processed clean.
                try:
                    # Freshest statement wins (census dedupes the
                    # same way).
                    obs = max(group, key=lambda o: (
                        o.statement.get("seq", 0),
                        o.statement.get("expires", 0)))
                    statement = obs.statement
                    peer_failures = []
                    key_sets = {frozenset(o.diversity_keys)
                                for o in group}
                    if len(group) > 1 and len(key_sets) > 1:
                        hint = _census.ObserverHint()
                        peer_failures.append((
                            obs.endpoint,
                            "duplicate PeerId at multiple endpoints "
                            "with conflicting observed diversity; "
                            "hint withheld"))
                    else:
                        hint = obs.hint
                    peer_tasks = []
                    if challenge:
                        ranges = []
                        for fi, lo, hi in \
                                obs.statement.get("ranges") or ():
                            if not 0 <= fi < len(counts):
                                continue
                            lo, hi = max(0, lo), min(counts[fi], hi)
                            if lo < hi:
                                ranges.append((fi, lo, hi))
                        if len(ranges) > MAX_RANGES_PER_PEER:
                            peer_failures.append((
                                obs.endpoint,
                                f"claims {len(ranges)} ranges > "
                                f"{MAX_RANGES_PER_PEER}; "
                                f"not challenged"))
                        else:
                            peer_tasks = [
                                (obs, peer_id, fi, lo, hi)
                                for fi, lo, hi in ranges]
                except Exception as e:
                    failures.append((
                        group[0].endpoint, _peer_failure_reason(e)))
                    continue
                statements.append(statement)
                hints[peer_id] = hint
                failures.extend(peer_failures)
                challenge_tasks.extend(peer_tasks)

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
                            file_size=sizes[fi], issued_at=issued_at,
                            _round_gen=gen)

                pool = ThreadPoolExecutor(
                    max_workers=min(self.max_parallel,
                                    len(challenge_tasks)))
                try:
                    futures = [
                        pool.submit(run_challenge, obs, peer_id, fi, lo, hi)
                        for obs, peer_id, fi, lo, hi in challenge_tasks]
                    # All challenges share one window; the phase waits
                    # that window plus grace, then abandons stragglers
                    # by name (F1) instead of pinning the round.
                    budget = self.challenger.window_seconds \
                        + ROUND_FUTURE_GRACE_SECONDS
                    _done, pending = _futures_wait(futures, timeout=budget)
                    for (obs, peer_id, fi, lo, hi), future in zip(
                            challenge_tasks, futures):
                        if future in pending:
                            failures.append((
                                obs.endpoint,
                                "challenge exceeded round deadline; "
                                "abandoned"))
                            continue
                        try:
                            outcome = future.result()
                            if outcome.observed_ip != obs.observed_ip:
                                # Possession proven from a different
                                # address than the statement was
                                # measured on: crediting the
                                # statement IP's diversity to another
                                # endpoint's bytes is exactly the
                                # relay shape. Discard.
                                failures.append((
                                    obs.endpoint,
                                    f"challenge served from "
                                    f"{outcome.observed_ip}, statement "
                                    f"from {obs.observed_ip}; "
                                    f"transcript discarded"))
                                continue
                            transcripts.append(outcome.transcript)
                        except Exception as e:
                            failures.append((
                                obs.endpoint,
                                _peer_failure_reason(e)))
                            continue
                finally:
                    pool.shutdown(wait=False, cancel_futures=True)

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
                _epoch_seed=gen.seed,
                _challenger=self.challenger)
        finally:
            self.challenger._end_round(gen)
