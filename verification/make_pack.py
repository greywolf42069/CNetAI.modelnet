#!/usr/bin/env python3
"""Assemble the ModelNet verification publication pack.

    python3 verification/make_pack.py [--out verification/dist]

Produces <out>/modelnet-verification-pack/ + a deterministic
modelnet-verification-pack.tar.gz (sorted entries, zeroed mtimes/owners,
gzip mtime 0) and prints the tarball sha256. The pack is self-contained:
an independent verifier needs only the pack, python3, curl, tar, and
network access to the pinned hnc release asset. It contains NO secrets,
no keys, no private-repo material beyond the contracts being verified.

Refuses to pack if verification/build.py is RED (never publish a pack
whose own gate fails) or if a required file is missing.
"""
import argparse, gzip, hashlib, io, os, shutil, subprocess, sys, tarfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HUFF_FILES = ["README.md", "TOOLCHAIN.md", "setup-toolchain.sh"]  # + *.huff/*.bin
VERIF_FILES = ["README.md", "build.py", "_keccak.py", "manifest.json",
               "render_canonical.py", "CANONICAL.template.md", "CI_GATE.md",
               "make_pack.py"]  # + REHEARSAL.md when present
DEPLOY_FILES = ["addresses.py", "deploy.py"]

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=os.path.join(ROOT, "verification", "dist"))
    ap.add_argument("--skip-gate", action="store_true",
                    help="pack even if build.py is RED (never for publication)")
    args = ap.parse_args()

    if not args.skip_gate:
        r = subprocess.run([sys.executable, os.path.join(ROOT, "verification", "build.py")])
        if r.returncode != 0:
            print("REFUSING to pack: reproducibility gate is RED", file=sys.stderr)
            return 1

    pack = os.path.join(args.out, "modelnet-verification-pack")
    if os.path.exists(pack):
        shutil.rmtree(pack)
    copied = []
    def copy(rel):
        src = os.path.join(ROOT, rel)
        if not os.path.isfile(src):
            print(f"REFUSING to pack: missing {rel}", file=sys.stderr); sys.exit(1)
        dst = os.path.join(pack, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst); copied.append(rel)

    for f in sorted(os.listdir(os.path.join(ROOT, "huff"))):
        if f.endswith((".huff", ".bin")):
            copy(os.path.join("huff", f))
    for f in HUFF_FILES: copy(os.path.join("huff", f))
    for f in VERIF_FILES: copy(os.path.join("verification", f))
    if os.path.isfile(os.path.join(ROOT, "verification", "REHEARSAL.md")):
        copy("verification/REHEARSAL.md")
    for f in DEPLOY_FILES: copy(os.path.join("deploy", f))

    # Rendered placeholder CANONICAL.md at pack root (real deployer is
    # filled at freeze; see template header).
    r = subprocess.run([sys.executable,
                        os.path.join(ROOT, "verification", "render_canonical.py"),
                        "--out", os.path.join(pack, "CANONICAL.md")],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr, file=sys.stderr); return 1
    copied.append("CANONICAL.md (rendered placeholder)")

    # Contents manifest with per-file sha256 (the tarball hash anchors all).
    lines = []
    for rel in sorted(c for c in copied if " " not in c) + ["CANONICAL.md"]:
        data = open(os.path.join(pack, rel), "rb").read()
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {rel}")
    open(os.path.join(pack, "PACK_CONTENTS.sha256"), "w").write("\n".join(lines) + "\n")

    tar_path = os.path.join(args.out, "modelnet-verification-pack.tar.gz")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for dirpath, dirnames, filenames in os.walk(pack):
            dirnames.sort()
            for fn in sorted(filenames):
                full = os.path.join(dirpath, fn)
                arc = os.path.relpath(full, args.out)
                info = tf.gettarinfo(full, arc)
                info.mtime, info.uid, info.gid, info.uname, info.gname = 0, 0, 0, "", ""
                with open(full, "rb") as fh:
                    tf.addfile(info, fh)
    with open(tar_path, "wb") as fh:
        fh.write(gzip.compress(buf.getvalue(), mtime=0))
    digest = hashlib.sha256(open(tar_path, "rb").read()).hexdigest()
    print(f"pack dir : {pack} ({len(lines) + 1} files)")
    print(f"tarball  : {tar_path} ({os.path.getsize(tar_path)} bytes)")
    print(f"sha256   : {digest}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
