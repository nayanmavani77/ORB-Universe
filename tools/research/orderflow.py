#!/usr/bin/env python3
"""Extract ORDER FLOW from Databento TBBO files.

STANDALONE. Imports nothing from `orb/`, and nothing in `orb/` imports it.

WHAT THIS IS FOR. A bar tells you price went up. It cannot tell you whether
buyers lifted offers or sellers merely stopped offering -- and those are
different events with different futures. TBBO records the AGGRESSOR on every
trade (who crossed the spread) and the book immediately before it. Those two
fields are the only things here that a bar of any resolution cannot give you,
so they are the only things this extracts.

    python tools/orderflow.py --in data/ticks_gc --out data/flow_gc.csv --tick 0.10

OUTPUT. One row per 5-minute block of the CME session:

    date, time, open, high, low, close, volume, trades,
    buy_vol, sell_vol, delta, delta_pct,
    avg_spread, max_spread, spread_ticks, big_vol, big_pct, contract

  delta        buy-initiated minus sell-initiated volume. The sign says who
               was in a hurry; the size says by how much.
  delta_pct    delta / volume, so a quiet block and a busy one are comparable.
  avg_spread   VOLUME-weighted bid-ask at the moment of each trade. A simple
               mean would let one lot at 4am count as much as 500 at the open,
               which is exactly backwards for judging whether a fill was real.
  big_vol      volume in trades of `--big` lots or more. Institutional
               footprint, roughly.

WHY 5 MINUTES. Small enough to compose any window a strategy cares about --
a 15-minute range, a 30-minute signal bar -- without re-reading the ticks. The
whole point is that 30 GB is read once and never again.

CONTRACT ROLLS. Each block records the instrument_id that traded it. A block
carrying two ids straddles a roll; the analysis can drop those days rather
than average across a calendar spread that never traded.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import glob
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
PRICE_SCALE = 1e9          # Databento fixed-point prices are ints scaled by 1e9
UNDEF_PRICE = 9223372036854775807   # INT64_MAX -- Databento's "no price"

#: The CME session, New York time. Wraps midnight, so a block at 19:00 belongs
#: to the NEXT calendar day's session -- the same convention the ORB config
#: uses with `roll_boundary_hour: 18`.
SESSION_OPEN = dt.time(18, 0)
SESSION_CLOSE = dt.time(17, 0)


def ny_offset(when: dt.datetime) -> dt.timedelta:
    """US Eastern offset for a UTC instant. DST from the 2nd Sunday in March
    to the 1st Sunday in November, both at 07:00 UTC."""
    y = when.year
    mar = dt.datetime(y, 3, 8, 7, tzinfo=dt.timezone.utc)
    mar += dt.timedelta(days=(6 - mar.weekday()) % 7)
    nov = dt.datetime(y, 11, 1, 7, tzinfo=dt.timezone.utc)
    nov += dt.timedelta(days=(6 - nov.weekday()) % 7)
    return dt.timedelta(hours=-4 if mar <= when < nov else -5)


def in_session(t: dt.time) -> bool:
    return t >= SESSION_OPEN or t < SESSION_CLOSE


def session_date(when: dt.datetime) -> dt.date:
    """The session opening at 18:00 belongs to the NEXT day, so Sunday evening
    trade is Monday's -- matching the rest of the system."""
    return (when.date() + dt.timedelta(days=1)) if when.time() >= SESSION_OPEN \
        else when.date()


class Block:
    """One 5-minute bucket. Plain attributes rather than a dict because this is
    touched once per trade, tens of millions of times."""
    __slots__ = ("o", "h", "l", "c", "vol", "n", "buy", "sell",
                 "sp_wsum", "sp_max", "big", "ids")

    def __init__(self, price, size):
        self.o = self.h = self.l = self.c = price
        self.vol = self.n = 0
        self.buy = self.sell = 0.0
        self.sp_wsum = 0.0
        self.sp_max = 0.0
        self.big = 0.0
        self.ids = Counter()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="tools/orderflow.py",
        description="Extract per-block order flow from TBBO. Touches no ORB code.")
    p.add_argument("--in", dest="src", required=True,
                   help="folder of .dbn.zst TBBO files, or one file")
    p.add_argument("--out", required=True)
    p.add_argument("--minutes", type=int, default=5,
                   help="block length. 5 composes into any range or signal "
                        "window without re-reading the ticks.")
    p.add_argument("--tick", type=float, default=0.10,
                   help="one tick, for reporting the spread in ticks. "
                        "0.10 = gold, 0.25 = ES.")
    p.add_argument("--big", type=int, default=10,
                   help="a trade of this many lots or more counts as `big`")
    a = p.parse_args(argv)

    try:
        import databento as db
    except ImportError:
        print("pip install databento", file=sys.stderr)
        return 2

    paths = ([a.src] if os.path.isfile(a.src)
             else sorted(glob.glob(os.path.join(a.src, "*.dbn.zst"))))
    if not paths:
        print(f"No .dbn.zst files in {a.src}", file=sys.stderr)
        return 2

    blocks: dict = {}
    seen = skipped = no_side = bad_quote = 0
    for path in paths:
        print(f"  reading {os.path.basename(path)} ...", flush=True)
        store = db.DBNStore.from_file(path)
        off_cache: dict = {}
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
            if not in_session(local.time()):
                skipped += 1
                continue

            price = px / PRICE_SCALE
            d = session_date(local)
            mins = local.hour * 60 + local.minute
            slot = mins // a.minutes * a.minutes
            k = (d, slot)
            b = blocks.get(k)
            if b is None:
                b = blocks[k] = Block(price, size)
            else:
                if price > b.h:
                    b.h = price
                elif price < b.l:
                    b.l = price
                b.c = price
            b.vol += size
            b.n += 1
            b.ids[r.instrument_id] += size
            if size >= a.big:
                b.big += size

            # `side` is the AGGRESSOR, and Databento's convention is the
            # opposite of the obvious reading: on a trade, 'A' (Ask) means the
            # SELLER was the aggressor and 'B' (Bid) means the BUYER was. Get
            # this backwards -- as this file first did -- and delta correlates
            # NEGATIVELY with price, which is how it was caught: blocks with
            # "positive" delta were closing down 70% of the time.
            #
            # 'N' is an auction or a match with no aggressor. It counts in
            # volume but not in delta; assigning it a side would be inventing
            # information.
            s = getattr(r, "side", None)
            s = getattr(s, "value", s)
            if s == "B":
                b.buy += size
            elif s == "A":
                b.sell += size
            else:
                no_side += 1

            # spread from the book BEFORE this trade, weighted by the size that
            # actually traded against it
            # Databento writes INT64_MAX where a price is undefined -- one
            # side of the book empty, most often in a thin block. Left in, a
            # single such trade produced an "average spread" of 4.6 BILLION.
            # Two guards: the sentinel itself, and a sanity bound against the
            # trade price, since no real spread is 1% of the price of gold.
            bid = getattr(r, "bid_px_00", 0) or 0
            ask = getattr(r, "ask_px_00", 0) or 0
            if bid == UNDEF_PRICE or ask == UNDEF_PRICE:
                bad_quote += 1
            elif bid and ask and ask > bid and (ask - bid) < px * 0.01:
                sp = (ask - bid) / PRICE_SCALE
                b.sp_wsum += sp * size
                if sp > b.sp_max:
                    b.sp_max = sp
            seen += 1
            if seen % 5_000_000 == 0:
                print(f"    {seen:,} trades ...", flush=True)

    print(f"  {seen:,} trades in session, {skipped:,} outside it, "
          f"{no_side:,} with no aggressor, {bad_quote:,} with an undefined "
          f"quote\n")

    os.makedirs(os.path.dirname(os.path.abspath(a.out)) or ".", exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "time", "open", "high", "low", "close", "volume",
                    "trades", "buy_vol", "sell_vol", "delta", "delta_pct",
                    "avg_spread", "max_spread", "spread_ticks", "big_vol",
                    "big_pct", "contract", "n_contracts"])
        for (d, slot) in sorted(blocks):
            b = blocks[(d, slot)]
            delta = b.buy - b.sell
            avg_sp = b.sp_wsum / b.vol if b.vol else 0.0
            top = b.ids.most_common(1)[0][0]
            w.writerow([
                d, f"{slot // 60:02d}:{slot % 60:02d}",
                f"{b.o:.4f}", f"{b.h:.4f}", f"{b.l:.4f}", f"{b.c:.4f}",
                int(b.vol), b.n, int(b.buy), int(b.sell), int(delta),
                f"{delta / b.vol:.4f}" if b.vol else "0",
                f"{avg_sp:.4f}", f"{b.sp_max:.4f}",
                f"{avg_sp / a.tick:.2f}" if a.tick else "",
                int(b.big), f"{b.big / b.vol:.4f}" if b.vol else "0",
                top, len(b.ids)])

    days = sorted({d for (d, _) in blocks})
    print(f"  Wrote {os.path.relpath(a.out, HERE)}  "
          f"({len(blocks):,} blocks over {len(days)} sessions)")
    print(f"  {days[0]} .. {days[-1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
