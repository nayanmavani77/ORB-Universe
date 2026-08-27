"""A vectorised simulator for SEARCHING the pdh grid.

WHY THIS EXISTS
---------------
The engine walks bars one at a time, because that is what makes backtest and
live provably identical. It costs about two seconds per configuration over
eight months of M1 gold. A 6,144-configuration sweep is therefore ten minutes
on twenty cores and over an hour on two.

This file answers the same question with numpy: the whole grid in seconds. It
is a SEARCH tool, not a second backtester. Nothing it prints is a result until
the engine has confirmed it, and `tools/pdh_sweeps.py` runs that confirmation
automatically on the top of the list and reports both numbers side by side.

WHERE IT CAN DISAGREE WITH THE ENGINE, AND WHY
----------------------------------------------
The two were checked against each other on seven configurations: breakouts
matched within 2 trades and 0.02 R per trade, fades within 13 trades. The
differences are real and known, not mysteries:

  * the engine can decline a trade whose stop is inside the broker's minimum
    stop distance; this does not model that at all
  * break-even is not modelled here — sweep it in the engine
  * a signal in the last minutes before the stop time may fill in one and not
    the other, depending on which side of the boundary the next bar falls

None of those matter for RANKING, which is all this is for.
"""
from __future__ import annotations

import numpy as np

from .settings import LEVEL_CME, REVERSE, SIG_BAR, parse_stop

DAY_BOUNDARY_HOUR = 18
RTH_OPEN_MIN = 9 * 60 + 30
RTH_CLOSE_MIN = 16 * 60 + 15
MAX_LOOKBACK_DAYS = 7


# ==========================================================================
# time
# ==========================================================================
def minute_of_day(t: np.ndarray) -> np.ndarray:
    day = t.astype("datetime64[D]").astype("datetime64[m]")
    return (t - day).astype("int64")


def trade_date(t: np.ndarray) -> np.ndarray:
    """The CME trade date a bar belongs to. 18:00 starts the NEXT date."""
    return (t + np.timedelta64(24 - DAY_BOUNDARY_HOUR, "h")).astype("datetime64[D]")


def hhmm(text: str) -> int:
    h, m = str(text).split(":")
    return int(h) * 60 + int(m)


def in_window(mod: np.ndarray, start_min: int, end_min: int) -> np.ndarray:
    """A session window, which may wrap past midnight."""
    if start_min <= end_min:
        return (mod >= start_min) & (mod < end_min)
    return (mod >= start_min) | (mod < end_min)


def day_slices(dates: np.ndarray):
    days = np.unique(dates)
    first = np.searchsorted(dates, days, side="left")
    last = np.searchsorted(dates, days, side="right") - 1
    return {d: (int(f), int(l)) for d, f, l in zip(days, first, last)}


# ==========================================================================
# bars
# ==========================================================================
def from_bars(bars) -> dict:
    """Pack a list of `orb.bars.Bar` into arrays, once."""
    out = {
        "t": np.array([b.time for b in bars], dtype="datetime64[m]"),
        "o": np.array([b.open for b in bars], dtype="float64"),
        "h": np.array([b.high for b in bars], dtype="float64"),
        "l": np.array([b.low for b in bars], dtype="float64"),
        "c": np.array([b.close for b in bars], dtype="float64"),
    }
    out["td"] = trade_date(out["t"])
    out["mod"] = minute_of_day(out["t"])
    out["days"] = day_slices(out["td"])
    return out


def resample(bars: dict, minutes: int) -> dict:
    """Signal-timeframe bars, clock-aligned, plus the index of the LAST M1 bar
    in each — so a decision on its close fills at the next M1 open, which is
    the relationship `SimBroker` has."""
    t = bars["t"]
    key = t.astype("int64") // minutes
    change = np.empty(len(key), bool)
    change[0] = True
    change[1:] = key[1:] != key[:-1]
    start_idx = np.flatnonzero(change)
    end_idx = np.append(start_idx[1:] - 1, len(key) - 1)
    return {
        "t": t[start_idx],
        "o": bars["o"][start_idx],
        "h": np.maximum.reduceat(bars["h"], start_idx),
        "l": np.minimum.reduceat(bars["l"], start_idx),
        "c": bars["c"][end_idx],
        "end_idx": end_idx,
        "td": trade_date(t[start_idx]),
        "mod": minute_of_day(t[start_idx]),
    }


# ==========================================================================
# levels
# ==========================================================================
def prior_levels(series: dict, level_window: str) -> dict:
    """{trade_date -> (pdh, pdl)} from the most recent PREVIOUS trading day.

    TAKES THE SIGNAL-TIMEFRAME SERIES, NOT THE M1 SERIES, and that is not a
    shortcut — it is what the engine does. `PdhStrategy` only ever sees
    timeframe bars, because that is what makes backtest and live identical, so
    an RTH level is built from bars whose OPEN falls in 09:30-16:15. On M5 and
    M15 the boundaries land exactly; on M30 and H1 they do not, and the level
    legitimately differs from one measured on M1.

    Computing it from M1 here instead looked more accurate and made the fast
    search disagree with the engine on every H1 RTH configuration — by up to
    0.43 R per trade. Mirroring the engine, including where it is imprecise, is
    the only way a search can rank what the engine will actually trade.

    Walks back a day at a time rather than subtracting one, because weekends
    and holidays are not trading days — the same rule `PdhStrategy` follows.
    """
    t, h, l, mod = series["t"], series["h"], series["l"], series["mod"]
    keep = (np.ones(len(t), bool) if level_window == LEVEL_CME
            else in_window(mod, RTH_OPEN_MIN, RTH_CLOSE_MIN))
    slices = day_slices(series["td"])

    per_day = {}
    for day, (a, b) in slices.items():
        idx = np.arange(a, b + 1)
        idx = idx[keep[idx]]
        if idx.size:
            per_day[day] = (float(h[idx].max()), float(l[idx].min()))

    days = sorted(slices)
    out = {}
    for i, day in enumerate(days):
        for back in range(1, MAX_LOOKBACK_DAYS + 1):
            j = i - back
            if j < 0:
                break
            if days[j] in per_day:
                out[day] = per_day[days[j]]
                break
    return out


# ==========================================================================
# one variant
# ==========================================================================
def stop_price(mode, is_buy, pdh, pdl, sig_hi, sig_lo, reverse):
    """Identical geometry to `PdhStrategy._stop_price`, and identically
    guarded: a stop on the wrong side of the entry is refused, not placed.

    `mode` is anything `settings.parse_stop` accepts — a name, or any fraction
    of yesterday's range written as r20, 0.2 or 20%.
    """
    rng = pdh - pdl
    if rng <= 0:
        return None
    level = pdh if (is_buy != reverse) else pdl
    name, f = parse_stop(mode)
    if name == SIG_BAR:
        return sig_lo if is_buy else sig_hi
    return level - f * rng if is_buy else level + f * rng


def simulate(bars, tf, levels, *, entry_open, entry_stop, direction,
             stop_mode, risk_reward, max_trades=1, skip_days=None):
    """One configuration over every day. Returns a list of trade dicts."""
    O, H, L, C, T = bars["o"], bars["h"], bars["l"], bars["c"], bars["t"]
    reverse = direction == REVERSE
    open_min, stop_min = hhmm(entry_open), hhmm(entry_stop)
    ok = in_window(tf["mod"], open_min, stop_min)
    tf_days = day_slices(tf["td"])
    skip_days = skip_days or set()

    trades = []
    for day, (d0, d1) in tf_days.items():
        lv = levels.get(day)
        if lv is None or day in skip_days:
            continue
        pdh, pdl = lv
        if pdh <= pdl:
            continue
        m1 = bars["days"].get(day)
        if m1 is None:
            continue
        first_m1, last_m1 = m1
        # the position is flattened at the stop time, not carried overnight —
        # the engine's `close_at_stop_time`. Find the last M1 bar before it.
        mod = bars["mod"][first_m1:last_m1 + 1]
        inside = np.flatnonzero(in_window(mod, open_min, stop_min))
        if inside.size == 0:
            continue
        day_last = first_m1 + int(inside[-1])

        taken, armed = 0, True
        # the M1 index the open trade exits at. While a position is live the
        # engine returns before its re-arm test, so a bar closing back inside
        # the range DURING a trade does not re-arm anything. Ignoring that here
        # let the search take second trades the engine never takes — 125 against
        # 118 on one configuration, and 0.09 R per trade of difference.
        busy_until = -1
        k = d0
        while k <= d1 and taken < max_trades:
            if not ok[k] or int(tf["end_idx"][k]) < busy_until:
                k += 1
                continue
            close = tf["c"][k]
            up, dn = close > pdh, close < pdl
            if not (up or dn):
                if not armed and pdl <= close <= pdh:
                    armed = True            # re-armed, as the engine does
                k += 1
                continue
            if not armed:
                k += 1
                continue

            is_buy = (dn if reverse else up)
            entry_i = int(tf["end_idx"][k]) + 1
            if entry_i > day_last:
                break
            entry = O[entry_i]
            sl = stop_price(stop_mode, is_buy, pdh, pdl,
                            float(tf["h"][k]), float(tf["l"][k]), reverse)
            if sl is None or (is_buy and sl >= entry) or \
                    (not is_buy and sl <= entry):
                k += 1
                continue
            risk = abs(entry - sl)
            if risk <= 0:
                k += 1
                continue
            tp = (entry + risk_reward * risk if is_buy
                  else entry - risk_reward * risk)

            seg = slice(entry_i, day_last + 1)
            if is_buy:
                sl_hit = np.flatnonzero(L[seg] <= sl)
                tp_hit = np.flatnonzero(H[seg] >= tp)
            else:
                sl_hit = np.flatnonzero(H[seg] >= sl)
                tp_hit = np.flatnonzero(L[seg] <= tp)
            big = day_last - entry_i + 1
            f_sl = int(sl_hit[0]) if sl_hit.size else big
            f_tp = int(tp_hit[0]) if tp_hit.size else big
            if f_sl == big and f_tp == big:
                out_i, out_px, why = day_last, C[day_last], "stop time"
            elif f_sl <= f_tp:               # pessimistic_intrabar
                out_i, out_px, why = entry_i + f_sl, sl, "stop"
            else:
                out_i, out_px, why = entry_i + f_tp, tp, "target"

            pnl = (out_px - entry) if is_buy else (entry - out_px)
            trades.append({"day": day, "dir": "buy" if is_buy else "sell",
                           "entry_t": T[entry_i], "entry": float(entry),
                           "sl": float(sl), "tp": float(tp),
                           "exit_t": T[out_i], "exit": float(out_px),
                           "why": why, "risk": float(risk),
                           "points": float(pnl), "r": float(pnl / risk)})
            taken += 1
            armed = False
            busy_until = out_i
            k += 1
    return trades


def score(trades):
    """R per trade, and the spread at which that edge is exactly zero.

    `be_spread` is the headline. Total R is a lot-size illusion; the spread a
    strategy can pay before it stops making money is what decides whether it is
    tradeable at all, and it is the number the ORB engine struggles with.
    """
    if not trades:
        return None
    r = np.array([t["r"] for t in trades])
    risk = np.array([t["risk"] for t in trades])
    curve = np.cumsum(r)
    peak = np.maximum.accumulate(np.concatenate([[0.0], curve]))
    return {
        "n": int(len(r)),
        "total_r": float(r.sum()),
        "r_per_trade": float(r.mean()),
        "win_rate": float((r > 0).mean()),
        "avg_risk": float(risk.mean()),
        "be_spread": float(r.mean() * risk.mean()),
        "pf": (float(r[r > 0].sum() / -r[r < 0].sum())
               if (r < 0).any() else float("inf")),
        "max_dd_r": float((peak[1:] - curve).max()),
    }
