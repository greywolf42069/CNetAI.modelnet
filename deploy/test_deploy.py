#!/usr/bin/env python3
"""Unit tests for deploy/deploy.py — no network, no sending.

Run: python3 -m unittest deploy.test_deploy  (from repo root)
 or: python3 deploy/test_deploy.py
Mainnet-gate tests simulate chain 1 purely in-process; nothing here
ever broadcasts.
"""
import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "modelnet_deploy", os.path.join(ROOT, "deploy", "deploy.py"))
dep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dep)

ANVIL0 = "0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266"
ANVIL1 = "0x70997970C51812dc3A010C7d01b50e0d17dc79C8"
ANVIL2 = "0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC"


class TestKeccakAndChecksum(unittest.TestCase):
    def test_keccak_vectors(self):
        self.assertEqual(
            dep.keccak256(b"").hex(),
            "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")
        self.assertEqual(
            dep.keccak256(b"abc").hex(),
            "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45")
        self.assertEqual(
            dep.keccak256(b"\x00" * 135).hex(),
            "29e3704feeca7fb9ba229f0fa04d9b36449cf3ad6e1d85d9cfff3a10df9abc3e")

    def test_checksum_roundtrip(self):
        for a in (ANVIL0, ANVIL1, dep.UNISWAP_FACTORY, dep.UNISWAP_ROUTER,
                  dep.WETH, dep.SEPOLIA_FACTORY, dep.SEPOLIA_ROUTER,
                  dep.SEPOLIA_WETH):
            self.assertEqual(dep.to_checksum(a.lower()), a)
            self.assertEqual(dep.check_addr("x", a), a.lower())

    def test_bad_checksum_refuses(self):
        # One case-flipped letter = broken checksum.
        bad = "0xf39fd6e51aad88F6F4ce6aB8827279cffFb92266"
        with self.assertRaises(dep.DeployError):
            dep.check_addr("multisig", bad)

    def test_unchecksummed_refuses(self):
        with self.assertRaises(dep.DeployError):
            dep.check_addr("multisig", ANVIL1.lower())
        with self.assertRaises(dep.DeployError):
            dep.check_addr("multisig", "0x" + ANVIL1[2:].upper())

    def test_zero_and_garbage_refuse(self):
        for bad in ("0x" + "0" * 40, "0x123", "not-an-address", ""):
            with self.assertRaises(dep.DeployError):
                dep.check_addr("x", bad)


class TestConstantsAndCtor(unittest.TestCase):
    def test_genesis_and_bounds(self):
        dep.guard_constants()
        self.assertEqual(dep.LAUNCH_TS, 1798221600)  # Dec25 18UTC/12CST
        # Bounds = exact Dec-25 18:00 UTC anniversaries (old +64800).
        self.assertEqual(dep.DECAY_BOUNDS,
                         [1861380000, 1955988000, 2113840800, 2587140000])
        self.assertEqual(dep.LAUNCH_TS + dep.VESTING_SECONDS, 1877104800)

    def test_fee_router_ctor_carries_shifted_bounds(self):
        addr = dep.predict_addresses(ANVIL0.lower(), 0)
        ext = {"multisig": ANVIL1.lower(), "mdinu_treasury": ANVIL2.lower(),
               "factory": dep.UNISWAP_FACTORY.lower(),
               "router": dep.UNISWAP_ROUTER.lower(),
               "weth": dep.WETH.lower()}
        args = dep.ctor_args("FeeRouter", addr, ext)
        words = [int.from_bytes(args[i:i + 32], "big")
                 for i in range(0, len(args), 32)]
        self.assertEqual(len(words), 7)
        self.assertEqual(words[0], int(ANVIL1.lower(), 16))
        self.assertEqual(words[1], int(addr["LiquiditySeeder"], 16))
        self.assertEqual(words[2], int(ANVIL2.lower(), 16))
        self.assertEqual(words[3:], dep.DECAY_BOUNDS)
        auction = dep.ctor_args("SeatAuction", addr, ext)
        self.assertEqual(len(auction), 4 * 32)
        self.assertEqual(int.from_bytes(auction[-32:], "big"), dep.LAUNCH_TS)
        self.assertEqual(int.from_bytes(auction[64:96], "big"),
                         int(addr["LiquiditySeeder"], 16))

    def test_genesis_wiring_deletes_bounty_reserve(self):
        self.assertNotIn("BountyReserve", dep.ORDER)
        self.assertEqual(dep.ORDER, [
            "SeatToken", "SeatAuction", "SponsorshipVault", "FeeRouter",
            "FounderVesting", "LiquiditySeeder", "SeatStaking"])
        addr = dep.predict_addresses(ANVIL0.lower(), 0)
        ext = {"multisig": ANVIL1.lower(), "mdinu_treasury": ANVIL2.lower(),
               "factory": dep.UNISWAP_FACTORY.lower(),
               "router": dep.UNISWAP_ROUTER.lower(),
               "weth": dep.WETH.lower()}
        staking = dep.ctor_args("SeatStaking", addr, ext)
        self.assertEqual(len(staking), 2 * 32)
        self.assertEqual(int.from_bytes(staking[:32], "big"),
                         int(addr["SeatToken"], 16))
        self.assertEqual(int.from_bytes(staking[32:], "big"), dep.MIN_STAKE)
        seeder = dep.ctor_args("LiquiditySeeder", addr, ext)
        self.assertEqual(len(seeder), 5 * 32)


class TestCreatePrediction(unittest.TestCase):
    def test_anvil_known_addresses(self):
        addr = dep.predict_addresses(ANVIL0.lower(), 0)
        self.assertEqual(addr["SeatToken"].lower(),
                         "0x5fbdb2315678afecb367f032d93f642f64180aa3")
        self.assertEqual(addr["SeatAuction"].lower(),
                         "0xe7f1725e7734ce288f8367e1bb143e90bb3f0512")

    def test_rlp_vectors(self):
        self.assertEqual(dep.rlp_encode(b""), b"\x80")
        self.assertEqual(dep.rlp_encode(0), b"\x80")
        self.assertEqual(dep.rlp_encode(1024), b"\x82\x04\x00")
        self.assertEqual(dep.rlp_encode([b"cat", b"dog"]),
                         b"\xc8\x83cat\x83dog")


class TestSigning(unittest.TestCase):
    def test_anvil_key_address(self):
        priv = dep.parse_private_key(dep.ANVIL_KEY)
        self.assertEqual(dep.privkey_to_address(priv), ANVIL0.lower())

    def test_sign_and_recover(self):
        priv = dep.parse_private_key(dep.ANVIL_KEY)
        raw, tx_hash = dep.sign_create_tx(
            priv, 31337, 0, 10**9, 2 * 10**9, 500000, b"\x60\x00")
        self.assertTrue(raw.startswith(b"\x02"))
        self.assertEqual(tx_hash, dep.keccak_hex(raw))
        # Deterministic (RFC6979): same inputs, same raw tx.
        raw2, _ = dep.sign_create_tx(priv, 31337, 0, 10**9, 2 * 10**9,
                                     500000, b"\x60\x00")
        self.assertEqual(raw, raw2)

    def test_bad_keys_refuse(self):
        for bad in ("", "0x1234", "0x" + "0" * 64, "zz" * 32):
            with self.assertRaises(dep.DeployError):
                dep.parse_private_key(bad)


class TestProfileAndMdinu(unittest.TestCase):
    def test_profile_derived(self):
        self.assertEqual(dep.resolve_profile(1, None), "mainnet")
        self.assertEqual(dep.resolve_profile(11155111, None), "sepolia")
        self.assertEqual(dep.resolve_profile(31337, "sepolia"), "sepolia")

    def test_profile_mismatch_refuses(self):
        with self.assertRaises(dep.DeployError):
            dep.resolve_profile(11155111, "mainnet")
        with self.assertRaises(dep.DeployError):
            dep.resolve_profile(1, "sepolia")
        with self.assertRaises(dep.DeployError):
            dep.resolve_profile(8453, None)  # unknown chain

    def test_mdinu_explicit_or_optin_only(self):
        ms = ANVIL1.lower()
        self.assertEqual(dep.resolve_mdinu(ms, None, True), ms)
        self.assertEqual(dep.resolve_mdinu(ms, ANVIL2, False), ANVIL2.lower())
        with self.assertRaises(dep.DeployError):  # silent default
            dep.resolve_mdinu(ms, None, False)
        with self.assertRaises(dep.DeployError):  # both
            dep.resolve_mdinu(ms, ANVIL2, True)
        with self.assertRaises(dep.DeployError):  # equal without opt-in
            dep.resolve_mdinu(ms, ANVIL1, False)


def _gates(**over):
    base = dict(chain_id=1, mainnet_flag=True,
                env_value=dep.MAINNET_ENV_VALUE,
                launch_ts_override=False, allow_dirty=False,
                allow_codeless_ext=False, expect_plan_hash="0xabc",
                max_fee_given=True, rpc2_given=True,
                start_nonce_given=True, yes_flag=False,
                ext_overridden=False)
    base.update(over)
    return dep.mainnet_gate_failures(**base)


class TestMainnetGates(unittest.TestCase):
    def test_all_gates_hold(self):
        self.assertEqual(_gates(), [])

    def test_each_gate_refuses_alone(self):
        cases = [
            dict(mainnet_flag=False),
            dict(env_value=None),
            dict(env_value="yes"),
            dict(launch_ts_override=True),
            dict(allow_dirty=True),
            dict(allow_codeless_ext=True),
            dict(expect_plan_hash=None),
            dict(max_fee_given=False),
            dict(rpc2_given=False),
            dict(start_nonce_given=False),
            dict(yes_flag=True),
            dict(ext_overridden=True),
        ]
        for over in cases:
            self.assertTrue(_gates(**over), f"gate {over} must refuse")

    def test_mainnet_flag_on_wrong_chain_refuses(self):
        self.assertTrue(_gates(chain_id=11155111))
        self.assertTrue(_gates(chain_id=31337))

    def test_rehearsal_chains_ungated(self):
        self.assertEqual(_gates(chain_id=11155111, mainnet_flag=False,
                                env_value=None, expect_plan_hash=None,
                                max_fee_given=False, rpc2_given=False,
                                start_nonce_given=False), [])

    def test_confirmation_string_binds_all_three(self):
        s = dep.confirmation_string(ANVIL1.lower(), ANVIL2.lower())
        self.assertEqual(s, f"DEPLOY MAINNET {ANVIL1} {ANVIL2} 1798221600")


class TestPlanHash(unittest.TestCase):
    def _plan(self, multisig=ANVIL1):
        addr = dep.predict_addresses(ANVIL0.lower(), 0)
        ext = {"multisig": multisig.lower(),
               "mdinu_treasury": multisig.lower(),
               "factory": dep.UNISWAP_FACTORY.lower(),
               "router": dep.UNISWAP_ROUTER.lower(),
               "weth": dep.WETH.lower()}
        init = {n: b"\x00" + dep.ctor_args(n, addr, ext) for n in dep.ORDER}
        return dep.build_plan(1, "mainnet", ANVIL0.lower(), 0, ext,
                              dep.LAUNCH_TS, addr, init)

    def test_deterministic_and_sensitive(self):
        self.assertEqual(self._plan()["plan_hash"],
                         self._plan()["plan_hash"])
        self.assertNotEqual(self._plan()["plan_hash"],
                            self._plan(ANVIL2)["plan_hash"])


class TestReceiptAndBalance(unittest.TestCase):
    def test_receipt_status_none_refuses(self):
        with self.assertRaises(dep.DeployError):
            dep.validate_receipt({"status": None,
                                  "contractAddress": "0xabc"}, "0xabc", "0x1")
        with self.assertRaises(dep.DeployError):
            dep.validate_receipt({"contractAddress": "0xabc"}, "0xabc", "0x1")
        with self.assertRaises(dep.DeployError):
            dep.validate_receipt(None, "0xabc", "0x1")
        with self.assertRaises(dep.DeployError):
            dep.validate_receipt({"status": "0x0",
                                  "contractAddress": "0xabc"}, "0xabc", "0x1")
        with self.assertRaises(dep.DeployError):
            dep.validate_receipt({"status": "0x1",
                                  "contractAddress": "0xdef"}, "0xabc", "0x1")
        self.assertEqual(
            dep.validate_receipt({"status": "0x1",
                                  "contractAddress": "0xABC"}, "0xabc", "0x1"),
            "0xabc")

    def test_required_balance_worst_case(self):
        limits, required = dep.required_balance([100000, 200000], 25,
                                                10 * 10**9)
        self.assertEqual(limits, [125000, 250000])
        self.assertEqual(required, 375000 * 10 * 10**9)


class TestCanonicalRender(unittest.TestCase):
    def test_predeploy_is_labeled_and_complete(self):
        addr = dep.predict_addresses(ANVIL0.lower(), 0)
        ext = {"multisig": ANVIL1.lower(), "mdinu_treasury": ANVIL1.lower(),
               "factory": dep.UNISWAP_FACTORY.lower(),
               "router": dep.UNISWAP_ROUTER.lower(),
               "weth": dep.WETH.lower()}
        init = {n: b"\x00" + dep.ctor_args(n, addr, ext) for n in dep.ORDER}
        plan = dep.build_plan(1, "mainnet", ANVIL0.lower(), 0, ext,
                              dep.LAUNCH_TS, addr, init)
        text = dep.render_canonical(plan, "PRE-DEPLOY",
                                    {n: None for n in dep.ORDER})
        self.assertIn("PRE-DEPLOY COMMITMENT", text)
        self.assertIn("nothing is deployed yet", text)
        self.assertIn("1798221600", text)
        self.assertIn(plan["plan_hash"], text)
        self.assertIn("TBD-AT-FLIP", text)  # config hash slot
        self.assertIn(ANVIL1, text)         # checksummed multisig
        self.assertIn("exactly one approval, exact amount", text)
        for name in dep.ORDER:
            self.assertIn(name, text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
