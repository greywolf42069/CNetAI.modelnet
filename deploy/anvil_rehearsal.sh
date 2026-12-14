#!/usr/bin/env bash
# End-to-end deploy-ceremony rehearsal on anvil. Sends NOTHING anywhere
# real: local anvil only (plain, or a fork if FORK_URL is set).
#
#   deploy/anvil_rehearsal.sh              # plain anvil, mainnet profile,
#                                          # codeless-ext rehearsal flag
#   FORK_URL=<mainnet rpc> deploy/anvil_rehearsal.sh
#                                          # anvil fork: real Uniswap code,
#                                          # full ext cross-checks, no flag
#
# Exercises the real ceremony shape: --plan -> PLAN_HASH -> fork-simulation
# -> deploy 8/8 at predicted addresses with --expect-plan-hash -> full
# readbacks -> CANONICAL.md (PRE-DEPLOY + DEPLOYED forms) -> negative
# gates (bad checksum, profile mismatch, mdinu silent-default, mainnet
# flag on wrong chain). Mainnet gates themselves are unit-tested in
# deploy/test_deploy.py (chain 1 simulated, never sent).
set -euo pipefail
cd "$(dirname "$0")/.."
ANVIL="${ANVIL:-$HOME/workspace/tools/foundry/bin/anvil}"
PORT="${PORT:-18545}"
RPC="http://127.0.0.1:$PORT"
DEPLOYER=0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266
MULTISIG=0x70997970C51812dc3A010C7d01b50e0d17dc79C8
OUT="$(mktemp -d)"
echo "rehearsal artifacts: $OUT"

if [ -n "${FORK_URL:-}" ]; then
  "$ANVIL" --port "$PORT" --fork-url "$FORK_URL" --silent &
  EXT_FLAGS=()
  echo "mode: anvil FORK of $FORK_URL (ext code checks enforced)"
else
  "$ANVIL" --port "$PORT" --silent &
  EXT_FLAGS=(--allow-codeless-ext-on-anvil)
  echo "mode: plain anvil (seeder ext wiring address-only; use FORK_URL for full fidelity)"
fi
ANVIL_PID=$!
trap 'kill $ANVIL_PID 2>/dev/null || true' EXIT
for i in $(seq 1 50); do
  curl -s -o /dev/null "$RPC" -X POST -H 'Content-Type: application/json' \
    -d '{"jsonrpc":"2.0","id":1,"method":"eth_chainId","params":[]}' && break
  sleep 0.2
done

COMMON=(--multisig "$MULTISIG" --mdinu-same-as-multisig)

echo "== unit tests"
python3 deploy/test_deploy.py 2>&1 | tail -3

echo "== plan (anvil chain, mainnet profile)"
PLAN_OUT=$(deploy/deploy.py --plan --chain-id 31337 --profile mainnet \
  --deployer "$DEPLOYER" --start-nonce 0 "${COMMON[@]}" \
  --canonical-out "$OUT/CANONICAL.predeploy.md")
echo "$PLAN_OUT"
PLAN_HASH=$(echo "$PLAN_OUT" | awk '/^PLAN_HASH/{print $2}')
test -n "$PLAN_HASH"
grep -q "PRE-DEPLOY COMMITMENT" "$OUT/CANONICAL.predeploy.md"

echo "== fork-simulation (eth_call creation, all 8)"
deploy/deploy.py --fork-simulation --rpc-url "$RPC" --profile mainnet \
  --deployer "$DEPLOYER" --start-nonce 0 "${COMMON[@]}" \
  "${EXT_FLAGS[@]}" --expect-plan-hash "$PLAN_HASH"

echo "== negative gates (each must refuse, nothing sent)"
expect_refuse() {
  if "$@" >"$OUT/neg.log" 2>&1; then
    echo "FAIL: command unexpectedly succeeded: $*"; cat "$OUT/neg.log"; exit 1
  fi
  echo "refused as expected: $(head -1 "$OUT/neg.log" | cut -c1-110)"
}
# bad EIP-55 checksum (one case flip)
expect_refuse deploy/deploy.py --plan --chain-id 31337 --deployer "$DEPLOYER" \
  --multisig 0x70997970c51812dc3A010C7d01b50e0d17dc79C8 --mdinu-same-as-multisig
# mdinu silent default
expect_refuse deploy/deploy.py --plan --chain-id 31337 --deployer "$DEPLOYER" \
  --multisig "$MULTISIG"
# profile/chain mismatch (sepolia profile forced against mainnet plan chain)
expect_refuse deploy/deploy.py --plan --chain-id 1 --profile sepolia \
  --deployer "$DEPLOYER" "${COMMON[@]}"
# --mainnet flag against anvil RPC
expect_refuse deploy/deploy.py --mainnet --rpc-url "$RPC" \
  --anvil-default-key "${COMMON[@]}" --yes --allow-dirty-tree \
  "${EXT_FLAGS[@]}"
# plan-hash drift
expect_refuse deploy/deploy.py --fork-simulation --rpc-url "$RPC" \
  --profile mainnet --deployer "$DEPLOYER" --start-nonce 0 "${COMMON[@]}" \
  "${EXT_FLAGS[@]}" \
  --expect-plan-hash 0x0000000000000000000000000000000000000000000000000000000000000000

echo "== deploy 8/8 (anvil account 0, explicit nonce map, plan-hash bound)"
deploy/deploy.py --rpc-url "$RPC" --rpc-url-2 "$RPC" --profile mainnet \
  --anvil-default-key --start-nonce 0 "${COMMON[@]}" \
  "${EXT_FLAGS[@]}" --allow-dirty-tree --yes \
  --expect-plan-hash "$PLAN_HASH" \
  --journal "$OUT/journal.jsonl" --lockfile "$OUT/.deploy.lock" \
  --canonical-out "$OUT/CANONICAL.deployed.md"
grep -q "^\*\*DEPLOYED\.\*\*" "$OUT/CANONICAL.deployed.md"
test ! -e "$OUT/.deploy.lock"
echo "journal:"; cat "$OUT/journal.jsonl" | python3 -c \
  'import json,sys; [print(json.loads(l)["event"], json.loads(l).get("contract","")) for l in sys.stdin]'
echo "REHEARSAL OK — artifacts in $OUT"
