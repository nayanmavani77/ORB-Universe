#!/usr/bin/env python3
"""Sweep the pdh grid fast, then prove the winners with the real engine.

    python tools/pdh_sweeps.py -i gc --start 2026-01-01 --end 2026-08-13

TWO STAGES, ON PURPOSE
----------------------
1  SEARCH   every configuration through the vectorised simulator in
            `pdh_engine/fast.py`. Seconds, not hours.
2  VERIFY   the top `--verify` configurations re-run through the REAL engine,
            bar by bar, and both numbers printed side by side. A fast number
            nobody checked is not a result.

The search stage is not a second backtester and is not allowed to be trusted on
its own. If stage 2 disagrees by more than `--tolerance` R per trade, this says
so loudly rather than letting the ranking stand.

  --axes            print the grid and stop
  --set NAME=A,B    narrow one axis, e.g. --set directions=forward
  --verify N        how many of the top configurations to re-run (default 10)
  --sessions        FULL, ASIA, LONDON, NEW_YORK  (FULL = 18:00-16:55)
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
import time

import os
import sys

# The repo root is FOUND, not counted: this script sits two folders
# below it, and counting is what breaks when a script is moved.
sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))          # tools/
from _repo import ROOT                                   # noqa: E402
sys.path.insert(0, ROOT)                                 # noqa: E402

HERE = ROOT
sys.path.insert(0, HERE)

import pdh_engine                                              # noqa: E402,F401
from orb.backtest import (load_instrument_bars, make_clock,    # noqa: E402
                          run_backtest)
from orb.logger import RbeaLogger                              # noqa: E402
from orb.markets import open_time, stop_time                   # noqa: E402
from pdh_engine import fast                                    # noqa: E402
from pdh_engine.grid import (FULL_DAY, LEVEL_WINDOWS, RISK_REWARD,  # noqa: E402
                             SESSIONS, STOP_MODES, TIMEFRAMES,
                             TRADE_CAPS, DIRECTIONS)
from pdh_engine.runner import merged_app                       # noqa: E402
from pdh_engine.settings import (REVERSE, STOP_FORWARD,        # noqa: E402
                                 STOP_REVERSE, PdhSettings)

TF_MINUTES = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240}

AXES = {
    "sessions": SESSIONS,
    "timeframes": TIMEFRAMES,
    "risk_reward": RISK_REWARD,
    "level_windows": LEVEL_WINDOWS,
    "directions": DIRECTIONS,
    "stop_modes": STOP_MODES,
    "trade_caps": TRADE_CAPS,
}


def entry_window(session: str):
    if str(session).upper() == "FULL":
        return FULL_DAY
    return open_time(session), stop_time(session)


def parse_set(pairs, axes):
    for pair in pairs or []:
        if "=" not in pair:
            raise SystemExit(f"--set wants NAME=VALUE,VALUE (got {pair!r})")
        name, raw = pair.split("=", 1)
        name = name.strip()
        if name not in axes:
            raise SystemExit(f"Unknown axis {name!r}. "
                             f"Axes: {', '.join(sorted(axes))}.")
        values = [v.strip() for v in raw.split(",") if v.strip()]
        sample = axes[name][0]
        if isinstance(sample, float):
            values = [float(v) for v in values]
        elif isinstance(sample, int):
            values = [int(v) for v in values]
        axes[name] = values
    return axes


# ==========================================================================
def search(bars, axes, verbose=True):
    """Every combination, scored. Returns rows sorted by R per trade."""
    packed = fast.from_bars(bars)
    tf_cache = {tf: fast.resample(packed, TF_MINUTES[tf])
                for tf in axes["timeframes"]}
    # levels come from the SIGNAL-TIMEFRAME series, per timeframe, because
    # that is the only series the engine ever sees — see `fast.prior_levels`
    level_cache = {(tf, lw): fast.prior_levels(tf_cache[tf], lw)
                   for tf in axes["timeframes"]
                   for lw in axes["level_windows"]}

    rows, store = [], {}
    for session in axes["sessions"]:
        e_open, e_stop = entry_window(session)
        for tf in axes["timeframes"]:
            for lw in axes["level_windows"]:
                for direction in axes["directions"]:
                    legal = (STOP_REVERSE if direction == REVERSE
                             else STOP_FORWARD)
                    for stop_mode in axes["stop_modes"]:
                        if stop_mode not in legal:
                            continue
                        for rr in axes["risk_reward"]:
                            for cap in axes["trade_caps"]:
                                trades = fast.simulate(
                                    packed, tf_cache[tf],
                                    level_cache[(tf, lw)],
                                    entry_open=e_open, entry_stop=e_stop,
                                    direction=direction, stop_mode=stop_mode,
                                    risk_reward=float(rr), max_trades=int(cap))
                                s = fast.score(trades)
                                if not s:
                                    continue
                                name = (f"{session}_{tf}_{lw}_"
                                        f"{'REV' if direction == REVERSE else 'FWD'}"
                                        f"_{stop_mode}_RR{rr:g}_N{cap}")
                                rows.append({
                                    "name": name, "session": session,
                                    "timeframe": tf, "level_window": lw,
                                    "direction": direction,
                                    "stop_mode": stop_mode,
                                    "risk_reward": float(rr),
                                    "trade_cap": int(cap), **s})
                                store[name] = trades
    rows.sort(key=lambda r: r["r_per_trade"], reverse=True)
    return rows, store


def verify(row, bars, start, end):
    """Re-run ONE configuration through the real engine, bar by bar."""
    app = merged_app(["pdh"])
    s = app.use_single_session("VERIFY", instrument="gc")
    e_open, e_stop = entry_window(row["session"])
    s.signal_timeframe = row["timeframe"]
    s.range_start = e_open
    s.range_end = f"{(fast.hhmm(e_open) + 1) // 60:02d}:{(fast.hhmm(e_open) + 1) % 60:02d}"
    s.stop_time = e_stop
    s.risk_reward = float(row["risk_reward"])
    s.max_trades_per_session = int(row["trade_cap"])
    s.log_level = "none"
    s.breakeven = False
    # the grid is about the STRATEGY, so the news filter is neutral here —
    # otherwise a variant would be scored partly on which days it skipped
    for _k, _l, cat in s.news.items():
        cat.mode = "on"
    s.news_days = ""
    s.news_trading = "on"
    PdhSettings(level_window=row["level_window"],
                direction=row["direction"],
                stop_mode=row["stop_mode"]).apply_to_session(s)
    app.server_timezone = "America/New_York"
    app.server_utc_offset_hours = 0
    res = run_backtest(app, bars, logger=RbeaLogger(level=0))
    trades = [t for t in res.trades if str(t.entry_time)[:10] >= start]
    n = len(trades)
    if not n:
        return {"n": 0, "r_per_trade": 0.0, "be_spread": 0.0}
    r = sum(t.r_multiple for t in trades) / n
    risk = sum(t.initial_risk for t in trades) / n
    return {"n": n, "r_per_trade": r, "be_spread": r * risk}


# ==========================================================================
def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        "tools/pdh_sweeps.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--instruments", "-i", default="gc")
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--set", dest="overrides", action="append", default=[],
                   metavar="NAME=A,B")
    p.add_argument("--verify", type=int, default=10,
                   help="top N configurations to re-run through the engine")
    p.add_argument("--tolerance", type=float, default=0.05,
                   help="R per trade the two may differ by before it is called "
                        "out (default 0.05)")
    p.add_argument("--top", type=int, default=25)
    p.add_argument("--out", default=os.path.join("backtest", "pdh_sweeps"))
    p.add_argument("--axes", action="store_true", help="print the grid and stop")
    a = p.parse_args(argv)

    axes = parse_set(a.overrides, {k: list(v) for k, v in AXES.items()})
    total = 0
    for session in axes["sessions"]:
        for tf in axes["timeframes"]:
            for lw in axes["level_windows"]:
                for d in axes["directions"]:
                    legal = STOP_REVERSE if d == REVERSE else STOP_FORWARD
                    total += (len([s for s in axes["stop_modes"] if s in legal])
                              * len(axes["risk_reward"]) * len(axes["trade_caps"]))

    print("=" * 74)
    print("  PDH SWEEP — fast search, then engine verification")
    print("=" * 74)
    for name, values in axes.items():
        print(f"  {name:<16} {values}")
    print(f"  configurations   {total:,}")
    if a.axes:
        return 0

    app = merged_app(["pdh"])
    if a.instruments:
        app.select_instruments(a.instruments)
    start = a.start or "2026-01-01"
    end = a.end or "2026-08-13"
    print(f"  period           {start} .. {end}")
    print("=" * 74 + "\n")

    print("Loading bars ...")
    bars = load_instrument_bars(app, make_clock(app), start=start, end=end,
                                logger=RbeaLogger(level=0))
    print(f"  {len(bars):,} bars  {bars[0].time:%Y-%m-%d %H:%M} .. "
          f"{bars[-1].time:%Y-%m-%d %H:%M}\n")

    t0 = time.time()
    rows, store = search(bars, axes)
    print(f"searched {len(rows):,} configurations in {time.time() - t0:.1f}s\n")
    if not rows:
        print("No configuration produced a trade.")
        return 1

    os.makedirs(os.path.join(HERE, a.out), exist_ok=True)
    path = os.path.join(HERE, a.out, "grid.csv")
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    print(f"{'configuration':<46}{'n':>5}{'R/trade':>9}{'totR':>8}"
          f"{'win%':>7}{'stop':>7}{'BEspr':>8}")
    print("-" * 90)
    for r in rows[:a.top]:
        print(f"{r['name']:<46}{r['n']:>5}{r['r_per_trade']:>9.3f}"
              f"{r['total_r']:>8.1f}{r['win_rate'] * 100:>7.1f}"
              f"{r['avg_risk']:>7.1f}{r['be_spread']:>8.3f}")

    # ---- the part that makes the fast number mean something ----------
    if a.verify > 0:
        print(f"\n{'VERIFYING THE TOP ' + str(a.verify) + ' THROUGH THE REAL ENGINE':<74}")
        print(f"{'configuration':<46}{'fast n':>7}{'eng n':>7}"
              f"{'fast R':>8}{'eng R':>8}{'diff':>8}")
        print("-" * 90)
        bad = []
        for r in rows[:a.verify]:
            v = verify(r, bars, start, end)
            diff = v["r_per_trade"] - r["r_per_trade"]
            flag = "  <-- DISAGREES" if abs(diff) > a.tolerance else ""
            if flag:
                bad.append(r["name"])
            print(f"{r['name']:<46}{r['n']:>7}{v['n']:>7}"
                  f"{r['r_per_trade']:>8.3f}{v['r_per_trade']:>8.3f}"
                  f"{diff:>+8.3f}{flag}")
        print()
        if bad:
            print(f"  {len(bad)} of {a.verify} disagree by more than "
                  f"{a.tolerance} R per trade. TRUST THE ENGINE COLUMN — the "
                  f"fast search is for ranking only, and a ranking it cannot "
                  f"reproduce is not a result.")
        else:
            print(f"  All {a.verify} agree within {a.tolerance} R per trade.")

    print(f"\n  grid written to {os.path.relpath(path, HERE)}")
    print(f"  run the winner properly with:\n"
          f"    python tools/backtest_all.py --engine pdh -i {a.instruments} "
          f"--start {start} --end {end}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
