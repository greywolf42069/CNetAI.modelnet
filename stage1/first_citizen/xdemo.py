#!/usr/bin/env python3
"""Cross-machine kill-the-origin demo (Lane 2 prep, 2026-12-16).

Scaled artifact: 4 MiB deterministic bytes = 16 leaves of 256 KiB.
Roles (each a separate process invocation, state only in DiskSliceStore):
  origin   <datadir> <bundle_out>   create artifact, persist ALL leaves,
                                    export full bundle, print sha256
  hold     <datadir> <bundle> <s> <e>  import leaves [s,e) verify-before-store
  export   <datadir> <aid> <bundle_out> export held leaves+proofs+hashes
  import   <datadir> <bundle>       import bundle leaves verify-before-store
  status   <datadir>                fresh-process load report + held ranges
                                    (this IS the persistence-restart check)
  reconstruct <datadir> <aid> <out> join leaves, print sha256

Transport honesty: bundles move between machines by operator courier
(scp) in this prep. That is NOT libp2p/NAT traversal (Lane 3). What is
proven here: manifest identity, verify-before-store on import, split
custody across two real machines, origin deletion, restart re-verify
on both holders, byte-identical reconstruction on the non-origin
machine. Integrity never depends on the courier: a tampered bundle
fails proof verification on import.
"""
import base64
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from protocol import merkle
from protocol.diskstore import DiskSliceStore
from protocol.manifest import build_manifest, encode_manifest, artifact_id

SIZE = 4 * 1024 * 1024
LEAF = merkle.LEAF_SIZE


def artifact_bytes():
    out, ctr = bytearray(), 0
    while len(out) < SIZE:
        out += hashlib.sha256(f"modelnet-xdemo-{ctr}".encode()).digest()
        ctr += 1
    return bytes(out[:SIZE])


def b64(b):
    return base64.b64encode(b).decode()


def unb64(s):
    return base64.b64decode(s)


def export_bundle(store, aid, path):
    st = store.store(aid)
    m = store.manifest(aid)
    hashes = [st.leaf_hashes[0][i] for i in range(m["files"][0]["leafCount"])]
    bundle = {
        "artifactId": aid,
        "manifest": b64(store.manifest_bytes(aid)),
        "leafHashes": [b64(h) for h in hashes],
        "leaves": {str(i): b64(leaf) for i, leaf in sorted(st.leaves[0].items())},
    }
    with open(path, "w") as fh:
        json.dump(bundle, fh)
    print(f"exported {len(bundle['leaves'])} leaves -> {path} "
          f"({os.path.getsize(path)} bytes)")
    return bundle


def import_bundle(datadir, bundle_path, start=None, end=None):
    with open(bundle_path) as fh:
        bundle = json.load(fh)
    store = DiskSliceStore(datadir)
    aid = store.add_manifest(unb64(bundle["manifest"]))
    assert aid == bundle["artifactId"], "manifest/id mismatch"
    st = store.store(aid)
    hashes = [unb64(h) for h in bundle["leafHashes"]]
    assert st.store_leaf_hashes(0, hashes), "hash list root mismatch (fail-closed)"
    n = 0
    for idx_s, leaf_b64 in sorted(bundle["leaves"].items(), key=lambda kv: int(kv[0])):
        idx = int(idx_s)
        if start is not None and not (start <= idx < end):
            continue
        proof = merkle.generate_proof(hashes, idx)
        assert st.store_leaf(0, idx, unb64(leaf_b64), proof), \
            f"leaf {idx} failed verify-before-store"
        n += 1
    print(f"imported {n} leaves (all proof-verified) aid={aid} "
          f"held={st.held_ranges(0)}")
    return store, aid


def main(argv):
    cmd = argv[1]
    if cmd == "origin":
        datadir, bundle_out = argv[2], argv[3]
        data = artifact_bytes()
        leaves = [data[i:i + LEAF] for i in range(0, len(data), LEAF)]
        m = build_manifest([{"path": "xdemo.bin", "size": len(data),
                             "leafCount": len(leaves),
                             "merkleRoot": merkle.root_from_leaves(leaves)}],
                           metadata="xdemo scaled artifact 4MiB, Lane2 prep",
                           created_at=1766000000)
        mbytes = encode_manifest(m)
        store = DiskSliceStore(datadir)
        aid = store.add_manifest(mbytes)
        st = store.store(aid)
        hashes = [merkle.leaf_hash(l) for l in leaves]
        assert st.store_leaf_hashes(0, hashes)
        for i, leaf in enumerate(leaves):
            assert st.store_leaf(0, i, leaf, merkle.generate_proof(hashes, i))
        print(f"origin aid={aid} leaves={len(leaves)} "
              f"sha256={hashlib.sha256(data).hexdigest()}")
        export_bundle(store, aid, bundle_out)
    elif cmd == "hold":
        import_bundle(argv[2], argv[3], int(argv[4]), int(argv[5]))
    elif cmd == "import":
        import_bundle(argv[2], argv[3])
    elif cmd == "export":
        store = DiskSliceStore(argv[2])
        print(f"restart load_report={store.load_report}")
        export_bundle(store, argv[3], argv[4])
    elif cmd == "status":
        store = DiskSliceStore(argv[2])
        print(f"restart load_report={store.load_report}")
        for aid in store.artifact_ids():
            print(f"aid={aid} held={store.store(aid).held_ranges(0)}")
    elif cmd == "reconstruct":
        store = DiskSliceStore(argv[2])
        print(f"restart load_report={store.load_report}")
        aid, out = argv[3], argv[4]
        st = store.store(aid)
        m = store.manifest(aid)
        n = m["files"][0]["leafCount"]
        assert len(st.leaves[0]) == n, f"missing leaves: {len(st.leaves[0])}/{n}"
        data = b"".join(st.leaves[0][i] for i in range(n))
        assert len(data) == m["files"][0]["size"]
        with open(out, "wb") as fh:
            fh.write(data)
        print(f"reconstructed {len(data)} bytes sha256="
              f"{hashlib.sha256(data).hexdigest()} -> {out}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
