#!/usr/bin/env python3
"""ModelNet v0.1 demo — origin kill + slice reconstruction.

Scenario:
  1. Create deterministic test artifact: 3 MiB = 12 leaves of 256 KiB.
  2. Node A (origin) serves everything.
  3. Node B fetches first half of the leaf range; node C fetches second half.
  4. Origin A is KILLED.
  5. Fresh node D reconstructs the full artifact from B and C only.
  6. Byte-identical hash check.

Prints PASS lines; exits non-zero on any failure.
"""

import hashlib
import sys

from protocol import merkle
from protocol.manifest import (build_manifest, encode_manifest, artifact_id,
                               decode_and_validate)
from protocol.peer import Node, fetch_manifest, fetch_and_store
from protocol.slices import sample_indices, verify_challenge_response

SIZE = 3 * 1024 * 1024  # 3 MiB -> 12 leaves of 256 KiB
LEAF = merkle.LEAF_SIZE


def make_artifact_bytes() -> bytes:
    # deterministic bytes, no RNG state needed across runs
    out = bytearray()
    ctr = 0
    while len(out) < SIZE:
        out += hashlib.sha256(f"modelnet-demo-{ctr}".encode()).digest()
        ctr += 1
    return bytes(out[:SIZE])


def run(verbose=True):
    def log(msg):
        if verbose:
            print(msg)

    data = make_artifact_bytes()
    leaves = [data[i:i + LEAF] for i in range(0, len(data), LEAF)]
    n_leaves = len(leaves)
    log(f"artifact: {SIZE} bytes, {n_leaves} leaves of {LEAF}")

    root = merkle.root_from_leaves(leaves)
    m = build_manifest([{
        "path": "demo.bin", "size": len(data),
        "leafCount": n_leaves, "merkleRoot": root,
    }], created_at=1766000000)
    mbytes = encode_manifest(m)
    aid = artifact_id(mbytes).hex()
    log(f"artifactId: {aid}")

    # -- spin up nodes ---------------------------------------------------------
    A, B, C, D = Node(), Node(), Node(), Node()
    nodes = [A, B, C, D]
    for n in nodes:
        n.serve_background()
    try:
        aidA = A.add_artifact(mbytes, {0: leaves})
        assert aidA == aid
        log(f"node A (origin) serving at {A.url()}")

        half = n_leaves // 2
        # B fetches first half, C second half — verify-before-store inside
        mbytes_b = fetch_manifest(A.url(), aid)
        nb = fetch_and_store(A.url(), B, mbytes_b, aid, {0: [(0, half)]})
        nc = fetch_and_store(A.url(), C, mbytes_b, aid, {0: [(half, n_leaves)]})
        log(f"node B fetched leaves 0..{half - 1} ({nb} verified & stored)")
        log(f"node C fetched leaves {half}..{n_leaves - 1} ({nc} verified & stored)")

        # possession challenge on B's slice
        seed = b"demo-challenge-seed"
        rngs = [(0, half)]
        count = 3
        storeB = B.artifact(aid)["store"]
        resp = storeB.answer_challenge(0, seed, count, rngs)
        ok = verify_challenge_response(root, n_leaves, seed, count, rngs, resp)
        assert ok, "B challenge verification failed"
        log(f"PASS possession challenge on B slice ({count} sampled leaves)")

        # KILL origin A
        A.stop()
        nodes.remove(A)
        log("origin A KILLED")

        # fresh node D reconstructs from B and C only
        mbytes_d = fetch_manifest(B.url(), aid)
        assert mbytes_d == mbytes, "manifest mismatch from B"
        fetch_and_store(B.url(), D, mbytes_d, aid, {0: [(0, half)]})
        fetch_and_store(C.url(), D, mbytes_d, aid, {0: [(half, n_leaves)]})
        storeD = D.artifact(aid)["store"]
        assert len(storeD.leaves[0]) == n_leaves, "D missing leaves"

        recon = b"".join(storeD.leaves[0][i] for i in range(n_leaves))
        h_orig = hashlib.sha256(data).hexdigest()
        h_recon = hashlib.sha256(recon).hexdigest()
        assert h_orig == h_recon, f"hash mismatch {h_orig} != {h_recon}"
        log(f"PASS artifact reconstructed byte-identical sha256={h_recon[:16]}…")

        # negative control: claiming unheld ranges must fail
        try:
            storeB.answer_challenge(0, seed, count, [(half, n_leaves)])
            log("FAIL unheld-range claim did not raise")
            return 1
        except KeyError:
            log("PASS unheld-range claim correctly fails")

        # decode sanity
        decode_and_validate(mbytes)
        print("PASS demo complete: origin kill + slice reconstruction verified")
        return 0
    finally:
        for n in nodes:
            n.stop()


if __name__ == "__main__":
    sys.exit(run())
