#!/usr/bin/env python3
"""Does the prior day's value area separate ORB winners from losers?

STANDALONE. Reads a backtest's trades CSV and a profile levels CSV, joins them,
and reports how the trades split by market-profile context. It changes nothing,
trades nothing and builds nothing -- the point is to find out whether a filter
is worth wiring into an engine BEFORE writing the engine.

    python tools/vp_orb_filter.py --trades <trades.csv> --levels <levels.csv>

THE MECHANISM BEING TESTED. An opening-range breakout dies when it runs into
prices the market has already accepted: resting two-sided interest absorbs it.
The value area is exactly the map of accepted price. So the question is not
"was the breakout strong" but "what is sitting between the entry and the
target".

  side           is the breakout heading INTO prior value, or AWAY from it?
  blockers       how many of VAL / POC / VAH lie between entry and target
  range_pos      where the opening range sits relative to prior value
  width_ratio    opening-range width as a fraction of prior value-area width
  day_type       was the prior day balanced (narrow value) or trending (wide)

READ IT ON total_r AND R/TRADE, NOT WIN RATE. At R:R 4.5 the breakeven win rate
is 18%. A filter that lifts the win rate by cutting trade count can easily lose
money. A bucket only matters if R per trade differs AND enough trades sit in it.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import statistics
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


def load_levels(path, variant):
    out = {}
    with open(path, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if r["variant"] != variant:
                continue
            out[dt.date.fromisoformat(r["date"])] = {
                "poc": float(r["poc"]), "vah": float(r["vah"]),
                "val": float(r["val"]), "lo": float(r["price_low"]),
                "hi": float(r["price_high"]), "reason": r["reason"],
            }
    return out


def prior_day(levels, day):
    """The last profiled day strictly before `day`, skipping flagged ones.

    Skipping matters: a roll day's levels are on the wrong contract and a thin
    day's are barely a profile. Using them would put noise into the very
    feature being tested.
    """
    for d in sorted((x for x in levels if x < day), reverse=True):
        if not levels[d]["reason"]:
            return d, levels[d]
    return None, None


def bucket_report(title, note, rows, keyfn, order=None, split=None):
    """One feature, its buckets, and whether each survives a split in time.

    The H1/H2 columns are the whole point. Five features with four buckets
    each is twenty comparisons on one sample, and the best of twenty looks
    good whether or not anything is there -- which is exactly how the 80%
    rule's best variant passed a significance test it did not deserve. A
    bucket that pays in BOTH halves is a different claim from one that pays
    once.
    """
    groups = defaultdict(list)
    for r in rows:
        k = keyfn(r)
        if k is not None:
            groups[k].append(r)
    if len(groups) < 2:
        return
    print(f"\n  {title}")
    print(f"    {note}")
    print(f"    {'bucket':<26}{'n':>5}{'win%':>7}{'R/trade':>9}"
          f"{'total R':>9}{'H1 R/t':>9}{'H2 R/t':>9}  both?")
    keys = order or sorted(groups)
    for k in keys:
        g = groups.get(k)
        if not g:
            continue
        n = len(g)
        wins = sum(1 for x in g if x["r"] > 0)
        tr = sum(x["r"] for x in g)
        h1 = [x for x in g if x["date"] < split]
        h2 = [x for x in g if x["date"] >= split]
        a1 = (sum(x["r"] for x in h1) / len(h1)) if h1 else None
        a2 = (sum(x["r"] for x in h2) / len(h2)) if h2 else None
        both = "YES" if (a1 is not None and a2 is not None
                         and a1 > 0 and a2 > 0) else ""
        fa = f"{a1:+.3f}" if a1 is not None else "—"
        fb = f"{a2:+.3f}" if a2 is not None else "—"
        print(f"    {str(k):<26}{n:>5}{wins / n:>7.0%}{tr / n:>+9.3f}"
              f"{tr:>+9.1f}{fa:>9}{fb:>9}  {both}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="tools/vp_orb_filter.py",
        description="Split ORB trades by prior-day value-area context.")
    p.add_argument("--trades", required=True)
    p.add_argument("--levels", required=True)
    p.add_argument("--variant", default="day",
                   help="which profile window supplies the levels. `day` (the "
                        "full CME session) is the right one for an Asia-session "
                        "ORB, which opens that session.")
    p.add_argument("--session-open-hour", type=int, default=18,
                   help="hour (exchange time) the trading day rolls over. 18 = "
                        "the CME open, matching the ORB config.")
    a = p.parse_args(argv)

    levels = load_levels(a.levels, a.variant)
    rows, unmatched = [], 0
    with open(a.trades, encoding="utf-8") as fh:
        for t in csv.DictReader(fh):
            ent = dt.datetime.fromisoformat(t["entry_time"])
            day = ent.date() + dt.timedelta(days=1) \
                if ent.hour >= a.session_open_hour else ent.date()
            pd_, lv = prior_day(levels, day)
            if lv is None:
                unmatched += 1
                continue
            is_buy = t["direction"] == "BUY"
            entry = float(t["entry_price"]); tp = float(t["tp"])
            rh, rl = float(t["range_high"]), float(t["range_low"])
            rows.append({
                "date": day, "prior": pd_, "buy": is_buy,
                "r": float(t["r_multiple"]), "net": float(t["net_profit"]),
                "entry": entry, "tp": tp, "rh": rh, "rl": rl, **lv,
            })
    print("=" * 74)
    print("  ORB TRADES SPLIT BY PRIOR-DAY VALUE AREA")
    print("=" * 74)
    n = len(rows)
    if not n:
        print("  No trades matched a usable prior-day profile.")
        return 1
    tr = sum(r["r"] for r in rows)
    print(f"  trades matched      {n}" + (f"   ({unmatched} unmatched)" if unmatched else ""))
    print(f"  baseline            {sum(1 for r in rows if r['r']>0)/n:.0%} win, "
          f"{tr/n:+.3f} R/trade, {tr:+.1f} R total")
    dates = sorted(r["date"] for r in rows)
    split = dates[len(dates) // 2]
    print(f"  split at            {split}  "
          f"(H1 {dates[0]} .. , H2 .. {dates[-1]})")
    print("  every bucket is measured against that baseline, and only a bucket")
    print("  positive in BOTH halves is worth a second look")

    def side(r):
        """Is the trade running AWAY from accepted value, or INTO it?"""
        if r["buy"]:
            return "away (above VAH)" if r["entry"] >= r["vah"] else (
                "into (below VAL)" if r["entry"] <= r["val"] else "inside value")
        return "away (below VAL)" if r["entry"] <= r["val"] else (
            "into (above VAH)" if r["entry"] >= r["vah"] else "inside value")

    def blockers(r):
        lo, hi = (r["entry"], r["tp"]) if r["buy"] else (r["tp"], r["entry"])
        return sum(1 for x in (r["val"], r["poc"], r["vah"]) if lo < x < hi)

    def range_pos(r):
        mid = (r["rh"] + r["rl"]) / 2
        if mid > r["vah"]:
            return "range above value"
        if mid < r["val"]:
            return "range below value"
        return "range inside value"

    def width_ratio(r):
        w = r["vah"] - r["val"]
        if w <= 0:
            return None
        x = (r["rh"] - r["rl"]) / w
        return "range < 25% of VA" if x < .25 else (
            "range 25-50%" if x < .5 else (
                "range 50-100%" if x < 1 else "range > VA width"))

    def day_type(r):
        span = r["hi"] - r["lo"]
        if span <= 0:
            return None
        x = (r["vah"] - r["val"]) / span
        return "prior BALANCED (VA<35%)" if x < .35 else (
            "prior mixed (35-50%)" if x < .5 else "prior TRENDING (VA>50%)")

    bucket_report("1. Direction relative to value",
                  "away = clear air ahead; into = must cross accepted price",
                  rows, side,
                  ["away (above VAH)", "away (below VAL)", "inside value",
                   "into (below VAL)", "into (above VAH)"], split)
    bucket_report("2. Levels between entry and target",
                  "each one is a shelf of resting interest the trade must clear",
                  rows, blockers, None, split)
    bucket_report("3. Where the opening range sat",
                  "a range built outside value is already in thin territory",
                  rows, range_pos,
                  ["range above value", "range inside value",
                   "range below value"], split)
    bucket_report("4. Opening range width vs prior value width",
                  "compression measured against ACCEPTED range, not raw points",
                  rows, width_ratio,
                  ["range < 25% of VA", "range 25-50%", "range 50-100%",
                   "range > VA width"], split)
    bucket_report("5. Prior day type",
                  "balance suggests the next break fades; trend suggests it runs",
                  rows, day_type,
                  ["prior BALANCED (VA<35%)", "prior mixed (35-50%)",
                   "prior TRENDING (VA>50%)"], split)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
