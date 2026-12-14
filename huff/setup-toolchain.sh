#!/usr/bin/env bash
set -euo pipefail

# Idempotent installer for Huff Neo hnc v1.7.1 rev 2fe1d0c9 (cakevm/huff-neo).
# Pinned URL + sha256 (asset and binary). Compile with: hnc <file> -b -e cancun
# Safe after VM recycle: if the pinned binary is already present, exits 0.

VERSION="1.7.1"
TAG="v${VERSION}"
DEST_DIR="${HOME}/.local/bin"
DEST="${DEST_DIR}/hnc"

have_pinned() {
  [[ -x "${DEST}" ]] || return 1
  local out
  out="$("${DEST}" --version 2>/dev/null || true)"
  [[ "${out}" == *"${VERSION}"* ]]
}

if have_pinned; then
  echo "already installed"
  exit 0
fi

mkdir -p "${DEST_DIR}"

# Pinned asset (discovered once via GitHub API 2026-12-12, then frozen):
# reproducibility requires the URL and hash to be constants, not discovery.
asset_url="https://github.com/cakevm/huff-neo/releases/download/v1.7.1/hnc-v1.7.1-x86_64-unknown-linux-gnu.tar.gz"
asset_sha256="da57ff18630d75a27499adea7fe8e31a1cdb7984842b5ec533a32b3bdae1f1e2"
binary_sha256="62f3c6ad2edb1ef7f8f0b25c45150a108837b011c943444d13e288114d0fc569"

tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT
pkg="${tmp}/asset"

echo "downloading ${asset_url}"
curl -fSL --retry 3 --connect-timeout 10 -o "${pkg}" "${asset_url}"
echo "${asset_sha256}  ${pkg}" | sha256sum -c -

case "${asset_url}" in
  *.tar.gz|*.tgz)
    tar -xzf "${pkg}" -C "${tmp}"
    ;;
  *.zip)
    unzip -q "${pkg}" -d "${tmp}/unzipped"
    ;;
  *)
    # raw binary
    cp "${pkg}" "${tmp}/hnc"
    chmod +x "${tmp}/hnc"
    ;;
esac

bin=""
if [[ -x "${tmp}/hnc" ]]; then
  bin="${tmp}/hnc"
else
  # common layouts: root binary or bin/hnc in extracted tree
  while IFS= read -r p; do
    if [[ -f "$p" && -x "$p" ]]; then bin="$p"; break; fi
  done < <(find "${tmp}" -type f -name hnc 2>/dev/null)
fi

if [[ -z "${bin}" ]]; then
  echo "hnc binary not found in downloaded asset" >&2
  exit 1
fi

install -m 0755 "${bin}" "${DEST}"
echo "${binary_sha256}  ${DEST}" | sha256sum -c -

out="$("${DEST}" --version 2>&1 || true)"
echo "hnc --version: ${out}"
if [[ "${out}" != *"${VERSION}"* ]]; then
  echo "installed hnc does not report version ${VERSION}" >&2
  exit 1
fi

echo "installed ${VERSION} to ${DEST}"
echo "asset_url=${asset_url}"
