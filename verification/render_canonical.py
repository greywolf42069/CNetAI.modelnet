#!/usr/bin/env python3
"""Render CANONICAL.md from verification/CANONICAL.template.md + manifest.json.

At freeze (Wolf-gated publish): fill the real deployer/start-nonce/multisig.
Without them it renders the placeholder template (addresses TBD) — that is
the form committed pre-freeze and shipped in the verification pack.

    python3 verification/render_canonical.py                 # placeholder
    python3 verification/render_canonical.py \
        --deployer 0x... --start-nonce 0 --multisig 0x... \
        [--mdinu-treasury 0x...] [--out CANONICAL.md]

CREATE addresses are computed in pure Python (RLP + vendored keccak, no
foundry dependency) and cross-checked against deploy/addresses.py logic.
Init-code hashes reuse deploy/deploy.py's ctor_args() so the published
hashes cannot drift from the deploy script's own encoding; they are only
rendered when deployer + multisig are known (args embed sibling/external
addresses). Pending contracts render as PENDING, never with invented hashes.
"""
import argparse, importlib.util, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _keccak import keccak256

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLACEHOLDER = "TBD-AT-FREEZE"

def rlp_create(deployer: bytes, nonce: int) -> str:
    # RLP([address, nonce]): address = 0x94 ++ 20B; nonce minimal big-endian,
    # 0 encodes as empty string 0x80.
    if nonce == 0:
        nonce_enc = b"\x80"
    elif nonce < 0x80:
        nonce_enc = bytes([nonce])
    else:
        raw = nonce.to_bytes((nonce.bit_length() + 7) // 8, "big")
        nonce_enc = bytes([0x80 + len(raw)]) + raw
    payload = b"\x94" + deployer + nonce_enc
    assert len(payload) < 56
    return "0x" + keccak256(bytes([0xC0 + len(payload)]) + payload).hex()[-40:]

def load_deploy():
    spec = importlib.util.spec_from_file_location(
        "modelnet_deploy", os.path.join(ROOT, "deploy", "deploy.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--deployer"); ap.add_argument("--start-nonce", type=int)
    ap.add_argument("--multisig"); ap.add_argument("--mdinu-treasury")
    ap.add_argument("--mdinu-same-as-multisig", action="store_true",
                    help="explicit opt-in: mdinu treasury IS the multisig")
    ap.add_argument("--plan-hash", help="from deploy/deploy.py --plan")
    ap.add_argument("--config-hash", help="frontend config sha256 (at flip)")
    ap.add_argument("--out", help="default: stdout")
    args = ap.parse_args()
    if bool(args.deployer) != (args.start_nonce is not None):
        ap.error("--deployer and --start-nonce must be given together")

    man = json.load(open(os.path.join(ROOT, "verification", "manifest.json")))
    tpl = open(os.path.join(ROOT, "verification", "CANONICAL.template.md")).read()
    by_deploy = {c["deploy_name"]: c for c in man["contracts"]}
    pending = {p["deploy_name"]: p for p in man.get("pending", [])}

    addresses = {}
    if args.deployer:
        raw = bytes.fromhex(args.deployer.removeprefix("0x"))
        assert len(raw) == 20, "deployer must be a 20-byte address"
        for i, name in enumerate(man["nonce_order"]):
            addresses[name] = rlp_create(raw, args.start_nonce + i)

    # Init-code hashes only when every input is known (fail-soft to TBD,
    # never guess an external address).
    init_hash = {}
    if addresses and args.multisig:
        dep = load_deploy()
        if not args.mdinu_treasury and not args.mdinu_same_as_multisig:
            ap.error("--mdinu-treasury required with --multisig, or pass "
                     "--mdinu-same-as-multisig explicitly (no silent default)")
        ext = {"multisig": args.multisig.lower(),
               "mdinu_treasury": (args.mdinu_treasury or args.multisig).lower(),
               "factory": dep.UNISWAP_FACTORY.lower(),
               "router": dep.UNISWAP_ROUTER.lower(), "weth": dep.WETH.lower()}
        for name, c in by_deploy.items():
            creation = bytes.fromhex(
                open(os.path.join(ROOT, "huff", f"{c['name']}.creation.bin")).read().strip())
            init = creation + dep.ctor_args(name, addresses, ext)
            init_hash[name] = (len(init), "0x" + keccak256(init).hex())

    rows = ["| Nonce | Contract | Address | Status |", "|---|---|---|---|"]
    for i, name in enumerate(man["nonce_order"]):
        nonce = str(args.start_nonce + i) if args.deployer else f"start+{i}"
        addr = f"`{addresses[name]}`" if name in addresses else PLACEHOLDER
        status = "landed, reproducible" if name in by_deploy else "Solidity — creation/runtime hashes join at freeze (forge artifact)"
        rows.append(f"| {nonce} | {name} | {addr} | {status} |")

    sections = []
    for i, name in enumerate(man["nonce_order"]):
        if name in pending:
            sections.append(f"### {name} (nonce start+{i}) — Solidity, hashes at freeze\n\n"
                            f"{pending[name]['note']}\n")
            continue
        c = by_deploy[name]
        src = f"huff/{c['name']}.huff"
        if c["name"] != name:
            src += f" (Huff deliverable name; deployed as {name})"
        lines = [f"### {name} (nonce start+{i})", "",
                 f"- Source: `{src}`",
                 f"  sha256 `{c['source_sha256']}`",
                 f"- Creation bytecode: `huff/{c['name']}.creation.bin`, {c['creation']['bytes']} bytes",
                 f"  sha256 (hex file) `{c['creation']['sha256_hexfile']}`",
                 f"  keccak256 (bytes) `{c['creation']['keccak256']}`",
                 f"- Runtime template: `huff/{c['name']}.runtime.bin`, {c['runtime']['bytes']} bytes"
                 + (f" (deployed = template ++ {c['runtime']['trailer_bytes']}-byte immutable trailer"
                    f" = {c['runtime']['deployed_bytes']} bytes)"
                    if c["runtime"]["trailer_bytes"] else " (deployed code, no trailer)"),
                 f"  sha256 (hex file) `{c['runtime']['sha256_hexfile']}`",
                 f"  keccak256 (bytes) `{c['runtime']['keccak256']}`",
                 f"- Constructor args appended to creation code: `{c['ctor_args']}`"]
        if name in init_hash:
            lines.append(f"- Init code: {init_hash[name][0]} bytes, "
                         f"keccak256 `{init_hash[name][1]}`")
        else:
            lines.append(f"- Init code hash: {PLACEHOLDER} "
                         f"(needs deployer + multisig; constructor args embed addresses)")
        sections.append("\n".join(lines) + "\n")

    comp = man["compiler"]
    out = (tpl.replace("{{COMPILER_PIN}}",
                       f"{comp['name']} {comp['version']} (rev {comp['rev']}), "
                       f"EVM target {comp['evm_target']}")
              .replace("{{DEPLOYER}}", args.deployer or PLACEHOLDER)
              .replace("{{START_NONCE}}",
                       str(args.start_nonce) if args.start_nonce is not None else PLACEHOLDER)
              .replace("{{MULTISIG}}", args.multisig or PLACEHOLDER)
              .replace("{{MDINU_TREASURY}}",
                       args.mdinu_treasury or
                       (args.multisig if args.mdinu_same_as_multisig
                        else PLACEHOLDER))
              .replace("{{GENESIS}}", "1798221600")
              .replace("{{PLAN_HASH}}", args.plan_hash or PLACEHOLDER)
              .replace("{{CONFIG_HASH}}", args.config_hash or "TBD-AT-FLIP")
              .replace("{{ASSET_URL}}", comp["asset_url"])
              .replace("{{ASSET_SHA256}}", comp["asset_sha256"])
              .replace("{{BINARY_SHA256}}", comp["binary_sha256_linux_x86_64"])
              .replace("{{NONCE_TABLE}}", "\n".join(rows))
              .replace("{{CONTRACT_SECTIONS}}", "\n".join(sections)))
    assert "{{" not in out, "unreplaced template placeholder remains"
    if args.out:
        open(args.out, "w").write(out)
        print(f"wrote {args.out} ({len(out)} bytes)")
    else:
        print(out)
    return 0

if __name__ == "__main__":
    sys.exit(main())
