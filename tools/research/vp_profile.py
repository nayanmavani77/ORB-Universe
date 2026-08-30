#!/usr/bin/env python3
"""Build daily volume profiles (POC / VAH / VAL) from Databento trade data.

STANDALONE, like `vp_download.py`. Imports nothing from `orb/`, and nothing in
`orb/` imports it. It reads .dbn.zst files and writes one small CSV. Deleting
these two files removes every trace of the volume-profile work.

    python tools/vp_profile.py --peek        # what is actually in the file
    python tools/vp_profile.py               # build the profiles

WHAT COMES OUT. TWO files, from ONE pass over the trades.

`es_bars30.csv` is the intraday path -- 30-minute bars across the whole CME
session, tagged with the trading day they belong to. The levels file is a daily
SUMMARY, and the 80% rule asks intraday questions: where did today open, was
price accepted back inside value for two consecutive periods, and when did it
reach the far edge. None of that is answerable from a daily row. Emitting the
bars in the same pass is what stops the measurement from having to re-read
121 million trades to find out.

`es_levels.csv` is one row per trading day per profile variant:

    date, variant, contract, poc, vah, val, volume, trades,
    price_low, price_high, is_roll_day, skipped, skip_reason

Everything downstream reads that CSV and never touches a tick again -- ~9 GB
of trades collapses to a few hundred rows.

THE VALUE AREA. Standard construction: start at the POC (the highest-volume
price), then repeatedly compare the two rows above the current band against the
two rows below, take whichever pair holds more volume, and extend that side.
Stop once the band holds `--value-pct` of the day's volume. That is the same
walk every Market Profile platform does, and it is why VAH and VAL are rarely
symmetric about the POC.

TWO REASONS A DAY CANNOT PRODUCE A SIGNAL, and they are not the same thing.

`no_signal` means "take no trade on this day". The day's own PROFILE is still
written and still valid as tomorrow's reference -- only its comparison against
YESTERDAY is untrustworthy. Nothing is ever silently dropped: every excluded day
is in the CSV with its reason, so a sample size reads "N days, M excluded".

  rolled      -- the contract changed since the previous trading day. The 80%
                 rule compares today's open against yesterday's value area, and
                 across a roll those sit on different contracts: 54-68 points of
                 ES calendar spread that never traded. Left in, every roll would
                 look like the most emphatic "opened outside value" in the
                 sample, four times a year.

  thin        -- the day's volume is far below its own trailing median, so the
                 profile is not representative of where the market traded.
                 Two causes, one test. Databento's `.v` roll ranks by the
                 PREVIOUS day's volume, so it LAGS the real crossover: in March
                 2026 leadership moved to ESM6 on the 16th and `.v.0` kept
                 serving ESH6 until the 18th -- and on the 17th that was 18% of
                 ES volume. A holiday or a truncated first/last file day fails
                 the same test for the same reason, and deserves the same flag.

Both are FLAGS, not deletions. Which ones to honour is the measurement's
decision, and running it both ways is how you find out whether they mattered.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import glob
import itertools
import os
import sys
from collections import Counter, defaultdict

import os
import sys

# The repo root is FOUND, not counted: this script sits two folders
# below it, and counting is what breaks when a script is moved.
sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))          # tools/
from _repo import ROOT                                   # noqa: E402
sys.path.insert(0, ROOT)                                 # noqa: E402

HERE = ROOT
DEFAULT_IN = os.path.join(HERE, "data", "vp")
DEFAULT_OUT = os.path.join(HERE, "data", "vp", "es_levels.csv")

#: Databento fixed-point prices are integers scaled by 1e9.
PRICE_SCALE = 1e9

#: New York. Fixed offsets rather than a tz database so this runs the same on
#: any machine; DST is applied from the US rule directly.
def ny_offset(when: dt.datetime) -> dt.timedelta:
    """US Eastern offset for a UTC instant: DST from the 2nd Sunday in March
    to the 1st Sunday in November, both at 07:00 UTC."""
    y = when.year
    mar = dt.datetime(y, 3, 8, 7, tzinfo=dt.timezone.utc)
    mar += dt.timedelta(days=(6 - mar.weekday()) % 7)          # 2nd Sunday
    nov = dt.datetime(y, 11, 1, 7, tzinfo=dt.timezone.utc)
    nov += dt.timedelta(days=(6 - nov.weekday()) % 7)          # 1st Sunday
    return dt.timedelta(hours=-4 if mar <= when < nov else -5)


#: (name, start, end) in New York time. `end` may be <= `start`, meaning the
#: window wraps midnight -- which the CME day does.
VARIANTS = {
    # Dalton's original: the regular equity-index session.
    "rth": (dt.time(9, 30), dt.time(16, 15)),
    # Everything the contract trades, boundary at the 18:00 CME open -- the
    # same instant the ORB config rolls its trading day on.
    "day": (dt.time(18, 0), dt.time(17, 0)),
}


def in_window(t: dt.time, lo: dt.time, hi: dt.time) -> bool:
    return (lo <= t < hi) if lo < hi else (t >= lo or t < hi)


def session_date(when: dt.datetime, lo: dt.time, hi: dt.time) -> dt.date:
    """Which trading day this instant belongs to.

    A window that wraps midnight belongs to the day it OPENED on, so the CME
    session starting Sunday 18:00 is Monday's -- matching the convention the
    rest of the system already uses.
    """
    if lo < hi:
        return when.date()
    return (when.date() + dt.timedelta(days=1)) if when.time() >= lo else when.date()


# --------------------------------------------------------------------------
def value_area(hist: dict, pct: float):
    """(poc, vah, val) from a {price_bucket: volume} histogram.

    Ties on the POC go to the LOWER price, deterministically, so two runs of
    the same data can never disagree.
    """
    if not hist:
        return None, None, None
    prices = sorted(hist)
    total = sum(hist.values())
    poc = min((p for p in prices if hist[p] == max(hist.values())))
    i = j = prices.index(poc)
    run = hist[poc]
    target = total * pct
    while run < target and (i > 0 or j < len(prices) - 1):
        below = sum(hist[prices[k]] for k in range(max(i - 2, 0), i))
        above = sum(hist[prices[k]] for k in range(j + 1,
                                                   min(j + 3, len(prices))))
        if above >= below and j < len(prices) - 1:
            for _ in range(2):
                if j < len(prices) - 1:
                    j += 1
                    run += hist[prices[j]]
        elif i > 0:
            for _ in range(2):
                if i > 0:
                    i -= 1
                    run += hist[prices[i]]
        else:                                   # nothing left on either side
            break
    return poc, prices[j], prices[i]


# --------------------------------------------------------------------------
def peek(paths, n=5) -> int:
    import databento as db
    for path in paths:
        print("=" * 70)
        print(f"  {os.path.relpath(path, HERE)}")
        print(f"  {os.path.getsize(path) / 1e6:,.1f} MB on disk")
        print("=" * 70)
        store = db.DBNStore.from_file(path)
        m = store.metadata
        print(f"  schema       {m.schema}")
        print(f"  stype        {m.stype_in} -> {m.stype_out}")
        print(f"  symbols      {list(m.symbols)}")
        print(f"  limit        {getattr(m, 'limit', None)}")

        print("\n  SYMBOLOGY MAPPING  (this is the roll map)")
        mp = getattr(m, "mappings", None) or {}
        for key, ivs in mp.items():
            for iv in ivs:
                print(f"    {key:<12} {iv.get('start_date')} .. "
                      f"{iv.get('end_date')}   -> {iv.get('symbol')}")

        print(f"\n  FIRST {n} RECORDS")
        recs = list(itertools.islice(iter(store), n))
        if not recs:
            print("    (no records)")
            continue
        r0 = recs[0]
        print(f"    record type  {type(r0).__name__}")
        fields = [a for a in dir(r0)
                  if not a.startswith("_") and not callable(getattr(r0, a, None))]
        print(f"    fields       {', '.join(fields)}")
        print()
        for r in recs:
            ts = getattr(r, "ts_event", None)
            when = (dt.datetime.fromtimestamp(ts / 1e9, tz=dt.timezone.utc)
                    if ts else None)
            local = (when + ny_offset(when)) if when else None
            px = getattr(r, "price", None)
            print(f"    id={getattr(r, 'instrument_id', '?'):<10} "
                  f"px_raw={px:<16} -> {(px / PRICE_SCALE) if px else 0:>10,.2f}   "
                  f"size={getattr(r, 'size', '?'):<6} "
                  f"side={getattr(r, 'side', '?')!r:<5} "
                  f"NY={local:%Y-%m-%d %H:%M:%S}" if px else f"    {r}")
        print("\n  Check: do the prices look like ES, and is NY time sensible?")
        print("  If yes, drop --peek and build.\n")
    return 0


# --------------------------------------------------------------------------
def build(paths, a) -> int:
    import databento as db
    tick = a.tick
    # {variant: {session_date: {bucket: volume}}}
    hist = {v: defaultdict(lambda: defaultdict(float)) for v in VARIANTS}
    count = {v: defaultdict(int) for v in VARIANTS}
    # {(variant, day, slot_start): [open, high, low, close, volume]}.
    #
    # PER VARIANT, not one CME series filtered by clock time. Filtering looks
    # equivalent and is not: RTH ends at 16:15, so a 30-minute slot starting
    # 16:00 would carry 15 minutes of RTH and 15 minutes of what came after.
    # Its close would be the 16:30 price rather than the RTH close, and its
    # high and low could come from trades outside the session entirely -- in
    # the last bar of the day, which is precisely where "did it reach the far
    # edge before the close" is decided.
    bars = {}
    # PER VARIANT, because the two variants disagree about which day a trade
    # belongs to. An evening trade is tomorrow's under the CME day and belongs
    # to no day at all under RTH -- so one shared counter mixes two different
    # answers into one number and quietly understates how mixed a roll day is.
    contracts = {v: defaultdict(Counter) for v in VARIANTS}
    seen = 0

    for path in paths:
        print(f"  reading {os.path.basename(path)} ...", flush=True)
        store = db.DBNStore.from_file(path)
        # Called once per TRADE -- 13.5M times for one month of ES -- and the
        # same for millions of records in a row. Memoised, it runs a few
        # hundred times instead.
        off_cache = {}
        for r in store:
            px = getattr(r, "price", None)
            size = getattr(r, "size", 0)
            if not px or not size:
                continue
            when = dt.datetime.fromtimestamp(r.ts_event / 1e9,
                                             tz=dt.timezone.utc)
            key = when.date()
            off = off_cache.get(key)
            if off is None:
                off = off_cache[key] = ny_offset(when)
            local = when + off
            price = px / PRICE_SCALE
            bucket = round(round(price / tick) * tick, 6)
            for name, (lo, hi) in VARIANTS.items():
                if not in_window(local.time(), lo, hi):
                    continue
                d = session_date(local, lo, hi)
                hist[name][d][bucket] += size
                count[name][d] += 1
                # The contract's identity is the record's own instrument_id.
                #
                # It used to be `imap.resolve(instrument_id, date)`, which was
                # wrong in a way that produced no error: this file was
                # requested as `continuous -> instrument_id`, so the mapping
                # runs ES.v.0 -> id and resolve() hands back the symbol we
                # ASKED for. The column read "ES.v.0" every single day, so
                # `contract != previous contract` was never true and the roll
                # detection never fired once. The id needs no lookup and cannot
                # do that.
                contracts[name][d][r.instrument_id] += size

                # floor to the bar interval, on the clock rather than on
                # elapsed time, so 09:30 and 10:00 start bars whatever the
                # session did before them
                mins = local.hour * 60 + local.minute
                slot = dt.time((mins // a.bar_minutes * a.bar_minutes) // 60,
                               (mins // a.bar_minutes * a.bar_minutes) % 60)
                k = (name, d, slot)
                b = bars.get(k)
                if b is None:
                    bars[k] = [price, price, price, price, size]
                else:
                    if price > b[1]:
                        b[1] = price
                    if price < b[2]:
                        b[2] = price
                    b[3] = price
                    b[4] += size
            seen += 1
            if seen % 2_000_000 == 0:
                print(f"    {seen:,} trades ...", flush=True)
    print(f"  {seen:,} trades read\n")

    rows = []
    for name in VARIANTS:
        days = sorted(hist[name])
        vols = {d: sum(hist[name][d].values()) for d in days}
        prev = None
        for i, d in enumerate(days):
            h = hist[name][d]
            poc, vah, val = value_area(h, a.value_pct)
            own = contracts[name][d]
            top = own.most_common(1)
            con = top[0][0] if top else "?"
            # A trading day that OPENS the evening before straddles the
            # mapping's date boundary, so the roll day itself carries trades
            # from BOTH contracts -- one profile built across a 50-point
            # calendar spread, which is bimodal nonsense rather than a value
            # area. Detected by share, not assumed from the calendar.
            tot = sum(own.values())
            share = (top[0][1] / tot) if top and tot else 0.0
            mixed = bool(top) and share < a.pure_share
            rolled = prev is not None and con != prev and con != "?" and prev != "?"

            # Against its OWN trailing median, not a fixed number: ES, GC and NQ
            # have nothing in common in contract terms, and a quiet month should
            # not flag every day in it. Ten days back, excluding today.
            back = [vols[k] for k in days[max(i - 10, 0):i] if vols[k] > 0]
            med = sorted(back)[len(back) // 2] if back else 0
            ratio = (vols[d] / med) if med else None
            thin = ratio is not None and ratio < a.thin_ratio

            # First and last day of the whole set: we cannot see the session
            # before or after, so completeness is unverifiable. Two days out of
            # 259 is a cheap price for removing a class of silent error.
            edge = i == 0 or i == len(days) - 1
            why = [r for r, on in (("rolled", rolled), ("mixed", mixed),
                                   ("thin", thin), ("edge", edge)) if on]
            rows.append({
                "date": d, "variant": name, "contract": con,
                "contract_share": round(share, 4),
                "poc": poc, "vah": vah, "val": val,
                "volume": int(vols[d]), "trades": count[name][d],
                "vol_vs_median": round(ratio, 3) if ratio is not None else "",
                "n_contracts": len(own),
                "price_low": min(h) if h else None,
                "price_high": max(h) if h else None,
                "is_roll_day": int(bool(rolled)),
                "no_signal": int(bool(why)),
                "reason": "+".join(why),
            })
            if con != "?":
                prev = con

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    bar_path = os.path.join(os.path.dirname(a.out), a.bars_name)
    with open(bar_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["variant", "date", "time", "open", "high", "low",
                    "close", "volume"])
        for key in sorted(bars, key=lambda k: (k[0], k[1], k[2])):
            name, d, slot = key
            o, h, l, c, v = bars[key]
            w.writerow([name, d, slot.strftime("%H:%M"), f"{o:.2f}",
                        f"{h:.2f}", f"{l:.2f}", f"{c:.2f}", int(v)])

    print("=" * 70)
    for name in VARIANTS:
        mine = [r for r in rows if r["variant"] == name]
        out = [r for r in mine if r["no_signal"]]
        widths = [r["vah"] - r["val"] for r in mine
                  if r["vah"] is not None and r["val"] is not None]
        med = sorted(widths)[len(widths) // 2] if widths else 0
        print(f"\n  {name.upper()}   {len(mine)} days, {len(out)} excluded, "
              f"{len(mine) - len(out)} usable")
        print(f"        median value area width  {med:.2f}")
        runs, cur = [], None
        for r in mine:
            if r["contract"] != cur:
                runs.append([r["contract"], r["date"], r["date"]])
                cur = r["contract"]
            else:
                runs[-1][2] = r["date"]
        print(f"        contracts seen:")
        for c, d0, d1 in runs:
            print(f"          id {c}   {d0} .. {d1}")
        for r in out:
            vs = (f"{r['vol_vs_median']}x median" if r["vol_vs_median"] != ""
                  else "no trailing window yet")
            print(f"        EXCLUDED {r['date']}  {r['reason']:<14} "
                  f"id {r['contract']}  {r['contract_share']:.1%} of the day's "
                  f"volume across {r['n_contracts']} contract(s)")
            print(f"                     volume {r['volume']:,}  ({vs})")
    print(f"\n  Wrote {os.path.relpath(a.out, HERE)}  ({len(rows)} rows)")
    per = Counter(k[0] for k in bars)
    print(f"  Wrote {os.path.relpath(bar_path, HERE)}  ({len(bars)} bars, "
          f"{a.bar_minutes}-minute)  " + ", ".join(
              f"{k}={v}" for k, v in sorted(per.items())))
    print("  `no_signal` means take no TRADE that day — the profile itself is")
    print("  still valid as the next day's reference.")
    return 0


# --------------------------------------------------------------------------
def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="tools/vp_profile.py",
        description="Daily volume profiles from Databento trade data. "
                    "Standalone: touches no ORB code.")
    p.add_argument("--in", dest="src", default=DEFAULT_IN,
                   help="folder of .dbn.zst files, or one file")
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--tick", type=float, default=0.25,
                   help="price bucket size. 0.25 = one ES tick. Coarser "
                        "buckets steady the POC; too coarse blurs the value "
                        "edges, which is what the strategy trades.")
    p.add_argument("--value-pct", type=float, default=0.70,
                   help="share of volume inside the value area (0.70 standard)")
    p.add_argument("--bar-minutes", type=int, default=30,
                   help="interval for the intraday path file. 30 is the TPO "
                        "period the acceptance rule is written in.")
    p.add_argument("--bars-name", default="es_bars30.csv",
                   help="filename for the intraday path, written beside --out")
    p.add_argument("--pure-share", type=float, default=0.99,
                   help="a day is `mixed` when its dominant contract holds "
                        "less than this share of the day's volume — which is "
                        "what the roll day itself looks like, because the "
                        "session opens the evening before the switch.")
    p.add_argument("--thin-ratio", type=float, default=0.50,
                   help="flag a day whose volume is below this multiple of its "
                        "own trailing 10-day median. Catches the lag days after "
                        "a roll, holidays, and truncated first/last days — all "
                        "cases where the profile is not representative.")
    p.add_argument("--peek", action="store_true",
                   help="print what is actually in the file and stop. Reads a "
                        "handful of records; takes seconds.")
    a = p.parse_args(argv)

    try:
        import databento  # noqa: F401
    except ImportError:
        print("pip install databento", file=sys.stderr)
        return 2

    paths = ([a.src] if os.path.isfile(a.src)
             else sorted(glob.glob(os.path.join(a.src, "*.dbn.zst"))))
    if not paths:
        print(f"No .dbn.zst files in {a.src}", file=sys.stderr)
        return 2
    return peek(paths) if a.peek else build(paths, a)


if __name__ == "__main__":
    raise SystemExit(main())
