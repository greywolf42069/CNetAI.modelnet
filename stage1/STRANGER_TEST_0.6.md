# Stranger test — protocol 0.6 lane B (2026-12-17)

Method: fresh `git clone` of this repo to `/tmp`, then follow **only**
`stage1/README.md` and `stage1/protocol/README.md` (plus the root README
honest-scope bullet a stranger lands on first) to run the demo and the
Python tests. Record every friction verbatim, fix README gaps, re-run
from a second fresh clone. Environment: Python 3.12.3, no Go toolchain
on this box. Clone source was the local repo (same HEAD as origin at
test start), not a network fetch.

## First run — HEAD `4287e4a`, before fixes

What worked, first try, exactly as documented:

```
$ cd stage1 && python3 demo.py
artifact: 3145728 bytes, 12 leaves of 262144
node B fetched leaves 0..5 (6 verified & stored)
node C fetched leaves 6..11 (6 verified & stored)
PASS possession challenge on B slice (3 sampled leaves)
origin A KILLED
PASS artifact reconstructed byte-identical sha256=4d7bf9b57c9e54b7…
PASS unheld-range claim correctly fails
PASS demo complete: origin kill + slice reconstruction verified
```
~2 s. `./demo.sh` identical. `python3 stage1/demo.py` from repo root
also works. Tests:

```
$ python3 -m unittest discover -s protocol/tests -v
Ran 183 tests in 21.481s
OK
```

Zero dependencies is real: nothing to install, nothing fetched.

## Friction found (verbatim where it matters)

1. **Test counts stale and self-contradictory.** Root README: "22 tests
   pass." `stage1/README.md`: "58 tests". Reality: 183. A stranger
   cannot tell which number to expect, so a green run still looks
   wrong.
2. **Version stale.** Root + stage1 + protocol READMEs all say "v0.1
   prototype shipped", but `stage1/CHANGELOG.md` says v0.3 (2026-12-16)
   with census, epoch, diskstore, go node, first citizen. The READMEs
   undersell and misdescribe the tree.
3. **Manifest CLI example fails verbatim.** The protocol README run
   block ends with `create out.mf somefile.bin`, but no such file
   exists in a fresh clone:
   ```
   $ python3 -m protocol.manifest create out.mf somefile.bin
   FileNotFoundError: [Errno 2] No such file or directory: 'somefile.bin'
   ```
   (raw traceback, exit 1). `--help` is also unhandled:
   `error: unknown command '--help'`, exit 1.
4. **Spec location wrong.** Protocol README: "spec held in the private
   repo; this package is the public-safe implementation" — but
   `stage1/SPEC.md` is right there in the public tree.
5. **Architecture list incomplete.** `protocol/census.py` and
   `protocol/epoch.py` exist and are tested but appear nowhere in the
   protocol README; `node-go/` and `first_citizen/` are unmentioned in
   `stage1/README.md`. A stranger has no map to a third of the tree.
6. **Contracts location wrong.** Protocol README: "Stage0 contracts
   live in a separate repo tree" — they are in `huff/` and `ref/` of
   this repo.
7. **No Python version floor stated.** "Python 3" only. (This run:
   3.12.3. Floor untested — docs now say "developed and tested on
   Python 3.12" rather than inventing a minimum.)
8. **Counts rot fast.** Between the first run and the re-run, a
   concurrent lane landed 16 more tests (183 → 199) and suite time
   went 21 s → 55 s. Any hard-coded count/runtime in a README is a
   future stranger-test failure; treat them as dated claims and
   re-verify at each gate.
9. Minor: test command only works from `stage1/` (from repo root:
   `ImportError: Start directory is not importable: 'protocol/tests'`).
   The protocol README does say `cd stage1`, so this is documented —
   but the stage1 README originally gave the demo with no `cd` and no
   test command at all.

Not friction: demo output is self-explaining, PASS lines are
unambiguous, artifactId is deterministic across runs
(`667225db…`), negative control included.

## Fixes applied (commit `6dcd352` + count refresh)

- `stage1/README.md`: v0.3 status, provider-risk pointer, census/epoch/
  diskstore/node-go/first_citizen mapped, explicit Run section with
  `cd stage1`, test count + runtime, honest-limits updated (census/
  epoch are prototypes, rewards still not live).
- `stage1/protocol/README.md`: v0.3 title, provider-risk pointer, spec
  link fixed, architecture completed, contracts location fixed,
  manifest example now creates `somefile.bin` first.
- Root `README.md`: v0.3, test count, provider-risk pointer in the
  slice-serving bullet.
- New `stage1/PROVIDER_RISK.md` + frontend `DOCS/PROVIDER-RISK.TXT`
  (see below). No code changed; the `--help` gap is a code nicety left
  for a code lane, noted here.

## Re-run — fresh clone at `6dcd352`, README verbatim

```
$ git clone … && cd stage1
$ python3 demo.py        → PASS demo complete (identical output)
$ ./demo.sh              → OK
$ head -c 1000000 /dev/urandom > somefile.bin
$ python3 -m protocol.manifest create out.mf somefile.bin
artifactId: 50e00f7407d3015a4b42efe3c31272a3f4104da923ff22e8f473036bccae5814
written: out.mf (131 bytes)
$ python3 -m protocol.manifest verify out.mf
OK artifactId=50e00f7407d3015a4b42efe3c31272a3f4104da923ff22e8f473036bccae5814
$ python3 -m protocol.manifest info out.mf   → version/files/root listed
$ python3 -m unittest discover -s protocol/tests
Ran 199 tests in 55.439s
OK
```

Every documented command now works copy-pasted. Counts in the READMEs
were refreshed 183 → 199 / ~1 min after this run (friction #8).

## Frontend visibility check

`DOCS/PROVIDER-RISK.TXT` added to `frontend/files-content.js` (house
pattern: one entry per line, `date` + `text`), bundle regenerated with
`frontend/bundle.py` (`modelnet95.html` diff: +1 line). Verified in
Chromium: file opens in Notepad, 6,886 chars, no page errors;
`frontend/files-test.py` 18 PASS, file count 839 → 840. The suite then
hits a mobile tap timeout (manifesto window intercepts pointer events)
that reproduces **identically on pristine HEAD** — pre-existing, not a
regression from this change; left for the frontend lane.

## Limits of this test

- Clone was from the local repo, not GitHub; network clone, Windows,
  and older Pythons untested.
- Go tests (53 per CHANGELOG) not run: no Go toolchain on this box,
  and the READMEs in scope don't document them.
- Registry read path (Sepolia `eth_getLogs`) not exercised; it is not
  in the README run block and fails soft offline by design.
- One stranger, one machine, same day. The count-rot friction (#8)
  means this note's numbers expire; re-run at the 0.6 gate.
