"""Protocol 0.6 lane C: live observer/challenger.

Two-node localhost demo (observer/challenger + honest holder) reaching
custody at target=1 under explicit local_test_mode; fabricator claiming
unheld ranges; replay refusal at peer, challenger, and census layers;
self-reported IPs minting nothing; duplicate-PeerId relay losing its
diversity hint; seed unpredictability/single-use discipline.
"""

import hashlib
import json
import os
import socket
import sys
import time
import unittest
import urllib.error
import urllib.request
from dataclasses import replace
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from protocol import census as cen
from protocol import merkle
from protocol import observer as obs_mod
from protocol import peer as peer_mod
from protocol import transport as tr
from protocol.manifest import build_manifest, encode_manifest, artifact_id
from protocol.observer import Challenger, Observer, ObserverError
from protocol.peer import Node

LEAF = merkle.LEAF_SIZE
N_LEAVES = 8


def make_artifact():
    leaves = [bytes([i + 1]) * LEAF for i in range(N_LEAVES)]
    root = merkle.root_from_leaves(leaves)
    m = build_manifest([{
        "path": "demo.bin", "size": N_LEAVES * LEAF,
        "leafCount": N_LEAVES, "merkleRoot": root,
    }], created_at=1_800_000_000)
    mbytes = encode_manifest(m)
    return leaves, root, mbytes, artifact_id(mbytes)


LEAVES, ROOT, MBYTES, AID = make_artifact()
AID_HEX = AID.hex()


class FabricatorServer:
    """Adversarial peer: signed statement claiming the full range with
    distinct globally-routable self-reported addrs, /have claiming
    everything, X-Forwarded-For claiming a public IP — and challenge
    responses signed by its own identity over garbage leaves it does
    not hold. Everything self-reported; no bytes."""

    def __init__(self):
        self.identity = tr.PeerIdentity(bytes([99]) * 32)
        self.envelope = tr.build_provider_statement(
            self.identity, AID, [[0, 0, N_LEAVES]],
            addrs=["/ip4/45.99.1.5/tcp/4001",
                   "/ip4/45.100.1.5/tcp/4001"],
            payout=b"\x99" * 20, now=int(time.time()))
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/octet-stream"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Forwarded-For", "45.99.1.5")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == f"/statement/{AID_HEX}":
                    return self._send(200, outer.envelope)
                if self.path == "/have":
                    return self._send(
                        200, json.dumps(
                            {AID_HEX: {"0": [[0, N_LEAVES]]}}).encode(),
                        "application/json")
                return self._send(404, b"not found")

            def do_POST(self):
                if self.path != "/challenge":
                    return self._send(404, b"not found")
                length = int(self.headers.get("Content-Length") or 0)
                req = json.loads(self.rfile.read(length))
                responses = [(idx, b"\x00" * LEAF, [])
                             for idx in req["indices"]]
                seed = bytes.fromhex(req["seedHex"])
                nonce = bytes.fromhex(req["nonceHex"])
                digest = peer_mod.challenge_responses_digest(
                    outer.identity.peer_id, AID, req["fileIndex"],
                    req["rangeLo"], req["rangeHi"], seed,
                    responses)
                payload = peer_mod.challenge_signing_payload(
                    outer.identity.peer_id, AID, req["fileIndex"],
                    req["rangeLo"], req["rangeHi"], seed, nonce,
                    req["issuedAt"], req["expiresAt"], digest,
                    len(responses))
                body = peer_mod.encode_challenge_response(
                    outer.identity.peer_id,
                    outer.identity.sign(payload), responses)
                return self._send(200, body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self._thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ObserverTestBase(unittest.TestCase):
    def setUp(self):
        self.nodes = []
        self.fabricators = []

    def tearDown(self):
        for n in self.nodes:
            n.stop()
        for f in self.fabricators:
            f.stop()

    def honest_node(self, identity=None, addrs=()):
        n = Node(identity=identity, advertised_addrs=list(addrs))
        n.serve_background()
        n.add_artifact(MBYTES, {0: LEAVES})
        self.nodes.append(n)
        return n

    def fabricator(self):
        f = FabricatorServer()
        self.fabricators.append(f)
        return f


class TestLiveCustodyDemo(ObserverTestBase):
    def test_two_node_localhost_custody_true_for_honest_holder(self):
        holder = self.honest_node()
        observer = Observer(local_test_mode=True)
        now = int(time.time())
        inputs = observer.census_round([holder.url()], MBYTES, now=now)
        now = inputs.measured_at
        self.assertEqual(inputs.failures, ())
        self.assertEqual(len(inputs.observations), 1)
        self.assertEqual(inputs.observations[0].observed_ip, "127.0.0.1")
        self.assertEqual(len(inputs.transcripts), 1)
        t = inputs.transcripts[0]
        self.assertEqual(t.peer, holder.peer_id)
        # Holder binding carried into the transcript (H1), and the
        # seed is not public before transcript expiry.
        self.assertEqual(len(t.holder_signature), 64)
        self.assertTrue(t.holder_issued_at <= t.verified_at
                        <= t.holder_expires_at)
        self.assertFalse(hasattr(inputs, "epoch_seed"))
        with self.assertRaises(ObserverError):
            inputs.reveal_epoch_seed(now=now)
        revealed = inputs.reveal_epoch_seed(now=t.expires_at)
        self.assertTrue(cen.transcript_valid(
            t, AID, revealed, now,
            file_roots=list(inputs.file_roots),
            file_leaf_counts=list(inputs.file_leaf_counts)))
        # One honest holder = custody at target 1, not at the
        # production target 7: the predicate is not being bent.
        self.assertTrue(inputs.in_custody(target=1, now=now))
        self.assertFalse(inputs.in_custody(target=7, now=now))
        census = inputs.census(now=now)
        self.assertEqual(
            census.verified_effective_counts(now),
            {(0, 0, N_LEAVES): 1.0})

    def test_localhost_without_local_test_mode_mints_no_custody(self):
        # Default observer: loopback socket measurement keys nothing,
        # however genuine the transcript. This is the production
        # posture; local_test_mode is the explicit demo exception.
        holder = self.honest_node(
            addrs=["/ip4/45.1.1.5/tcp/4001"])
        observer = Observer()  # local_test_mode=False
        now = int(time.time())
        inputs = observer.census_round([holder.url()], MBYTES, now=now)
        now = inputs.measured_at
        self.assertEqual(len(inputs.transcripts), 1)   # possession real
        self.assertEqual(inputs.observations[0].diversity_keys, set())
        self.assertFalse(inputs.in_custody(target=1, now=now))

    def test_transcript_expiry_ends_custody(self):
        holder = self.honest_node()
        challenger = Challenger(transcript_ttl=60)
        observer = Observer(challenger=challenger, local_test_mode=True)
        now = int(time.time())
        inputs = observer.census_round([holder.url()], MBYTES, now=now)
        now = inputs.measured_at
        self.assertTrue(inputs.in_custody(target=1, now=now))
        census = inputs.census(now=now)
        self.assertFalse(census.in_custody(target=1, now=now + 61))


class TestFabricator(ObserverTestBase):
    def test_fabricator_claiming_unheld_gets_no_transcript_no_custody(self):
        fab = self.fabricator()
        observer = Observer(local_test_mode=True)
        now = int(time.time())
        inputs = observer.census_round([fab.url()], MBYTES, now=now)
        now = inputs.measured_at
        self.assertEqual(inputs.transcripts, ())
        self.assertTrue(inputs.failures)  # named, not silently dropped
        self.assertFalse(inputs.in_custody(target=1, now=now))
        # Arithmetic over its signed claim looks fine — that is why
        # arithmetic_in_custody is not custody evidence.
        self.assertTrue(
            inputs.census(now=now).arithmetic_in_custody(target=1))

    def test_fabricator_does_not_inflate_honest_custody(self):
        holder = self.honest_node()
        fab = self.fabricator()
        observer = Observer(local_test_mode=True)
        now = int(time.time())
        inputs = observer.census_round(
            [holder.url(), fab.url()], MBYTES, now=now)
        now = inputs.measured_at
        self.assertEqual(len(inputs.transcripts), 1)
        self.assertTrue(inputs.in_custody(target=1, now=now))
        self.assertFalse(inputs.in_custody(target=2, now=now))


class TestSelfReportedIpsMintNothing(ObserverTestBase):
    def test_statement_addrs_and_forwarded_for_ignored(self):
        fab = self.fabricator()   # claims 45.99.1.5 / 45.100.1.5 + XFF
        observer = Observer()     # default: socket measurement only
        observation = observer.observe_peer(fab.url(), AID)
        self.assertEqual(observation.observed_ip, "127.0.0.1")
        self.assertEqual(observation.diversity_keys, set())
        self.assertEqual(
            observation.statement["addrs"],
            ["/ip4/45.99.1.5/tcp/4001", "/ip4/45.100.1.5/tcp/4001"])

    def test_ingest_envelope_without_socket_measurement_no_key(self):
        holder = self.honest_node(addrs=["/ip4/45.7.1.5/tcp/4001"])
        envelope = holder.statement_envelope(AID_HEX)
        observer = Observer()
        bare = observer.ingest_envelope(envelope)
        self.assertEqual(bare.diversity_keys, set())
        # Only an observer-measured socket address keys — and a
        # private one still mints nothing.
        private = observer.ingest_envelope(
            envelope, socket_observed_ip="192.168.1.9",
            socket_observed_port=4001)
        self.assertEqual(private.diversity_keys, set())
        public = observer.ingest_envelope(
            envelope, socket_observed_ip="45.7.1.5",
            socket_observed_port=4001)
        self.assertEqual(public.diversity_keys, {("net4", "45.7.1.0/24")})


class TestReplayAndBinding(ObserverTestBase):
    def _round(self, holder, **challenger_kw):
        challenger = Challenger(**challenger_kw)
        observer = Observer(challenger=challenger, local_test_mode=True)
        now = int(time.time())
        inputs = observer.census_round([holder.url()], MBYTES, now=now)
        now = inputs.measured_at
        self.assertEqual(inputs.failures, ())
        return challenger, inputs, now

    def test_replayed_transcript_refused_by_challenger(self):
        holder = self.honest_node()
        challenger, inputs, now = self._round(holder)
        t = inputs.transcripts[0]
        # Already accepted once during the round: re-presentation is
        # a replay, however genuine the transcript.
        self.assertFalse(challenger.accept_transcript(
            t, now=now, file_roots=list(inputs.file_roots),
            file_leaf_counts=list(inputs.file_leaf_counts)))

    def test_same_assignment_not_rechallenged_under_one_seed(self):
        # F4 seed lifecycle: one assignment per seed generation;
        # census_round rotates (the seed already served a direct
        # assignment) and retires its seed at round end, so a
        # second round always runs under a fresh seed instead of
        # refusing or reusing the first round's.
        holder = self.honest_node()
        challenger = Challenger()
        observer = Observer(challenger=challenger,
                            local_test_mode=True)
        kw = dict(peer_id=holder.peer_id, artifact_id=AID,
                  file_index=0, range_lo=0, range_hi=N_LEAVES,
                  file_root=ROOT, file_leaf_count=N_LEAVES,
                  file_size=N_LEAVES * LEAF)
        first = challenger.challenge_peer(
            holder.url(), now=int(time.time()), **kw)
        with self.assertRaises(ObserverError):
            challenger.challenge_peer(
                holder.url(), now=int(time.time()), **kw)
        inputs = observer.census_round(
            [holder.url()], MBYTES, now=int(time.time()))
        self.assertEqual(inputs.failures, ())
        self.assertEqual(len(inputs.transcripts), 1)
        self.assertNotEqual(inputs.transcripts[0].challenge_seed,
                            first.transcript.challenge_seed)
        # Round seed retired at round end: the challenger's current
        # seed is already a fresh generation.
        self.assertNotEqual(challenger.epoch_seed_fingerprint,
                            inputs.epoch_seed_fingerprint)
        # Second round: fresh seed again, same assignment admitted.
        inputs2 = observer.census_round(
            [holder.url()], MBYTES, now=int(time.time()))
        self.assertEqual(inputs2.failures, ())
        self.assertEqual(len(inputs2.transcripts), 1)
        self.assertNotEqual(inputs2.epoch_seed_fingerprint,
                            inputs.epoch_seed_fingerprint)
        self.assertNotEqual(inputs2.transcripts[0].challenge_seed,
                            inputs.transcripts[0].challenge_seed)

    def test_captured_challenge_request_replay_refused_by_peer(self):
        holder = self.honest_node()
        epoch_seed = b"\x11" * 32
        seed = cen.possession_challenge_seed(
            epoch_seed, AID, holder.peer_id, 0, 0, N_LEAVES, 4)
        now = int(time.time())
        req = {
            "v": 1, "artifactIdHex": AID_HEX,
            "peerIdHex": holder.peer_id.hex(),
            "fileIndex": 0, "rangeLo": 0, "rangeHi": N_LEAVES,
            "seedHex": seed.hex(),
            "indices": cen.sampled_leaf_indices(seed, 4, 0, N_LEAVES),
            "nonceHex": (b"\x22" * 32).hex(),
            "issuedAt": now, "expiresAt": now + 60,
        }
        body = json.dumps(req).encode()

        def post():
            r = urllib.request.Request(
                holder.url() + "/challenge", data=body,
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status
            except urllib.error.HTTPError as e:
                return e.code

        self.assertEqual(post(), 200)
        self.assertEqual(post(), 409)   # verbatim replay refused

    def test_challenge_addressed_to_other_peer_refused(self):
        holder = self.honest_node()
        other = tr.PeerIdentity(bytes([7]) * 32)
        challenger = Challenger()
        with self.assertRaises(ObserverError):
            challenger.challenge_peer(
                holder.url(), peer_id=other.peer_id, artifact_id=AID,
                file_index=0, range_lo=0, range_hi=N_LEAVES,
                file_root=ROOT, file_leaf_count=N_LEAVES,
                file_size=N_LEAVES * LEAF, now=int(time.time()))

    def test_transcript_rebound_to_other_peer_or_artifact_invalid(self):
        holder = self.honest_node()
        challenger, inputs, now = self._round(holder)
        t = inputs.transcripts[0]
        other_peer = tr.PeerIdentity(bytes([8]) * 32).peer_id
        for forged in (replace(t, peer=other_peer),
                       replace(t, artifact_id=hashlib.sha256(b"x").digest()),
                       replace(t, range_hi=N_LEAVES - 1),
                       replace(t, verified_at=now - 7200,
                               expires_at=now - 3600)):
            revealed = inputs.reveal_epoch_seed(
                now=t.expires_at)
            self.assertFalse(cen.transcript_valid(
                forged, AID, revealed, now,
                file_roots=list(inputs.file_roots),
                file_leaf_counts=list(inputs.file_leaf_counts)))

    def test_duplicate_peer_id_endpoints_lose_diversity_hint(self):
        # Same identity (copied statement / relay shape) at two
        # endpoints: counted once, hint withheld, no custody even
        # though both endpoints genuinely hold the bytes.
        identity = tr.PeerIdentity(bytes([42]) * 32)
        a = self.honest_node(identity=identity)
        b = self.honest_node(identity=identity)
        observer = Observer(local_test_mode=True)
        now = int(time.time())
        inputs = observer.census_round([a.url(), b.url()], MBYTES,
                                       now=now)
        self.assertEqual(len(inputs.statements), 1)
        self.assertTrue(any("duplicate PeerId" in reason
                            for _ep, reason in inputs.failures))
        self.assertFalse(inputs.in_custody(target=1, now=now))


class TestSeedDiscipline(unittest.TestCase):
    def test_default_epoch_seeds_are_fresh_and_unpredictable(self):
        a, b = Challenger(), Challenger()
        # No public seed attribute (H1); fingerprints differ.
        self.assertFalse(hasattr(a, "epoch_seed"))
        self.assertNotEqual(a.epoch_seed_fingerprint,
                            b.epoch_seed_fingerprint)
        with self.assertRaises(ObserverError):
            a.reveal_epoch_seed()   # current seed never revealable

    def test_challenge_count_floor_and_caps_enforced(self):
        with self.assertRaises(ObserverError):
            Challenger(challenge_count=cen.MIN_CHALLENGE_COUNT - 1)
        with self.assertRaises(ObserverError):
            Challenger(challenge_count=
                       peer_mod.MAX_CHALLENGE_WIRE_COUNT + 1)
        with self.assertRaises(ObserverError):
            Challenger(transcript_ttl=cen.MAX_TRANSCRIPT_TTL + 1)
        with self.assertRaises(ObserverError):
            Challenger(epoch_seed=b"short")

    def test_bad_endpoints_refused(self):
        observer = Observer()
        for endpoint in ("ftp://127.0.0.1:9", "http://user:pw@127.0.0.1",
                         "127.0.0.1:4001", ""):
            with self.assertRaises(ObserverError, msg=endpoint):
                observer.observe_peer(endpoint, AID)


def challenge_req(node, seed_byte, nonce_byte, count=4, lo=0, hi=N_LEAVES,
                  issued=None, window=10):
    now = int(time.time()) if issued is None else issued
    seed = bytes([seed_byte]) * 32
    return {
        "v": 1, "artifactIdHex": AID_HEX,
        "peerIdHex": node.peer_id.hex(),
        "fileIndex": 0, "rangeLo": lo, "rangeHi": hi,
        "seedHex": seed.hex(),
        "indices": cen.sampled_leaf_indices(seed, count, lo, hi),
        "nonceHex": (bytes([nonce_byte]) * 32).hex(),
        "issuedAt": now, "expiresAt": now + window,
    }


class TestFetchOnDemandBoundsH2(ObserverTestBase):
    """v0.6 audit H2: window <=10s default, TTL <=15min, and
    census_round challenges issued simultaneously under one
    shared seed window."""

    def test_defaults_tightened(self):
        self.assertLessEqual(obs_mod.DEFAULT_CHALLENGE_WINDOW_SECONDS, 10)
        self.assertLessEqual(obs_mod.DEFAULT_TRANSCRIPT_TTL, 900)
        self.assertLessEqual(cen.MAX_TRANSCRIPT_TTL, 900)
        self.assertLessEqual(peer_mod.MAX_CHALLENGE_WINDOW_SECONDS, 60)
        challenger = Challenger()
        self.assertLessEqual(challenger.window_seconds, 10)
        self.assertLessEqual(challenger.transcript_ttl, 900)
        with self.assertRaises(ObserverError):
            Challenger(transcript_ttl=901)
        with self.assertRaises(ObserverError):
            Challenger(window_seconds=61)

    def test_seven_identities_challenged_simultaneously(self):
        # 7 honest endpoints, each delaying its challenge answer
        # 0.3s: serial issuance would take >=2.1s of delay alone
        # and (pre-fix) each identity got its own successive
        # window. Now: one shared window, parallel answers.
        nodes = []
        for _ in range(7):
            n = self.honest_node()
            orig = n.answer_challenge

            def slow(req, client_ip=None, _orig=orig):
                time.sleep(0.3)
                return _orig(req, client_ip=client_ip)
            n.answer_challenge = slow
            nodes.append(n)
        observer = Observer(local_test_mode=True)
        started = time.monotonic()
        inputs = observer.census_round(
            [n.url() for n in nodes], MBYTES, now=int(time.time()))
        elapsed = time.monotonic() - started
        self.assertEqual(inputs.failures, ())
        self.assertEqual(len(inputs.transcripts), 7)
        windows = {(t.holder_issued_at, t.holder_expires_at)
                   for t in inputs.transcripts}
        self.assertEqual(len(windows), 1)      # ONE shared window
        (issued, expires), = windows
        self.assertLessEqual(expires - issued, 10)
        self.assertLess(elapsed, 1.8)          # parallel, not serial
        self.assertTrue(inputs.in_custody(
            target=7, now=inputs.measured_at))

    def test_accept_transcript_rejects_overlong_ttl(self):
        holder = self.honest_node()
        challenger = Challenger()
        observer = Observer(challenger=challenger,
                            local_test_mode=True)
        inputs = observer.census_round(
            [holder.url()], MBYTES, now=int(time.time()))
        t = inputs.transcripts[0]
        long_ttl = replace(t, expires_at=t.verified_at + 24 * 3600)
        self.assertFalse(challenger.accept_transcript(
            long_ttl, now=inputs.measured_at,
            file_roots=list(inputs.file_roots),
            file_leaf_counts=list(inputs.file_leaf_counts)))


class TestChallengeDosH3(ObserverTestBase):
    """v0.6 audit H3: /challenge duplicate/count bounds, per-IP
    rate limit, global+per-IP concurrency, response size bound,
    and a replay registry one attacker cannot fill to lock out
    honest challengers."""

    def test_duplicate_indices_and_count_over_range_refused(self):
        holder = self.honest_node()
        req = challenge_req(holder, 1, 2)
        req["indices"] = [req["indices"][0]] * len(req["indices"])
        status, _ = holder.answer_challenge(req, client_ip="45.1.1.1")
        self.assertEqual(status, 400)
        # Count capped by range size: 5 indices over a 4-leaf range.
        req = challenge_req(holder, 3, 4, count=4, lo=0, hi=4)
        req["indices"] = req["indices"] + [0]
        status, _ = holder.answer_challenge(req, client_ip="45.1.1.1")
        self.assertEqual(status, 400)
        # Control: a well-formed challenge still answers.
        status, _ = holder.answer_challenge(
            challenge_req(holder, 5, 6), client_ip="45.1.1.1")
        self.assertEqual(status, 200)

    def test_per_ip_rate_limit_other_ip_unaffected(self):
        holder = Node(challenge_rate_per_ip_per_minute=3)
        self.nodes.append(holder)
        holder.add_artifact(MBYTES, {0: LEAVES})
        for i in range(3):
            status, _ = holder.answer_challenge(
                challenge_req(holder, 10 + i, 20 + i),
                client_ip="45.2.2.2")
            self.assertEqual(status, 200)
        status, _ = holder.answer_challenge(
            challenge_req(holder, 13, 23), client_ip="45.2.2.2")
        self.assertEqual(status, 429)
        # A different source IP is not rate-limited by the flooder.
        status, _ = holder.answer_challenge(
            challenge_req(holder, 14, 24), client_ip="45.3.3.3")
        self.assertEqual(status, 200)

    def test_global_and_per_ip_concurrency_caps(self):
        holder = Node(challenge_max_concurrent=1,
                      challenge_max_concurrent_per_ip=1)
        self.nodes.append(holder)
        holder.add_artifact(MBYTES, {0: LEAVES})
        # Occupy the single global slot; another IP is refused 503
        # rather than queued into unbounded proof work.
        self.assertIsNone(holder._challenge_admit("45.4.4.4"))
        try:
            status, _ = holder.answer_challenge(
                challenge_req(holder, 30, 31), client_ip="45.5.5.5")
            self.assertEqual(status, 503)
        finally:
            holder._challenge_release("45.4.4.4")
        status, _ = holder.answer_challenge(
            challenge_req(holder, 30, 31), client_ip="45.5.5.5")
        self.assertEqual(status, 200)

    def test_registry_fill_does_not_lock_out_honest(self):
        # Global registry cap 4, attacker fills it from one IP;
        # an honest challenger from another IP still gets answered
        # (oldest attacker entries evicted), never 503-locked.
        holder = Node(max_seen_challenges=4,
                      max_seen_challenges_per_ip=100,
                      challenge_rate_per_ip_per_minute=1000)
        self.nodes.append(holder)
        holder.add_artifact(MBYTES, {0: LEAVES})
        for i in range(4):
            status, _ = holder.answer_challenge(
                challenge_req(holder, 40 + i, 50 + i),
                client_ip="45.6.6.6")
            self.assertEqual(status, 200)
        status, _ = holder.answer_challenge(
            challenge_req(holder, 60, 61), client_ip="45.7.7.7")
        self.assertEqual(status, 200)
        self.assertLessEqual(len(holder._seen_challenges), 4)

    def test_registry_per_ip_cap_and_expired_eviction(self):
        holder = Node(max_seen_challenges_per_ip=2,
                      challenge_rate_per_ip_per_minute=1000)
        self.nodes.append(holder)
        holder.add_artifact(MBYTES, {0: LEAVES})
        now = int(time.time())
        for i in range(2):
            status, _ = holder.answer_challenge(
                challenge_req(holder, 70 + i, 80 + i, issued=now),
                now=now, client_ip="45.8.8.8")
            self.assertEqual(status, 200)
        # Third from the same IP: per-IP registry cap (429, that
        # IP only); honest IP unaffected.
        status, _ = holder.answer_challenge(
            challenge_req(holder, 72, 82, issued=now),
            now=now, client_ip="45.8.8.8")
        self.assertEqual(status, 429)
        status, _ = holder.answer_challenge(
            challenge_req(holder, 73, 83, issued=now),
            now=now, client_ip="45.9.9.9")
        self.assertEqual(status, 200)
        # After the windows expire, entries are evicted and the
        # capped IP can challenge again.
        later = now + 60
        status, _ = holder.answer_challenge(
            challenge_req(holder, 74, 84, issued=later),
            now=later, client_ip="45.8.8.8")
        self.assertEqual(status, 200)

    def test_response_size_bound(self):
        # 64 full leaves + maximal proofs exceeds the response cap.
        responses = [(i, b"x" * LEAF, [b"\x00" * 32] * 64)
                     for i in range(peer_mod.MAX_CHALLENGE_WIRE_COUNT)]
        with self.assertRaises(ValueError):
            peer_mod.encode_challenge_response(
                b"peer", b"\x00" * 64, responses)
        # Duplicate indices refused at encode and decode.
        dup = [(0, b"x", []), (0, b"x", [])]
        with self.assertRaises(ValueError):
            peer_mod.encode_challenge_response(
                b"peer", b"\x00" * 64, dup)


class TestObserverDeadlineM3(ObserverTestBase):
    """v0.6 audit M3: total wall-clock deadline per endpoint —
    slow-drip killed — and bounded census_round parallelism."""

    def test_slow_drip_statement_killed_at_total_deadline(self):
        outer = self

        class DripHandler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                # Headers promise a body, then 1 byte every 0.15s:
                # inside any 0.6s per-read timeout, forever.
                self.send_response(200)
                self.send_header("Content-Length", "100000")
                self.end_headers()
                try:
                    for _ in range(200):
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        time.sleep(0.15)
                except OSError:
                    pass
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), DripHandler)
        httpd.daemon_threads = True
        thread = threading.Thread(target=httpd.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            observer = Observer(timeout=0.6, fetch_have=False)
            started = time.monotonic()
            with self.assertRaises(ObserverError):
                observer.observe_peer(
                    f"http://127.0.0.1:{httpd.server_address[1]}", AID)
            elapsed = time.monotonic() - started
            # Killed at the ~0.6s total deadline, not after the
            # 30s drip and not per-read-timeout-extended.
            self.assertLess(elapsed, 2.0)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_max_parallel_bounded_and_validated(self):
        with self.assertRaises(ObserverError):
            Observer(max_parallel=0)
        with self.assertRaises(ObserverError):
            Observer(max_parallel=obs_mod.MAX_MAX_PARALLEL + 1)
        self.assertEqual(Observer().max_parallel,
                         obs_mod.DEFAULT_MAX_PARALLEL)


class TestSeedGateL2(ObserverTestBase):
    """v0.6 audit L2 + H1 seed gating: zero/weak explicit seeds
    refused, rotating to the same or a previously used seed
    refused, seed revealable only after transcript expiry."""

    STRONG = hashlib.sha256(b"observer-test-seed-1").digest()
    STRONG2 = hashlib.sha256(b"observer-test-seed-2").digest()

    def test_zero_and_weak_explicit_seeds_refused(self):
        for weak in (b"\x00" * 32, b"\x11" * 32, b"\x07" * 64,
                     bytes(range(16)) * 2, bytes(range(32)), b"short",
                     b"passwordpasswordpasswordpassword"):
            with self.assertRaises(ObserverError, msg=weak[:8]):
                Challenger(epoch_seed=weak)
        Challenger(epoch_seed=self.STRONG)     # control passes

    def test_rotate_same_or_previously_used_seed_refused(self):
        challenger = Challenger(epoch_seed=self.STRONG)
        with self.assertRaises(ObserverError):
            challenger.rotate_epoch_seed(self.STRONG)
        challenger.rotate_epoch_seed(self.STRONG2)
        with self.assertRaises(ObserverError):
            challenger.rotate_epoch_seed(self.STRONG)   # reuse
        with self.assertRaises(ObserverError):
            challenger.rotate_epoch_seed(b"\x00" * 32)  # weak

    def test_seed_reveal_gated_until_transcript_expiry(self):
        holder = self.honest_node()
        challenger = Challenger(epoch_seed=self.STRONG)
        observer = Observer(challenger=challenger,
                            local_test_mode=True)
        inputs = observer.census_round(
            [holder.url()], MBYTES, now=int(time.time()))
        t = inputs.transcripts[0]
        # census_round retired the seed at round end (F4); reveal
        # is still gated until transcript expiry at both layers.
        with self.assertRaises(ObserverError):
            challenger.reveal_epoch_seed(now=t.verified_at)
        with self.assertRaises(ObserverError):
            inputs.reveal_epoch_seed(now=t.verified_at)
        self.assertEqual(
            inputs.reveal_epoch_seed(now=t.expires_at), self.STRONG)
        self.assertEqual(
            challenger.reveal_epoch_seed(now=t.expires_at),
            self.STRONG)
        # No assignment under a revealed seed: rotating back is
        # refused, and the next challenge runs under a fresh seed.
        with self.assertRaises(ObserverError):
            challenger.rotate_epoch_seed(self.STRONG)
        outcome = challenger.challenge_peer(
            holder.url(), peer_id=holder.peer_id, artifact_id=AID,
            file_index=0, range_lo=0, range_hi=N_LEAVES,
            file_root=ROOT, file_leaf_count=N_LEAVES,
            file_size=N_LEAVES * LEAF, now=int(time.time()))
        self.assertNotEqual(outcome.transcript.challenge_seed,
                            t.challenge_seed)


class _RawServer:
    """Raw-response HTTP server for deadline/parser regressions:
    the handler writes exactly the bytes the test dictates."""

    def __init__(self, responder):
        outer = self
        outer.responder = responder

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.close_connection = True
                try:
                    outer.responder(self)
                except OSError:
                    pass

            do_POST = do_GET

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self._thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class TestHeaderDripF1(ObserverTestBase):
    """Re-audit F1: header slow-drip must not pin the observer.
    The old http.client path set one per-recv timeout before
    getresponse(), so dripping header bytes inside that timeout
    extended the exchange indefinitely; the raw deadline reader
    re-arms every recv to the remaining total budget and a
    watchdog shutdown()s the socket at the deadline."""

    def _header_drip_server(self):
        def drip(handler):
            handler.wfile.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n"
                b"X-Drip: ")
            handler.wfile.flush()
            for _ in range(200):
                handler.wfile.write(b"x")   # head never completes
                handler.wfile.flush()
                time.sleep(0.15)
        server = _RawServer(drip)
        self.fabricators.append(server)
        return server

    def test_header_slow_drip_killed_at_total_deadline(self):
        server = self._header_drip_server()
        observer = Observer(timeout=0.6, fetch_have=False)
        started = time.monotonic()
        with self.assertRaises(ObserverError):
            observer.observe_peer(server.url(), AID)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_census_round_header_drip_bounded_and_named(self):
        server = self._header_drip_server()
        observer = Observer(timeout=0.6, fetch_have=False,
                            local_test_mode=True)
        started = time.monotonic()
        inputs = observer.census_round(
            [server.url()], MBYTES, now=int(time.time()))
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual(inputs.transcripts, ())
        self.assertTrue(inputs.failures)

    def test_round_future_timeout_abandons_pinned_observation(self):
        # Even a thread pinned OUTSIDE _fetch (here: a sleeping
        # observe_peer) cannot pin the round past its phase budget
        # + grace; it is abandoned and named as a failure.
        observer = Observer(timeout=0.2, fetch_have=False,
                            local_test_mode=True)

        def pinned(endpoint, artifact_id, now=None):
            time.sleep(3.0)
            raise ObserverError("too late")
        observer.observe_peer = pinned
        with mock.patch.object(obs_mod, "ROUND_FUTURE_GRACE_SECONDS",
                               0.1):
            started = time.monotonic()
            inputs = observer.census_round(
                ["http://127.0.0.1:9"], MBYTES,
                now=int(time.time()))
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0)
        self.assertTrue(any("abandoned" in reason
                            for _ep, reason in inputs.failures))

    def test_tls_handshake_drip_killed_at_deadline(self):
        # Raw TCP peer dripping garbage bytes: the TLS handshake
        # must die at the total deadline (watchdog shutdown), not
        # stretch per handshake recv.
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]

        def drip():
            try:
                conn, _addr = listener.accept()
                with conn:
                    for _ in range(100):
                        conn.sendall(b"\x16")
                        time.sleep(0.15)
            except OSError:
                pass
            finally:
                listener.close()
        threading.Thread(target=drip, daemon=True).start()
        started = time.monotonic()
        with self.assertRaises(ObserverError):
            obs_mod._fetch(f"https://127.0.0.1:{port}", "GET",
                           "/have", None, 1024, 0.6)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_hostname_endpoint_resolves_inside_deadline(self):
        def ok(handler):
            handler.wfile.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            handler.wfile.flush()
        server = _RawServer(ok)
        self.fabricators.append(server)
        status, body, ip, _port = obs_mod._fetch(
            f"http://localhost:{server.port}", "GET", "/have",
            None, 1024, 2.0)
        self.assertEqual((status, body), (200, b"ok"))
        self.assertIn(ip, ("127.0.0.1", "::1"))

    def test_chunked_response_and_header_cap(self):
        def chunked(handler):
            handler.wfile.write(
                b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n"
                b"\r\n5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n")
            handler.wfile.flush()
        server = _RawServer(chunked)
        self.fabricators.append(server)
        status, body, ip, _port = obs_mod._fetch(
            server.url(), "GET", "/have", None, 1024, 2.0)
        self.assertEqual((status, body, ip), (200, b"hello world",
                                               "127.0.0.1"))

        def huge_head(handler):
            handler.wfile.write(
                b"HTTP/1.1 200 OK\r\nX-Big: " + b"x" * 200_000
                + b"\r\nContent-Length: 0\r\n\r\n")
            handler.wfile.flush()
        server2 = _RawServer(huge_head)
        self.fabricators.append(server2)
        with self.assertRaises(ObserverError):
            obs_mod._fetch(server2.url(), "GET", "/have", None,
                           1024, 2.0)


class TestSeedLifecycleF4(ObserverTestBase):
    """Re-audit F4: reveal forces retirement; no assignments under
    a revealed seed; in-flight assignments block reveal."""

    STRONG = hashlib.sha256(b"observer-test-seed-f4").digest()

    def test_reveal_forces_retirement_of_current_seed(self):
        holder = self.honest_node()
        challenger = Challenger(epoch_seed=self.STRONG)
        kw = dict(peer_id=holder.peer_id, artifact_id=AID,
                  file_index=0, range_lo=0, range_hi=N_LEAVES,
                  file_root=ROOT, file_leaf_count=N_LEAVES,
                  file_size=N_LEAVES * LEAF)
        outcome = challenger.challenge_peer(
            holder.url(), now=int(time.time()), **kw)
        t = outcome.transcript
        # Inputs over the still-current seed (direct-challenge
        # batch, no round retirement yet).
        inputs = obs_mod.CensusInputs(
            artifact_id=AID, file_leaf_counts=(N_LEAVES,),
            file_roots=(ROOT,), transcripts=(t,),
            measured_at=t.verified_at,
            _epoch_seed=self.STRONG, _challenger=challenger)
        fp_before = challenger.epoch_seed_fingerprint
        self.assertEqual(fp_before, inputs.epoch_seed_fingerprint)
        with self.assertRaises(ObserverError):
            inputs.reveal_epoch_seed(now=t.verified_at)
        # Early attempt retired nothing.
        self.assertEqual(challenger.epoch_seed_fingerprint,
                         fp_before)
        self.assertEqual(
            inputs.reveal_epoch_seed(now=t.expires_at), self.STRONG)
        # Successful reveal forced rotation: current seed is fresh.
        self.assertNotEqual(challenger.epoch_seed_fingerprint,
                            fp_before)
        outcome2 = challenger.challenge_peer(
            holder.url(), now=int(time.time()), **kw)
        self.assertNotEqual(outcome2.transcript.challenge_seed,
                            t.challenge_seed)

    def test_inflight_assignment_blocks_reveal(self):
        challenger = Challenger(epoch_seed=self.STRONG)
        gen = challenger._begin_round()
        now = int(time.time())
        gen.inflight[object()] = now + 10   # window ends in 10s
        challenger._end_round(gen)
        # Transcript already registered would expire earlier; the
        # in-flight assignment could still mint one expiring at
        # window_end + TTL, so reveal waits for that.
        with self.assertRaises(ObserverError):
            challenger.reveal_epoch_seed(now=now + 11)
        self.assertEqual(
            challenger.reveal_epoch_seed(
                now=now + 10 + challenger.transcript_ttl),
            self.STRONG)


class TestChallengeByteRateF5(ObserverTestBase):
    """Re-audit F5: /challenge charges response bytes per IP and
    globally (defaults 8 MiB/min/IP, 64 MiB/min global), refused
    429 before proof generation, replay key unburned."""

    def _node(self, **kw):
        kw.setdefault("challenge_rate_per_ip_per_minute", 1000)
        holder = Node(**kw)
        self.nodes.append(holder)
        holder.add_artifact(MBYTES, {0: LEAVES})
        return holder

    def test_byte_rate_defaults_stated(self):
        self.assertEqual(
            peer_mod.DEFAULT_CHALLENGE_BYTES_PER_IP_PER_MINUTE,
            8 * 1024 * 1024)
        self.assertEqual(
            peer_mod.DEFAULT_CHALLENGE_BYTES_GLOBAL_PER_MINUTE,
            64 * 1024 * 1024)

    def test_per_ip_byte_cap_other_ip_unaffected(self):
        # One 4-leaf answer is ~1 MiB on the wire; a 1.1 MB budget
        # admits exactly one per IP per minute.
        holder = self._node(
            challenge_bytes_per_ip_per_minute=1_100_000)
        status, body = holder.answer_challenge(
            challenge_req(holder, 1, 2), client_ip="45.10.1.1")
        self.assertEqual(status, 200)
        # Charge settled to the exact encoded body length.
        self.assertEqual(
            holder._challenge_bytes_ip_total["45.10.1.1"], len(body))
        status, _ = holder.answer_challenge(
            challenge_req(holder, 3, 4), client_ip="45.10.1.1")
        self.assertEqual(status, 429)
        status, _ = holder.answer_challenge(
            challenge_req(holder, 5, 6), client_ip="45.10.2.2")
        self.assertEqual(status, 200)

    def test_global_byte_cap_bounds_all_ips(self):
        holder = self._node(
            challenge_bytes_per_ip_per_minute=64 * 1024 * 1024,
            challenge_bytes_global_per_minute=1_100_000)
        status, _ = holder.answer_challenge(
            challenge_req(holder, 11, 12), client_ip="45.11.1.1")
        self.assertEqual(status, 200)
        # A fresh IP with a full per-IP budget is still bounded by
        # the global egress cap.
        status, _ = holder.answer_challenge(
            challenge_req(holder, 13, 14), client_ip="45.11.2.2")
        self.assertEqual(status, 429)

    def test_byte_refusal_does_not_burn_replay_key(self):
        holder = self._node(
            challenge_bytes_per_ip_per_minute=1_100_000)
        status, _ = holder.answer_challenge(
            challenge_req(holder, 21, 22), client_ip="45.12.1.1")
        self.assertEqual(status, 200)
        req = challenge_req(holder, 23, 24)
        status, _ = holder.answer_challenge(
            req, client_ip="45.12.1.1")
        self.assertEqual(status, 429)      # byte budget exhausted
        # Same (seed, nonce) from an IP with budget: answered, so
        # the byte refusal never burned the replay key.
        status, _ = holder.answer_challenge(
            req, client_ip="45.12.2.2")
        self.assertEqual(status, 200)
        # Verbatim replay of an answered challenge: 409, and the
        # replay charges no bytes.
        before = holder._challenge_bytes_global_total
        status, _ = holder.answer_challenge(
            req, client_ip="45.12.2.2")
        self.assertEqual(status, 409)
        self.assertEqual(holder._challenge_bytes_global_total,
                         before)


class TestRegistryBoundsF6(ObserverTestBase):
    """Re-audit F6: transcript/peer registries are heap/counter
    based — no O(n) scan per registration, no O(n^2) fill."""

    def _fake_transcript(self, i, expires_at):
        return cen.PossessionTranscript(
            peer=b"peer-%d" % i, artifact_id=AID, file_index=0,
            range_lo=0, range_hi=N_LEAVES,
            challenge_seed=hashlib.sha256(b"s%d" % i).digest(),
            challenge_count=3, verified_at=expires_at - 60,
            expires_at=expires_at,
            responses_digest=hashlib.sha256(b"d%d" % i).digest(),
            holder_nonce=b"n" * 32)

    def test_observer_register_heap_eviction_and_expiry(self):
        challenger = Challenger()
        now = int(time.time())
        with mock.patch.object(obs_mod, "MAX_TRANSCRIPT_REGISTRY",
                               2000):
            started = time.monotonic()
            for i in range(20000):
                self.assertTrue(challenger._register(
                    self._fake_transcript(i, now + 3600), now))
            elapsed = time.monotonic() - started
            self.assertLessEqual(len(challenger._accepted), 2000)
            # Heap eviction: 20k registrations against a 2k cap is
            # far inside this bound; the old rebuild+min() scan
            # per call was O(n^2) in the cap.
            self.assertLess(elapsed, 5.0)
            # Replay of a retained transcript still refused.
            self.assertFalse(challenger._register(
                self._fake_transcript(19999, now + 3600), now))
        # Expired entries evict and the key may register afresh.
        challenger2 = Challenger()
        t = self._fake_transcript(1, now + 10)
        self.assertTrue(challenger2._register(t, now))
        self.assertFalse(challenger2._register(t, now))
        self.assertTrue(challenger2._register(t, now + 20))

    def test_peer_registry_no_scan_fill(self):
        holder = Node(max_seen_challenges=1000,
                      max_seen_challenges_per_ip=100000,
                      challenge_rate_per_ip_per_minute=100000)
        self.nodes.append(holder)
        now = int(time.time())
        started = time.monotonic()
        for i in range(20000):
            key = hashlib.sha256(b"k%d" % i).digest()
            ip = f"45.20.{i % 10}.1"
            self.assertIsNone(
                holder._seen_challenge_check(key, ip, now))
            self.assertTrue(holder._seen_challenge_record(
                key, ip, now + 600))
        elapsed = time.monotonic() - started
        self.assertLessEqual(len(holder._seen_challenges), 1000)
        self.assertEqual(
            sum(len(b) for b in holder._seen_by_ip.values()),
            len(holder._seen_challenges))
        self.assertLess(elapsed, 5.0)
        # Expired entries prune via the expiry heap.
        holder._seen_challenge_check(
            hashlib.sha256(b"fresh").digest(), "45.20.99.1",
            now + 601)
        self.assertEqual(len(holder._seen_challenges), 0)


class TestParserEscapesFinalF1(ObserverTestBase):
    """Final v0.6 audit F1: parser escapes must refuse named as
    ObserverError — exactly three ASCII status digits,
    Content-Length digits bounded before int(), IDNA host
    encoding, encode/getpeername/wrap_socket wrapped — and
    census_round catches per-peer exceptions of any type into
    failures, so one bad peer never aborts the round."""

    def _raw(self, payload):
        def respond(handler):
            handler.wfile.write(payload)
            handler.wfile.flush()
        server = _RawServer(respond)
        self.fabricators.append(server)
        return server

    @staticmethod
    def _shim(real, **overrides):
        """Module shim for obs_mod.socket/ssl: overrides apply
        only through the observer module, never globally — a
        global socket.socket patch leaks into server threads."""
        class Shim:
            def __getattr__(self, name):
                return getattr(real, name)
        shim = Shim()
        for name, value in overrides.items():
            setattr(shim, name, value)
        return shim

    def test_status_line_exactly_three_ascii_digits(self):
        for line in ("HTTP/1.1 0200 OK", "HTTP/1.1 99 OK",
                     "HTTP/1.1 600 OK", "HTTP/1.1 ٢٠٠ OK",
                     "HTTP/1.1 " + "9" * 5000 + " OK"):
            with self.assertRaises(ObserverError, msg=line[:24]):
                obs_mod._parse_response_head([line], "probe")
        status, _headers = obs_mod._parse_response_head(
            ["HTTP/1.1 200 OK"], "probe")
        self.assertEqual(status, 200)
        # Live: a thousands-of-digits status refuses named, never
        # escapes as int()'s conversion-limit ValueError.
        server = self._raw(
            b"HTTP/1.1 " + b"9" * 5000
            + b" OK\r\nContent-Length: 0\r\n\r\n")
        with self.assertRaises(ObserverError):
            obs_mod._fetch(server.url(), "GET", "/have", None,
                           1024, 2.0)

    def test_content_length_digits_bounded_before_int(self):
        for declared in (b"9" * 5000, b"9" * 20,
                         b"0" * 100 + b"2",
                         "٥".encode("utf-8"), b"+2", b"2.0"):
            server = self._raw(
                b"HTTP/1.1 200 OK\r\nContent-Length: " + declared
                + b"\r\n\r\nok")
            with self.assertRaises(ObserverError, msg=declared[:16]):
                obs_mod._fetch(server.url(), "GET", "/have", None,
                               1024, 2.0)
        server = self._raw(
            b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        status, body, _ip, _port = obs_mod._fetch(
            server.url(), "GET", "/have", None, 1024, 2.0)
        self.assertEqual((status, body), (200, b"ok"))

    def test_chunk_size_digits_bounded_before_int(self):
        server = self._raw(
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
            + b"f" * 100 + b"\r\nhello\r\n0\r\n\r\n")
        with self.assertRaises(ObserverError):
            obs_mod._fetch(server.url(), "GET", "/have", None,
                           1024, 2.0)

    def test_idna_host_encoded_bad_host_named(self):
        self.assertEqual(
            obs_mod._parse_endpoint("http://münchen.de:9")[1],
            "xn--mnchen-3ya.de")
        self.assertEqual(
            obs_mod._parse_endpoint("http://☃.net:9")[1],
            "xn--n3h.net")
        self.assertEqual(
            obs_mod._parse_endpoint("http://[::1]:9")[1], "::1")
        for endpoint in ("http://a..b:9",
                         "http://" + "a" * 64 + ".com:9"):
            with self.assertRaises(ObserverError, msg=endpoint):
                obs_mod._parse_endpoint(endpoint)
        # Live: DNS and the Host header both carry punycode.
        seen = {}

        def ok(handler):
            seen["host_header"] = handler.headers.get("Host")
            handler.wfile.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            handler.wfile.flush()
        server = _RawServer(ok)
        self.fabricators.append(server)

        def fake_getaddrinfo(host, port, family, socktype):
            seen["dns_host"] = host
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "",
                     ("127.0.0.1", port))]
        with mock.patch.object(
                obs_mod, "socket",
                self._shim(socket, getaddrinfo=fake_getaddrinfo)):
            status, body, _ip, _port = obs_mod._fetch(
                f"http://münchen.de:{server.port}", "GET", "/have",
                None, 1024, 2.0)
        self.assertEqual((status, body), (200, b"ok"))
        self.assertEqual(seen["dns_host"], "xn--mnchen-3ya.de")
        self.assertEqual(seen["host_header"],
                         f"xn--mnchen-3ya.de:{server.port}")

    def test_encode_getpeername_wrap_socket_failures_named(self):
        # Unencodable request line (unicode path prefix): named
        # ObserverError, never a bare UnicodeEncodeError.
        server = self._raw(
            b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        with self.assertRaises(ObserverError):
            obs_mod._fetch(f"http://127.0.0.1:{server.port}/☃",
                           "GET", "/have", None, 1024, 2.0)

        class FakeSock:
            def settimeout(self, _t):
                pass

            def connect(self, _addr):
                pass

            def getpeername(self):
                raise OSError("peer gone")

            def shutdown(self, _how):
                pass

            def close(self):
                pass
        with mock.patch.object(
                obs_mod, "socket",
                self._shim(socket, socket=lambda *a, **kw:
                           FakeSock())):
            with self.assertRaises(ObserverError) as ctx:
                obs_mod._fetch("http://127.0.0.1:9", "GET", "/have",
                               None, 1024, 2.0)
        self.assertIn("peer gone", str(ctx.exception))

        class PeerSock(FakeSock):
            def getpeername(self):
                return ("127.0.0.1", 4001)

        class BadContext:
            def __init__(self, error):
                self._error = error

            def wrap_socket(self, *a, **kw):
                raise self._error
        for error in (ValueError("bad SNI"),
                      obs_mod.ssl.SSLError("wrap failed")):
            with mock.patch.object(
                    obs_mod, "socket",
                    self._shim(socket, socket=lambda *a, **kw:
                               PeerSock())), \
                    mock.patch.object(
                        obs_mod, "ssl",
                        self._shim(
                            obs_mod.ssl,
                            create_default_context=(
                                lambda e=error: BadContext(e)))):
                with self.assertRaises(ObserverError):
                    obs_mod._fetch("https://127.0.0.1:9", "GET",
                                   "/have", None, 1024, 2.0)

    def test_census_round_one_bad_peer_never_aborts(self):
        holder = self.honest_node()
        # Live parser-escape peer beside the honest holder.
        bad = self._raw(
            b"HTTP/1.1 200 OK\r\nContent-Length: " + b"9" * 5000
            + b"\r\n\r\nok")
        observer = Observer(local_test_mode=True, fetch_have=False)
        inputs = observer.census_round(
            [bad.url(), holder.url()], MBYTES,
            now=int(time.time()))
        self.assertEqual(len(inputs.transcripts), 1)
        self.assertTrue(any(
            ep == bad.url() and "malformed Content-Length" in why
            for ep, why in inputs.failures))
        self.assertTrue(inputs.in_custody(
            target=1, now=inputs.measured_at))

        # Non-ObserverError escapes in each phase are named
        # failures too: observation, grouping, challenge.
        observer = Observer(local_test_mode=True)
        orig_observe = observer.observe_peer

        def flaky_observe(endpoint, artifact_id, now=None):
            if endpoint == "http://127.0.0.1:9":
                raise RuntimeError("boom-observation")
            if endpoint == "http://127.0.0.1:10":
                return obs_mod.PeerObservation(
                    endpoint=endpoint, peer_id=b"\x01" * 38,
                    statement={"seq": 1, "expires": 2**31,
                               "ranges": [(0, 0)]},  # malformed
                    envelope=b"", observed_ip="127.0.0.1",
                    observed_port=10, hint=cen.ObserverHint(),
                    observed_at=int(time.time()))
            return orig_observe(endpoint, artifact_id, now=now)
        observer.observe_peer = flaky_observe
        inputs = observer.census_round(
            ["http://127.0.0.1:9", "http://127.0.0.1:10",
             holder.url()], MBYTES, now=int(time.time()))
        self.assertEqual(len(inputs.transcripts), 1)
        reasons = dict(inputs.failures)
        self.assertIn("RuntimeError: boom-observation",
                      reasons["http://127.0.0.1:9"])
        self.assertIn("ValueError", reasons["http://127.0.0.1:10"])

        other = self.honest_node()
        challenger = Challenger()
        orig_challenge = challenger.challenge_peer

        def flaky_challenge(endpoint, **kw):
            if endpoint == other.url():
                raise KeyError("boom-challenge")
            return orig_challenge(endpoint, **kw)
        challenger.challenge_peer = flaky_challenge
        observer = Observer(challenger=challenger,
                            local_test_mode=True)
        inputs = observer.census_round(
            [holder.url(), other.url()], MBYTES,
            now=int(time.time()))
        self.assertEqual(len(inputs.transcripts), 1)
        self.assertTrue(any(
            ep == other.url() and "KeyError" in why
            for ep, why in inputs.failures))


class TestGenerationPruningFinalF4(ObserverTestBase):
    """Final v0.6 audit F4: pruning a seed generation leaves a
    reveal-not-before tombstone, and CensusInputs without the
    generation record falls back to measured_at + max holder
    window + max transcript TTL — pruning never makes a seed
    revealable early."""

    STRONG = hashlib.sha256(b"observer-test-seed-f4-final").digest()
    FALLBACK = (cen.MAX_HOLDER_WINDOW_SECONDS
                + cen.MAX_TRANSCRIPT_TTL)

    def _pruned_round(self, active_until_offset=900):
        challenger = Challenger(epoch_seed=self.STRONG)
        gen = challenger._begin_round()
        now = int(time.time())
        gen.active_until = now + active_until_offset
        challenger._end_round(gen)
        inputs = obs_mod.CensusInputs(
            artifact_id=AID, file_leaf_counts=(N_LEAVES,),
            file_roots=(ROOT,), transcripts=(), measured_at=now,
            _epoch_seed=self.STRONG, _challenger=challenger)
        for _ in range(80):
            challenger.rotate_epoch_seed()
        self.assertFalse(any(
            g.seed == self.STRONG
            for g in challenger._generations.values()))
        return challenger, gen, inputs, now

    def test_pruned_seed_gated_by_tombstone_and_fallback(self):
        challenger, _gen, inputs, now = self._pruned_round()
        digest = hashlib.sha256(self.STRONG).digest()
        self.assertEqual(
            challenger._pruned_reveal_not_before[digest], now + 900)
        # Old fallback (measured + window) revealed at +61 while
        # transcripts could live to +900: now refused until the
        # measured + window + MAX_TTL fallback instant.
        for at in (now + 61, now + 900, now + self.FALLBACK - 1):
            with self.assertRaises(ObserverError, msg=str(at - now)):
                inputs.reveal_epoch_seed(now=at)
        self.assertEqual(
            inputs.reveal_epoch_seed(now=now + self.FALLBACK),
            self.STRONG)

    def test_tombstone_exact_gate_without_fallback(self):
        challenger, _gen, _inputs, now = self._pruned_round()
        with self.assertRaises(ObserverError):
            challenger._reveal_seed(self.STRONG, now + 61)
        with self.assertRaises(ObserverError):
            challenger._reveal_seed(self.STRONG, now + 899)
        self.assertEqual(
            challenger._reveal_seed(self.STRONG, now + 900),
            self.STRONG)
        # Already public: re-reveal is not re-gated.
        self.assertEqual(
            challenger._reveal_seed(self.STRONG, now), self.STRONG)

    def test_fallback_without_challenger_and_exact_gate_retained(self):
        holder = self.honest_node()
        observer = Observer(local_test_mode=True)
        inputs = observer.census_round(
            [holder.url()], MBYTES, now=int(time.time()))
        t = inputs.transcripts[0]
        # Generation retained: exact gate — reveal at transcript
        # expiry, not delayed to the fallback instant.
        self.assertLess(t.expires_at,
                        inputs.measured_at + self.FALLBACK)
        self.assertEqual(
            inputs.reveal_epoch_seed(now=t.expires_at),
            inputs._epoch_seed)
        # No challenger record: conservative fallback governs.
        bare = replace(inputs, _challenger=None)
        with self.assertRaises(ObserverError):
            bare.reveal_epoch_seed(now=t.expires_at)
        with self.assertRaises(ObserverError):
            bare.reveal_epoch_seed(
                now=inputs.measured_at + self.FALLBACK - 1)
        self.assertEqual(
            bare.reveal_epoch_seed(
                now=inputs.measured_at + self.FALLBACK),
            inputs._epoch_seed)

    def test_no_assignment_or_evidence_under_pruned_revealed(self):
        challenger, gen, inputs, now = self._pruned_round(
            active_until_offset=0)
        revealed = inputs.reveal_epoch_seed(
            now=now + self.FALLBACK)
        self.assertEqual(revealed, self.STRONG)
        # The pruned generation object itself was never marked;
        # the revealed-hash check is what blocks it.
        self.assertFalse(gen.revealed)
        with self.assertRaises(ObserverError):
            challenger.challenge_peer(
                "http://127.0.0.1:9", peer_id=b"\x02" * 38,
                artifact_id=AID, file_index=0, range_lo=0,
                range_hi=N_LEAVES, file_root=ROOT,
                file_leaf_count=N_LEAVES, now=now, _round_gen=gen)
        fake = cen.PossessionTranscript(
            peer=b"\x02" * 38, artifact_id=AID, file_index=0,
            range_lo=0, range_hi=N_LEAVES,
            challenge_seed=hashlib.sha256(b"s").digest(),
            challenge_count=3, verified_at=now,
            expires_at=now + 60,
            responses_digest=hashlib.sha256(b"d").digest(),
            holder_nonce=b"n" * 32)
        self.assertFalse(challenger._register(fake, now, gen=gen))

    def test_tombstones_expire_generations_stay_bounded(self):
        clock = [int(time.time())]
        challenger = Challenger(epoch_seed=self.STRONG,
                                clock=lambda: clock[0])
        gen = challenger._begin_round()
        gen.active_until = clock[0] + 900
        challenger._end_round(gen)
        for _ in range(80):
            challenger.rotate_epoch_seed()
        digest = hashlib.sha256(self.STRONG).digest()
        self.assertIn(digest, challenger._pruned_reveal_not_before)
        self.assertLessEqual(len(challenger._generations), 65)
        clock[0] += 901
        challenger.rotate_epoch_seed()
        self.assertNotIn(digest,
                         challenger._pruned_reveal_not_before)


if __name__ == "__main__":
    unittest.main()
