#!/usr/bin/env python3
"""ModelNet verification pack — one-command deterministic rebuild + diff gate.

Doctrine (lanes/HUFF_VERIFICATION.md): Etherscan/Sourcify do not verify Huff.
Reproducibility IS the verification: pinned compiler + published source +
recorded bytecode hashes; anyone recompiles and checksums.

Usage (from repo root or pack root):
    python3 verification/build.py              # verify everything, fail loud
    python3 verification/build.py --hnc PATH   # explicit compiler path
    python3 verification/build.py --update-manifest
        # regenerate manifest.json hashes from huff/*.huff + huff/*.bin
        # (explicit, reviewed act — e.g. when SeatStaking lands; the diff
        #  must be eyeballed against huff/README.md before committing)

Checks, per landed contract in verification/manifest.json:
  1. hnc reports exactly the pinned version/rev (1.7.1 rev 2fe1d0c9).
  2. Source sha256 == manifest.
  3. Recorded creation/runtime .bin files hash (sha256 of the hex-text file
     as-is; keccak256 of the decoded bytes) == manifest, and every manifest
     hash also appears in huff/README.md (manifest and README cannot drift
     apart silently).
  4. Fresh `hnc <src> -b -e cancun` output is BYTE-IDENTICAL to the recorded
     creation bytecode.
  5. Recorded runtime template is the exact suffix of the creation code.
     (5 of 6 contracts return MAIN ++ immutable-trailer from their
     constructor, so `hnc -r` refuses them by design; the suffix check is
     the static proof the template is what the constructor deploys, minus
     the trailer. SeatToken has no trailer and is also checked via -r.)
  6. No unmanifested .huff in huff/ (pending Huff prototypes must be
     explicitly listed in manifest.pending with kind="huff-prototype")
     and no manifest entry missing its files — a newly landed contract
     cannot slip in unrecorded.

Exit 0 only if every check passes. All failures are collected and printed.
Stdlib only; keccak256 is vendored in _keccak.py (hashlib.sha3_256 != keccak).
"""
import argparse, hashlib, json, os, shutil, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _keccak import keccak256

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(ROOT, "verification", "manifest.json")
PINNED_VERSION = "hnc 1.7.1 (rev: 2fe1d0c9)"
EVM_TARGET = "cancun"

def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def read_bin(path):
    """Recorded .bin = lowercase hex text, no 0x, no trailing newline."""
    text = open(path, "rb").read()
    stripped = text.strip()
    if stripped.startswith((b"0x", b"0X")):
        stripped = stripped[2:]
    return text, bytes.fromhex(stripped.decode())

def find_hnc(explicit):
    for cand in [explicit, os.environ.get("HNC"), shutil.which("hnc"),
                 os.path.expanduser("~/.local/bin/hnc")]:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None

def compile_hnc(hnc, src, flag):
    r = subprocess.run([hnc, src, flag, "-e", EVM_TARGET],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"hnc {flag} {src} failed: {r.stderr.strip()[:300]}")
    out = r.stdout.strip()
    if out.startswith(("0x", "0X")):
        out = out[2:]
    return bytes.fromhex(out)

def entry_hashes(name):
    src = os.path.join(ROOT, "huff", f"{name}.huff")
    out = {"source_sha256": sha256_hex(open(src, "rb").read())}
    for kind in ("creation", "runtime"):
        raw, decoded = read_bin(os.path.join(ROOT, "huff", f"{name}.{kind}.bin"))
        out[kind] = {"bytes": len(decoded), "sha256_hexfile": sha256_hex(raw),
                     "keccak256": "0x" + keccak256(decoded).hex()}
    return out

def update_manifest():
    man = json.load(open(MANIFEST))
    known = {c["name"]: c for c in man["contracts"]}
    known_protos = {p["name"] for p in man.get("pending", [])
                    if p.get("kind") == "huff-prototype"}
    on_disk = sorted(f[:-5] for f in os.listdir(os.path.join(ROOT, "huff"))
                     if f.endswith(".huff"))
    new = [n for n in on_disk if n not in known and n not in known_protos]
    if new:
        print(f"REFUSING: unmanifested contract(s) {new}. Add a stub entry "
              f"(deploy_name, nonce_index, trailer_bytes, ctor_args) to "
              f"manifest.json first — metadata is a reviewed decision, "
              f"not something this script guesses.", file=sys.stderr)
        return 2
    for c in man["contracts"]:
        # preserve reviewed trailer metadata: entry_hashes() replaces the
        # runtime dict wholesale and would zero it (bug found 2026-12-13
        # regenerating for SeatStaking — gate then wrongly demanded hnc -r).
        trailer = c.pop("trailer_bytes",
                        c.get("runtime", {}).get("trailer_bytes", 0))
        c.update(entry_hashes(c["name"]))
        c["runtime"]["trailer_bytes"] = trailer
        c["runtime"]["deployed_bytes"] = c["runtime"]["bytes"] + c["runtime"]["trailer_bytes"]
    man["pending"] = [p for p in man.get("pending", []) if p["name"] not in known]
    json.dump(man, open(MANIFEST, "w"), indent=2)
    open(MANIFEST, "a").write("\n")
    print(f"manifest.json regenerated for {len(man['contracts'])} contracts. "
          f"REVIEW the git diff and cross-check huff/README.md before committing.")
    return 0

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--hnc", help="path to pinned hnc binary")
    ap.add_argument("--update-manifest", action="store_true")
    args = ap.parse_args()
    if args.update_manifest:
        return update_manifest()

    failures, notes = [], []
    def fail(msg): failures.append(msg); print(f"FAIL  {msg}")
    def ok(msg): print(f"ok    {msg}")

    man = json.load(open(MANIFEST))
    hnc = find_hnc(args.hnc)
    if not hnc:
        fail("hnc not found (PATH, $HNC, ~/.local/bin/hnc). "
             "Install the pinned compiler: huff/setup-toolchain.sh")
        print(f"\n{len(failures)} FAILURE(S)"); return 1
    ver = subprocess.run([hnc, "--version"], capture_output=True, text=True).stdout.strip()
    if ver != PINNED_VERSION:
        fail(f"compiler pin mismatch: got {ver!r}, want {PINNED_VERSION!r} ({hnc})")
    else:
        ok(f"compiler pin: {ver}  ({hnc})")
    bin_sha = sha256_hex(open(hnc, "rb").read())
    if bin_sha != man["compiler"]["binary_sha256_linux_x86_64"]:
        notes.append(f"hnc binary sha256 {bin_sha} != pinned linux-x86_64 "
                     f"{man['compiler']['binary_sha256_linux_x86_64']} "
                     f"(expected on other platforms; version/rev above is the gate)")

    huff_dir = os.path.join(ROOT, "huff")
    on_disk = sorted(f[:-5] for f in os.listdir(huff_dir) if f.endswith(".huff"))
    manifested = sorted(c["name"] for c in man["contracts"])
    pending_huff = sorted(p["name"] for p in man.get("pending", [])
                          if p.get("kind") == "huff-prototype")
    if on_disk != sorted(manifested + pending_huff):
        fail(f"huff/*.huff {on_disk} != manifest contracts {manifested} "
             f"+ pending prototypes {pending_huff} — "
             f"landed-but-unrecorded or recorded-but-missing contract")
    readme_path = os.path.join(huff_dir, "README.md")
    readme = open(readme_path).read() if os.path.exists(readme_path) else ""
    if not readme:
        fail("huff/README.md missing — manifest hashes must cross-check against it")

    for c in sorted(man["contracts"], key=lambda c: c["nonce_index"]):
        name = c["name"]
        try:
            actual = entry_hashes(name)
        except Exception as e:
            fail(f"{name}: cannot read source/bins: {e}"); continue
        for field in ("source_sha256",):
            if actual[field] != c[field]:
                fail(f"{name}: {field} {actual[field]} != manifest {c[field]}")
        for kind in ("creation", "runtime"):
            for field in ("bytes", "sha256_hexfile", "keccak256"):
                if actual[kind][field] != c[kind][field]:
                    fail(f"{name}: {kind}.{field} {actual[kind][field]} "
                         f"!= manifest {c[kind][field]}")
            for field in ("sha256_hexfile", "keccak256"):
                h = c[kind][field].removeprefix("0x")
                if readme and h not in readme:
                    fail(f"{name}: {kind}.{field} {h} not found in huff/README.md "
                         f"(manifest/README drift)")
        if readme and c["source_sha256"] not in readme:
            fail(f"{name}: source_sha256 not found in huff/README.md")
        # Fresh compile, byte-identical diff.
        _, recorded_creation = read_bin(os.path.join(huff_dir, f"{name}.creation.bin"))
        _, recorded_runtime = read_bin(os.path.join(huff_dir, f"{name}.runtime.bin"))
        try:
            fresh = compile_hnc(hnc, os.path.join(huff_dir, f"{name}.huff"), "-b")
        except Exception as e:
            fail(f"{name}: {e}"); continue
        if fresh != recorded_creation:
            i = next((i for i in range(min(len(fresh), len(recorded_creation)))
                      if fresh[i] != recorded_creation[i]), min(len(fresh), len(recorded_creation)))
            fail(f"{name}: recompiled creation ({len(fresh)}B) != recorded "
                 f"({len(recorded_creation)}B), first diff at byte {i}")
        elif not recorded_creation.endswith(recorded_runtime):
            fail(f"{name}: runtime template is not the exact suffix of creation code")
        elif c["runtime"]["trailer_bytes"] == 0:
            try:
                fresh_rt = compile_hnc(hnc, os.path.join(huff_dir, f"{name}.huff"), "-r")
                if fresh_rt != recorded_runtime:
                    fail(f"{name}: hnc -r runtime != recorded runtime template")
                else:
                    ok(f"{name}: creation+runtime byte-identical "
                       f"({len(fresh)}B / {len(recorded_runtime)}B deployed)")
            except Exception as e:
                fail(f"{name}: {e}")
        else:
            ok(f"{name}: creation byte-identical ({len(fresh)}B); runtime template "
               f"{len(recorded_runtime)}B is exact creation suffix; deployed = "
               f"template + {c['runtime']['trailer_bytes']}B trailer = "
               f"{c['runtime']['deployed_bytes']}B")

    for p in man.get("pending", []):
        print(f"note  PENDING (not yet landed, not verified): {p['name']} — {p['note']}")
    for n in notes:
        print(f"note  {n}")
    if failures:
        print(f"\n{len(failures)} FAILURE(S) — reproducibility gate RED")
        return 1
    print(f"\nPASS: {len(man['contracts'])} contracts reproduce byte-identical "
          f"under {PINNED_VERSION}, -e {EVM_TARGET}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
