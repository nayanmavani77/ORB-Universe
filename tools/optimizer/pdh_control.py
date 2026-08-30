#!/usr/bin/env python3
"""Is the PRIOR DAY'S EXTREME special, or would any line do?

    python tools/pdh_control.py -i gc --start 2023-01-01 --end 2025-12-31

A sweep can only tell you which settings did best. It cannot tell you whether
the LEVEL is doing the work, because every configuration in it uses the same
level. This runs the two controls that can.

  shifted level   every setting kept identical; only the level moves, by a
                  random fraction of yesterday's range, so the line sits near
                  the extreme without being it. If the real level scores no
                  better than a nearby random line, the level is decoration.

  random entry    same days, same stop sizes, same R:R, but the entry time and
                  direction are drawn at random. This is the floor: whatever it
                  earns is what the trade STRUCTURE pays — a wide stop and a
                  high R:R on this market, in this period — with no signal at
                  all.

The p-value is the plain one-sided reading: the share of controls that matched
or beat the real thing. No distribution is assumed anywhere.

This is the test that killed the 80% rule and the order-flow work, both of
which looked good until something without a signal in it scored just as well.
"""
from __future__ import annotations

import argparse
import os
import sys

import numpy as np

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
from orb.backtest import load_instrument_bars, make_clock      # noqa: E402
from orb.logger import RbeaLogger                              # noqa: E402
from pdh_engine import fast                                    # noqa: E402
from pdh_engine.runner import merged_app                       # noqa: E402
from pdh_engine.settings import REVERSE                        # noqa: E402
# `tools/optimizer/` is not a package, so the sweep module is loaded by path
# rather than imported by name. Making it a package would add an __init__.py to
# a folder the ORB project owns.
#
# The path is the SIBLING file, not `tools/pdh_sweeps.py`: that old path now
# holds a forwarder that keeps the command working, and loading the forwarder
# here would find no `TF_MINUTES` on it. Siblings stay siblings however the
# folder is renamed or moved; `tools/...` does not.
import importlib.util                                          # noqa: E402
_spec = importlib.util.spec_from_file_location(
    "_pdh_sweeps", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "pdh_sweeps.py"))
_sweeps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_sweeps)
TF_MINUTES, entry_window = _sweeps.TF_MINUTES, _sweeps.entry_window

#: the configurations worth controlling — the corner both periods agreed on:
#: forward direction, a wide stop. Override with --configs.
DEFAULT = [
    "FULL_H1_rth_FWD_mid_RR2_N2",
    "FULL_H1_rth_FWD_r25_RR3_N1",
    "FULL_M15_cme_FWD_r25_RR3_N1",
    "FULL_H1_rth_FWD_far_side_RR2_N1",
    "ASIA_M5_rth_FWD_r25_RR3_N2",
]


def parse_name(name: str) -> dict:
    """`FULL_H1_rth_FWD_mid_RR2_N2` -> the settings it stands for."""
    parts = name.split("_")
    # the session may itself contain an underscore (NEW_YORK)
    if parts[0] == "NEW":
        session, parts = "NEW_YORK", parts[2:]
    else:
        session, parts = parts[0], parts[1:]
    tf, level_window, side, = parts[0], parts[1], parts[2]
    stop_mode = "_".join(parts[3:-2])
    rr = float(parts[-2][2:])
    cap = int(parts[-1][1:])
    return {"session": session, "timeframe": tf, "level_window": level_window,
            "direction": REVERSE if side == "REV" else "forward",
            "stop_mode": stop_mode, "risk_reward": rr, "trade_cap": cap}


def shifted(levels, rng, scale=0.5):
    """The same levels, each moved by a random fraction of its own height."""
    out = {}
    for day, (pdh, pdl) in levels.items():
        height = pdh - pdl
        if height <= 0:
            continue
        a = pdh + rng.uniform(-scale, scale) * height
        b = pdl + rng.uniform(-scale, scale) * height
        if a <= b:
            a, b = b + 0.1, a - 0.1
        out[day] = (a, b)
    return out


def random_entries(packed, real_trades, rr, draws, rng):
    """Same days, same stop sizes, same R:R — random time and direction."""
    O, H, L, C = packed["o"], packed["h"], packed["l"], packed["c"]
    slices = packed["days"]
    days = [t["day"] for t in real_trades]
    risks = np.array([t["risk"] for t in real_trades])
    out = []
    for _ in range(draws):
        rs = []
        for day, risk in zip(days, risks):
            f, l = slices[day]
            if l - f < 90:
                continue
            i = int(rng.integers(f, l - 60))
            is_buy = bool(rng.integers(0, 2))
            entry = O[i]
            sl = entry - risk if is_buy else entry + risk
            tp = entry + rr * risk if is_buy else entry - rr * risk
            seg = slice(i, l + 1)
            if is_buy:
                sh = np.flatnonzero(L[seg] <= sl)
                th = np.flatnonzero(H[seg] >= tp)
            else:
                sh = np.flatnonzero(H[seg] >= sl)
                th = np.flatnonzero(L[seg] <= tp)
            big = l - i + 1
            fs = int(sh[0]) if sh.size else big
            ft = int(th[0]) if th.size else big
            px = C[l] if (fs == big and ft == big) else (sl if fs <= ft else tp)
            pnl = (px - entry) if is_buy else (entry - px)
            rs.append(pnl / risk)
        if rs:
            out.append(float(np.mean(rs)))
    return np.array(out)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        "tools/pdh_control.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--instruments", "-i", default="gc")
    p.add_argument("--start", default="2023-01-01")
    p.add_argument("--end", default="2025-12-31")
    p.add_argument("--draws", type=int, default=200)
    p.add_argument("--configs", default=",".join(DEFAULT))
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args(argv)

    names = [n.strip() for n in a.configs.split(",") if n.strip()]
    app = merged_app(["pdh"])
    if a.instruments:
        app.select_instruments(a.instruments)
    print("Loading bars ...")
    bars = load_instrument_bars(app, make_clock(app), start=a.start,
                                end=a.end, logger=RbeaLogger(level=0))
    packed = fast.from_bars(bars)
    print(f"  {len(bars):,} bars  {a.start} .. {a.end}\n")

    print("=" * 92)
    print(f"  CONTROLS — {a.draws} draws each, {a.start} .. {a.end}")
    print("=" * 92)
    print(f"{'configuration':<34}{'real':>8}{'shifted':>9}{'95th':>8}{'p':>7}"
          f"{'random':>9}{'95th':>8}{'p':>7}")
    print("-" * 92)

    tf_cache, verdicts = {}, []
    for name in names:
        cfg = parse_name(name)
        tf = cfg["timeframe"]
        if tf not in tf_cache:
            tf_cache[tf] = fast.resample(packed, TF_MINUTES[tf])
        series = tf_cache[tf]
        levels = fast.prior_levels(series, cfg["level_window"])
        e_open, e_stop = entry_window(cfg["session"])
        kw = dict(entry_open=e_open, entry_stop=e_stop,
                  direction=cfg["direction"], stop_mode=cfg["stop_mode"],
                  risk_reward=cfg["risk_reward"], max_trades=cfg["trade_cap"])

        real_trades = fast.simulate(packed, series, levels, **kw)
        real = fast.score(real_trades)
        if not real:
            print(f"{name:<34}  (no trades)")
            continue

        rng = np.random.default_rng(a.seed)
        got = []
        for _ in range(a.draws):
            s = fast.score(fast.simulate(packed, series,
                                         shifted(levels, rng), **kw))
            got.append(s["r_per_trade"] if s else 0.0)
        got = np.array(got)
        p_shift = float((got >= real["r_per_trade"]).mean())

        rnd = random_entries(packed, real_trades, cfg["risk_reward"],
                             a.draws, np.random.default_rng(a.seed + 1))
        p_rand = float((rnd >= real["r_per_trade"]).mean()) if rnd.size else 1.0

        print(f"{name:<34}{real['r_per_trade']:>+8.3f}{got.mean():>+9.3f}"
              f"{np.percentile(got, 95):>+8.3f}{p_shift:>7.3f}"
              f"{rnd.mean():>+9.3f}{np.percentile(rnd, 95):>+8.3f}{p_rand:>7.3f}")
        verdicts.append((name, p_shift, p_rand))

    print()
    beat_line = [n for n, ps, _ in verdicts if ps < 0.05]
    beat_noise = [n for n, _, pr in verdicts if pr < 0.05]
    print(f"  beats a randomly shifted level (p < 0.05):  "
          f"{len(beat_line)} of {len(verdicts)}")
    print(f"  beats a random entry        (p < 0.05):  "
          f"{len(beat_noise)} of {len(verdicts)}")
    print()
    print("  Read it this way: the RANDOM column is what the trade structure")
    print("  alone pays. The SHIFTED column is what any nearby horizontal line")
    print("  pays. Only the gap between `real` and `shifted` belongs to the")
    print("  prior day's extreme itself, and only a low p makes that gap real.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
