#!/usr/bin/env python3
"""check_integral.py — executable verification of the ModelNet VRGDA integral cost
function at locked params (Dec 12 lane, GATE-0 A001).

Locked params (Wolf 2026-12-10):
  p0  = 0.222 ETH/MNST  (target price)
  emission = 5 seats/day
  slope = 0.02/day-deficit -> per-seat sensitivity a = slope/emission = 0.004 = 1/250 per seat
  multiplier floor/cap = 0.1x / 10x

Normative math (units: whole seats, NOT wad — wad is seats * 1e18; ratios identical,
documented here so the wad-scale implementations can be checked against this file):
  target sold T (seats, frozen at tx timestamp) = emission * elapsedDays
  u(x)         = 1 + (x - T)/250           dimensionless multiplier before clamp
  mult(x)      = clamp(u(x), 1/10, 10)
  breakpoints: u = 1/10 at x_lo = T - 225 seats ; u = 10 at x_hi = T + 2250 seats
  cost(q)      = p0 * integral_{x=s0}^{s0+q} mult(x) dx          [ETH -> wei]

Closed form: split [s0, s0+q] at x_lo/x_hi into at most 3 segments:
  below x_lo : len * 1/10
  linear part: len * 1  +  ((xb-T)^2 - (xa-T)^2) / 500     (since integral of (x-T)/250 dx)
  above x_hi : len * 10
This file uses Fraction-exact rational arithmetic throughout — zero implementation
rounding. Solidity/Huff implementations round the final wei cost UP (protocol
favorable); allowable implementation error is a few wei per buy (<= q wei + a few).

Cross-checks:
  (a) closed form == fine-grained trapezoid numerical integration within tolerance
  (b) cost monotonic non-decreasing in q
  (c) integral mean value: cost/q in [min mult, max mult] * p0 over the interval
      (NOT cost <= q*spot(start) — that inequality is false in general for a
      rising curve; the correct property is the mean-value bound)
  (d) full-supply (964 seat) buy cost at various T: printed, sanity-bounded.
"""

from fractions import Fraction
import sys

# --- locked constants (exact rationals) ------------------------------------
P0_WEI = Fraction(222000000000000000)      # 0.222 ETH in wei, exact integer wei
EMISSION = Fraction(5)                     # seats/day (informational here)
A = Fraction(1, 250)                       # per-seat sensitivity 0.004, exact
FLOOR = Fraction(1, 10)                    # 0.1x
CAP = Fraction(10)                         # 10x
SUPPLY_PUBLIC = Fraction(964)              # public seats (incl. seeder carve)

def x_lo(T): return T - Fraction(225)      # u(x) = 1/10 boundary
def x_hi(T): return T + Fraction(2250)     # u(x) = 10   boundary

def u(x, T):
    return Fraction(1) + A * (x - T)

def mult(x, T):
    v = u(x, T)
    if v < FLOOR: return FLOOR
    if v > CAP:   return CAP
    return v

def cost_closed(q, T, s0):
    """Exact integral of mult(x) dx over [s0, s0+q], in seat-units of multiplier.
    Returns (integralMultSeats, costWei) — both exact Fractions."""
    lo, hi = x_lo(T), x_hi(T)
    end = s0 + q
    total = Fraction(0)
    # split points: s0, then x_lo/x_hi if interior, then end
    pts = [s0]
    for b in (lo, hi):
        if s0 < b < end:
            pts.append(b)
    pts.append(end)
    pts = sorted(set(pts))
    for xa, xb in zip(pts, pts[1:]):
        seg = xb - xa
        mid = (xa + xb) / 2
        if mid <= lo:
            total += seg * FLOOR
        elif mid >= hi:
            total += seg * CAP
        else:
            # integral of 1 + (x - T)/250 dx = seg + ((xb-T)^2 - (xa-T)^2)/500
            total += seg + ((xb - T) ** 2 - (xa - T) ** 2) / 500
    return total, total * P0_WEI

def cost_numeric(q, T, s0):
    """Trapezoid numerical integration, float, step count scaled to q.
    Integrates in offset coordinates x = s0 + t, t in [0, q] — absolute-x
    integration loses float precision for dust q at large s0 (cancellation in
    end - s0). Trapezoid is exact for linear pieces except steps straddling the
    two breakpoints; with step << 1 seat the straddle error is far below tolerance."""
    qf, Tf, s0f = float(q), float(T), float(s0)
    n = max(8192, int(qf * 256) + 1)
    dt = qf / n
    def m(x):
        v = 1.0 + 0.004 * (x - Tf)
        if v < 0.1: return 0.1
        if v > 10.0: return 10.0
        return v
    acc = 0.5 * (m(s0f) + m(s0f + qf))
    t = dt
    for _ in range(1, n):
        acc += m(s0f + t)
        t += dt
    return acc * dt * float(P0_WEI)   # wei, float

failures = 0
def report(ok, label):
    global failures
    if not ok: failures += 1
    print(("PASS" if ok else "FAIL") + "  " + label)

# --- scenario matrix ---------------------------------------------------------
Ts = [Fraction(0), Fraction(10), Fraction(100), Fraction(1000)]
def s0_cases(T):
    lo, hi = x_lo(T), x_hi(T)
    return [
        ("s0=0",            Fraction(0)),
        ("s0=50%T",         T / 2),
        ("s0=nearFloor",    lo - Fraction(1, 2)),   # straddles x_lo on small q
        ("s0=nearCap",      hi - Fraction(1, 2)),   # straddles x_hi
        ("s0=deepBelowFloor", lo - Fraction(500)),
        ("s0=deepAboveCap", hi + Fraction(500)),
    ]
Qs = [("dust1e-9", Fraction(1, 10**9)), ("0.5", Fraction(1, 2)),
      ("1", Fraction(1)), ("50", Fraction(50)), ("964", Fraction(964))]

print("== (a) closed form vs numerical integration ==")
for T in Ts:
    for s0name, s0 in s0_cases(T):
        for qname, q in Qs:
            _, cw = cost_closed(q, T, s0)
            nw = cost_numeric(q, T, s0)
            tol = float(cw) * 1e-9 + 1.0   # 1e-9 relative + 1 wei
            diff = abs(float(cw) - nw)
            report(diff <= tol,
                   f"T={T} {s0name} q={qname}: closed={float(cw):.6f}wei num={nw:.6f}wei diff={diff:.3e} tol={tol:.3e}")

print("== (b) monotonicity in q ==")
for T in Ts:
    for s0name, s0 in s0_cases(T):
        prev = Fraction(-1)
        ok = True
        qcur = Fraction(0)
        for step in range(1, 200):
            qcur += Fraction(step, 7)   # irregular increasing increments
            _, cw = cost_closed(qcur, T, s0)
            if cw < prev:
                ok = False
                break
            prev = cw
        report(ok, f"T={T} {s0name}: cost non-decreasing over 199 increasing q")

print("== (c) integral mean value: cost/q within [min,max] price over interval ==")
for T in Ts:
    for s0name, s0 in s0_cases(T):
        for qname, q in Qs:
            integ, cw = cost_closed(q, T, s0)
            # min/max multiplier over [s0, s0+q]: mult is monotone non-decreasing in x
            lo_x, hi_x = s0, s0 + q
            mmin = mult(lo_x, T)
            mmax = mult(hi_x, T)
            mean = integ / q                      # mean multiplier (exact)
            ok = (mmin <= mean <= mmax) and cw == mean * q * P0_WEI
            report(ok, f"T={T} {s0name} q={qname}: meanMult={float(mean):.6f} in "
                       f"[{float(mmin):.4f},{float(mmax):.4f}]")

print("== (d) full-supply buy cost (964 seats from s0=0) at various T ==")
maxcost = CAP * SUPPLY_PUBLIC * P0_WEI
mincost = FLOOR * SUPPLY_PUBLIC * P0_WEI
for T in Ts:
    q = SUPPLY_PUBLIC
    integ, cw = cost_closed(q, T, Fraction(0))
    eth = float(cw) / 1e18
    ok = mincost <= cw <= maxcost
    report(ok, f"T={T}: full-supply cost = {eth:,.4f} ETH "
               f"(bounds [{float(mincost)/1e18:,.2f}, {float(maxcost)/1e18:,.2f}] ETH)")

print()
if failures:
    print(f"OVERALL: FAIL ({failures} failures)")
    sys.exit(1)
print("OVERALL: PASS")
