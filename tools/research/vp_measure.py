#!/usr/bin/env python3
"""Does the 80% rule hold? Counting only -- no strategy, no engine, no P&L.

STANDALONE, like the other two vp_ tools. Imports nothing from `orb/`.

THE CLAIM being tested, from Dalton:

    price opens OUTSIDE the prior session's value area, then trades back
    inside and is ACCEPTED there -> ~80% of the time it will traverse the
    whole value area and reach the OPPOSITE edge.

    python tools/vp_measure.py                    # every variant combination
    python tools/vp_measure.py --detail           # list each setup

WHAT IS AND IS NOT COUNTED. A day produces a setup only when the PREVIOUS
trading day carried a usable profile and today itself is not excluded. Both
constraints are reported, because "43 setups" and "43 setups from 61 candidate
days, 8 excluded" are different claims and only the second one is checkable.

PROFILE WINDOW AND SIGNAL WINDOW ARE SEPARATE CHOICES, and conflating them
was this file's first bug. The value area can be built from the full 23-hour
session -- which is where the volume now is -- while signals are still only
taken during RTH, which is when the rule was written to operate. Tied together,
the full-day variant "accepted" trades at 02:00 and 03:00 in the thinnest hours
of the session: real by the letter of the rule, untradeable in fact.

  profile=rth  signal=rth   Dalton's original, as written
  profile=day  signal=rth   modern volume, classic session
  profile=day  signal=day   the 24-hour reading, overnight signals included

WHY IT SWEEPS RATHER THAN ANSWERING ONCE. "Accepted" has no single definition:
the pit-era rule says two consecutive 30-minute periods inside value, but one
is defensible and three is defensible. The profile window is the same kind of
choice -- Dalton's rule was written for an RTH session that no longer bounds
the market. If the hit rate holds across those choices, it is a property of
the market; if it only appears at one combination, it is a property of the
choice. That distinction is the entire point of measuring before building.

CONFIDENCE. Every rate carries a Wilson 95% interval, because a hit rate from
20 setups and one from 200 are not the same evidence and a bare percentage
hides which you have. If the interval spans 50% to 80%, the honest reading is
"this sample cannot tell", not "close to 80%".
"""
from __future__ import annotations

import argparse
import csv
import math
import os
from collections import defaultdict

import os
import sys

# The repo root is FOUND, not counted: this script sits two folders
# below it, and counting is what breaks when a script is moved.
sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))          # tools/
from _repo import ROOT                                   # noqa: E402
sys.path.insert(0, ROOT)                                 # noqa: E402

HERE = ROOT
DEFAULT_DIR = os.path.join(HERE, "data", "vp")


def wilson(hits: int, n: int, z: float = 1.96):
    """95% interval for a proportion. Wilson rather than the textbook normal
    one, which misbehaves badly at small n and extreme rates -- exactly the
    regime this measurement lives in."""
    if n == 0:
        return 0.0, 0.0, 0.0
    p = hits / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, max(centre - half, 0.0), min(centre + half, 1.0)


def load(directory):
    lv, bars = {}, defaultdict(list)
    with open(os.path.join(directory, "es_levels.csv"), encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            lv[(r["variant"], r["date"])] = r
    with open(os.path.join(directory, "es_bars30.csv"), encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            bars[(r["variant"], r["date"])].append(r)
    for v in bars.values():
        v.sort(key=lambda r: r["time"])
    return lv, bars


def setups(lv, bars, profile, signal, accept_bars, use_thin):
    """Every day that qualifies, and what happened next.

    `profile` is the variant whose value area supplies the levels; `signal` is
    the variant whose bars are watched for the open, the acceptance and the
    traversal. They are usually different questions and need not agree.
    """
    days = sorted({d for (v, d) in lv if v == signal})
    out, skipped = [], defaultdict(int)

    for i in range(1, len(days)):
        today, yday = days[i], days[i - 1]
        if (profile, yday) not in lv or (signal, today) not in lv:
            skipped["no matching profile"] += 1
            continue
        ty, tv = lv[(signal, today)], lv[(profile, yday)]

        # Yesterday supplies the levels, so an unusable yesterday is fatal
        # whatever today looks like.
        for who, row in (("prior", tv), ("today", ty)):
            reasons = row["reason"].split("+") if row["reason"] else []
            if not use_thin:
                reasons = [r for r in reasons if r != "thin"]
            if reasons:
                skipped[f"{who}:{'+'.join(reasons)}"] += 1
                break
        else:
            rows = bars[(signal, today)]
            if len(rows) < accept_bars + 1:
                skipped["no bars"] += 1
                continue
            vah, val = float(tv["vah"]), float(tv["val"])
            if vah <= val:
                skipped["degenerate value area"] += 1
                continue

            op = float(rows[0]["open"])
            side = "above" if op > vah else ("below" if op < val else None)
            if side is None:
                skipped["opened inside value"] += 1
                continue

            # ACCEPTANCE: `accept_bars` consecutive closes back inside value.
            # Scanned from the open, and the first run that qualifies is the
            # one taken -- a later re-entry is a different day's worth of
            # information and the rule speaks about the first.
            run = start = 0
            entry = None
            for j, b in enumerate(rows):
                inside = val <= float(b["close"]) <= vah
                if inside:
                    if run == 0:
                        start = j
                    run += 1
                    if run >= accept_bars:
                        entry = j
                        break
                else:
                    run = 0
            if entry is None:
                skipped["never accepted"] += 1
                continue

            # TARGET: the far edge. Entering from above, price must reach VAL.
            target = val if side == "above" else vah
            after = rows[entry + 1:]
            hit = at = None
            for b in after:
                if (float(b["low"]) <= target if side == "above"
                        else float(b["high"]) >= target):
                    hit, at = True, b["time"]
                    break
            out.append({
                "date": today, "side": side, "open": op, "vah": vah, "val": val,
                "poc": float(tv["poc"]), "target": target,
                "accepted_at": rows[start]["time"], "confirmed_at": rows[entry]["time"],
                "hit": bool(hit), "hit_at": at or "",
                "bars_after": len(after),
            })
    return out, skipped


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="tools/vp_measure.py",
        description="Measure the 80% rule. Counts only — no strategy, no P&L.")
    p.add_argument("--in", dest="src", default=DEFAULT_DIR)
    p.add_argument("--pairs", default="rth:rth,day:rth,day:day",
                   help="PROFILE:SIGNAL combinations. The profile variant "
                        "supplies the value area; the signal variant supplies "
                        "the bars watched for the open, acceptance and "
                        "traversal. `rth` alone means rth:rth.")
    p.add_argument("--accept", default="1,2,3",
                   help="consecutive 30-minute closes inside value that count "
                        "as acceptance. The pit-era rule says 2.")
    p.add_argument("--detail", action="store_true",
                   help="list every setup, not just the rates")
    a = p.parse_args(argv)

    lv, bars = load(a.src)
    print("=" * 74)
    print("  THE 80% RULE — measured, not assumed")
    print("=" * 74)

    pairs = [tuple(x.split(":")) if ":" in x else (x, x)
             for x in a.pairs.split(",")]
    grid = []
    for profile, signal in pairs:
        for accept in [int(x) for x in a.accept.split(",")]:
            for use_thin in (True, False):
                s, sk = setups(lv, bars, profile, signal, accept, use_thin)
                n = len(s)
                hits = sum(x["hit"] for x in s)
                rate, lo, hi = wilson(hits, n)
                grid.append((f"{profile}->{signal}", accept, use_thin, n, hits,
                             rate, lo, hi, s, sk))

    print(f"\n  {'profile->signal':<16}{'accept':>7}{'thin excl':>11}"
          f"{'setups':>8}{'reached':>9}{'rate':>8}{'95% interval':>18}")
    print("  " + "-" * 77)
    for v, acc, ut, n, h, r, lo, hi, _, _ in grid:
        span = f"{lo:.0%} .. {hi:.0%}" if n else "—"
        print(f"  {v:<16}{acc:>7}{('yes' if ut else 'no'):>11}{n:>8}{h:>9}"
              f"{(f'{r:.0%}' if n else '—'):>8}{span:>18}")

    best = max(grid, key=lambda g: g[3])
    v, acc, ut, n, h, r, lo, hi, s, sk = best
    print(f"\n  Largest sample: {v}, acceptance {acc}, "
          f"thin {'excluded' if ut else 'kept'} — {n} setups")
    print("  why the other days did not qualify:")
    for k, c in sorted(sk.items(), key=lambda kv: -kv[1]):
        print(f"    {c:>4}  {k}")

    if a.detail and s:
        print(f"\n  {'date':<12}{'side':>7}{'open':>9}{'VAL':>9}{'VAH':>9}"
              f"{'target':>9}{'in at':>7}{'hit':>6}{'hit at':>8}")
        for x in s:
            print(f"  {x['date']:<12}{x['side']:>7}{x['open']:>9.2f}"
                  f"{x['val']:>9.2f}{x['vah']:>9.2f}{x['target']:>9.2f}"
                  f"{x['confirmed_at']:>7}{('YES' if x['hit'] else 'no'):>6}"
                  f"{x['hit_at']:>8}")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
