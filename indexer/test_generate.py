#!/usr/bin/env python3
"""Offline tests for generate.py — fixture + mocked RPC, no network.
Run: python3 -m unittest test_generate -v   (from indexer/)"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import generate as g

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "fixtures", "logs.fixture.json")
ART_A = "0x" + "aa" * 32
ART_B = "0x" + "bb" * 32
ETH = 10**18


def fixture_events():
    logs, meta = g.load_fixture(FIXTURE)
    return [e for e in (g.decode_log(l) for l in logs) if e], meta


class DecodeTest(unittest.TestCase):
    def test_fixture_decodes_and_ignores_foreign_topic(self):
        events, meta = fixture_events()
        self.assertEqual(len(events), 6)  # 7 logs, 1 foreign topic
        first = events[0]
        self.assertEqual(first["kind"], "sponsored")
        self.assertEqual(first["netWei"], int(0.97 * ETH))
        self.assertEqual(first["feeWei"], int(0.03 * ETH))
        self.assertEqual(first["manifestURI"], "ipfs://model-a")
        self.assertEqual(first["sponsor"], "0x" + "01" * 20)

    def test_malformed_sponsored_fails_closed(self):
        logs, _ = g.load_fixture(FIXTURE)
        bad = dict(logs[0])
        bad["data"] = "0x" + "00" * 32  # truncated
        with self.assertRaises(g.IndexerError):
            g.decode_log(bad)

    def test_removed_log_ignored(self):
        logs, _ = g.load_fixture(FIXTURE)
        gone = dict(logs[0], removed=True)
        self.assertIsNone(g.decode_log(gone))


class AggregateTest(unittest.TestCase):
    def test_ranking_escrow_sponsors_fees(self):
        events, _ = fixture_events()
        rows = g.aggregate(events, {})
        # B withdrew to zero -> dropped; A (3.395) ranks above C (0.00485)
        self.assertEqual([r["artifactId"] for r in rows],
                         [ART_A, "0x" + "cc" * 32])
        a, c = rows
        self.assertEqual(a["escrowWei"], str(int(3.395 * ETH)))
        self.assertAlmostEqual(a["escrowEth"], 3.395)
        self.assertEqual(a["sponsors"], 2)
        self.assertEqual(a["sponsorsEver"], 2)
        self.assertAlmostEqual(a["feesEth"], 0.105)
        self.assertEqual(a["model"], "ipfs://model-a-v2")  # latest non-empty
        self.assertEqual(a["deposits"], 3)
        self.assertEqual(c["model"], "WizardLM-2 8x22B")
        self.assertEqual(c["sponsors"], 1)

    def test_frontend_row_shape(self):
        # frontend/app.js renderLeaderboard: r.model, r.sizeGb.toFixed(1)
        # (guarded >0), r.escrowEth.toFixed(3), r.sponsors, r.status
        events, _ = fixture_events()
        for r in g.aggregate(events, {}):
            self.assertIsInstance(r["model"], str)
            self.assertIsInstance(r["sizeGb"], (int, float))
            self.assertIsInstance(r["escrowEth"], float)
            self.assertIsInstance(r["sponsors"], int)
            self.assertIsInstance(r["status"], str)

    def test_labels_override_model_size_status(self):
        events, _ = fixture_events()
        rows = g.aggregate(events, {ART_A: {"model": "Model A",
                                            "sizeGb": 281,
                                            "status": "DELISTED"}})
        self.assertEqual((rows[0]["model"], rows[0]["sizeGb"],
                          rows[0]["status"]), ("Model A", 281, "DELISTED"))

    def test_include_empty_keeps_withdrawn_artifact(self):
        events, _ = fixture_events()
        rows = g.aggregate(events, {}, include_empty=True)
        b = [r for r in rows if r["artifactId"] == ART_B]
        self.assertEqual(len(b), 1)
        self.assertEqual(b[0]["escrowWei"], "0")
        self.assertEqual(b[0]["sponsors"], 0)       # position closed
        self.assertEqual(b[0]["sponsorsEver"], 1)

    def test_duplicate_log_counted_once(self):
        events, _ = fixture_events()
        rows = g.aggregate(events + [events[0]], {})
        self.assertEqual(rows[0]["escrowWei"], str(int(3.395 * ETH)))

    def test_negative_escrow_fails_closed(self):
        # Withdrawal without its deposit (fromBlock too late) must abort,
        # never publish a negative/wrong board.
        events, _ = fixture_events()
        orphan = [e for e in events if e["kind"] == "withdrawn"]
        with self.assertRaises(g.IndexerError):
            g.aggregate(orphan, {})


class FetchTest(unittest.TestCase):
    def test_chunk_halving_on_rpc_range_error(self):
        logs, _ = g.load_fixture(FIXTURE)
        calls = []

        class FakeRpc:
            def call(self, method, params):
                rng = (int(params[0]["fromBlock"], 16),
                       int(params[0]["toBlock"], 16))
                calls.append(rng)
                if rng[1] - rng[0] > 2:
                    raise g.RpcError("range too large")
                return [l for l in logs
                        if rng[0] <= int(l["blockNumber"], 16) <= rng[1]]

        got = g.fetch_logs(FakeRpc(), ["0x" + "11" * 20], 100, 105, 10000)
        self.assertEqual(len(got), 7)
        self.assertGreater(len(calls), 1)  # it did halve and retry


class CliTest(unittest.TestCase):
    def run_cli(self, *extra, env=None):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "leaderboard.json")
            e = dict(os.environ, **(env or {}))
            # never let a stray operator env leak into the test
            for k in list(e):
                if k.startswith("MODELNET_") and k not in (env or {}):
                    del e[k]
            r = subprocess.run(
                [sys.executable, os.path.join(HERE, "generate.py"),
                 "--out", out, *extra],
                capture_output=True, text=True, env=e)
            board = None
            if os.path.exists(out):
                with open(out) as f:
                    board = json.load(f)
            return r, board

    def test_prelaunch_empty_no_vault(self):
        r, board = self.run_cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(board["preLaunch"])
        self.assertEqual(board["rows"], [])
        self.assertEqual(board["totals"]["escrowWei"], "0")

    def test_zero_address_vault_is_prelaunch(self):
        r, board = self.run_cli(env={
            "MODELNET_SPONSOR_VAULT": g.ZERO_ADDRESS})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(board["preLaunch"])
        self.assertEqual(board["rows"], [])

    def test_fixture_end_to_end(self):
        r, board = self.run_cli("--fixture", FIXTURE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(board["preLaunch"])
        self.assertEqual(board["chainId"], 11155111)
        self.assertEqual(board["toBlock"], 105)
        self.assertEqual(board["eventsIndexed"], 6)
        self.assertEqual(len(board["rows"]), 2)
        self.assertEqual(board["totals"]["escrowWei"],
                         str(int(3.39985 * ETH)))


if __name__ == "__main__":
    unittest.main()
