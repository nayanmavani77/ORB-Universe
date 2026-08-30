#!/usr/bin/env python3
"""Read a sweep's results and work out which settings are actually worth using.

    python tools/sweep_report.py --in backtest/sweep_gc
    python tools/sweep_report.py --in backtest/sweep_gc --halves 40

WHY NOT JUST SORT BY NET PROFIT. A 3,888-configuration sweep is 3,888 draws.
The top row is the luckiest one, and picking it is how a backtest becomes a
story. Everything here is built to answer a harder question: which settings pay
across the OTHER settings, rather than in one cell.

  MARGINAL EFFECT   for every level of every axis, the median total R across
                    every combination of everything else. A level that only
                    owns the single best row does not move a median; a level
                    that genuinely helps does.

  PLATEAU           a winner whose neighbours also win is a setting. A winner
                    surrounded by losers is a coincidence, and the sweep cannot
                    tell you which without being asked.

  COST HEADROOM     reported as R per trade, not dollars. Dollars scale with
                    lot size, so they say nothing about whether an edge
                    survives its own dealing costs. R per trade is what your
                    cost has to stay under.

  --halves N        re-runs the top N configurations on the first and second
                    half of the period SEPARATELY. This is the one that
                    matters: an edge present in both halves is a different
                    claim from one earned in a single stretch. It re-runs real
                    backtests, so it is slower and optional.

READ IT IN THIS ORDER: marginal effects first to see which settings the data
likes, then the top table to pick a config INSIDE that region, then --halves to
find out whether it survives being cut in two.
"""
from __future__ import annotations

import argparse
import os
import sys

import os
import sys

# The repo root is FOUND, not counted: this script sits two folders
# below it, and counting is what breaks when a script is moved.
sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))          # tools/
from _repo import ROOT                                   # noqa: E402
sys.path.insert(0, ROOT)                                 # noqa: E402

HERE = ROOT

#: axis columns that may exist in a results file. Only those actually present
#: AND actually varied get a table -- a sweep pinned to one session should not
#: print a one-row "by session" panel.
AXES = ["instrument", "session", "signal_timeframe", "orb_minutes",
        "news_mode", "risk_reward", "sl_mode", "max_trades_per_session",
        "breakeven", "direction", "sl_range_mult"]

CAP = {0: "ALL (no cap)", 1: "R (1 trade)", 2: "RR (2)", 3: "RRR (3)"}


def bar(v, lo, hi, w=20):
    if hi <= lo:
        return ""
    return "#" * max(int(round((v - lo) / (hi - lo) * w)), 0)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="tools/sweep_report.py",
        description="Rank a sweep's settings by what survives, not by what won.")
    p.add_argument("--in", dest="src", required=True,
                   help="sweep output folder, or the all_results.csv itself")
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--no-html", dest="html", action="store_false",
                   help="skip the HTML sweep report. It covers the WHOLE grid "
                        "— every axis, the distribution, the top table, the "
                        "plateau check and both halves — not just the winner.")
    p.add_argument("--report", action="store_true",
                   help="after --halves, build the full HTML report for the "
                        "best config that survived BOTH halves — not simply "
                        "the biggest total. Writes the same folder a single "
                        "backtest does: report, trades CSV, equity, journal.")
    p.add_argument("--halves", type=int, default=0, metavar="N",
                   help="re-run the top N on each half of the period "
                        "separately. Slower — it runs real backtests.")
    p.add_argument("--rank", default="total_r", choices=["total_r", "net_profit",
                                                         "profit_factor"],
                   help="total_r by default: with a stop-size axis in the grid "
                        "the dollar figures are not comparable across rows.")
    a = p.parse_args(argv)

    try:
        import pandas as pd
    except ImportError:
        print("pip install pandas", file=sys.stderr)
        return 2

    path = a.src if a.src.endswith(".csv") else \
        os.path.join(a.src, "_summary", "all_results.csv")
    if not os.path.exists(path):
        print(f"No results at {path}", file=sys.stderr)
        return 2
    df = pd.read_csv(path)
    if "max_trades_per_session" in df.columns:
        df["trade_cap"] = df["max_trades_per_session"].map(
            lambda c: CAP.get(int(c), str(c)))

    print("=" * 78)
    print(f"  SWEEP REPORT — {os.path.relpath(path, HERE)}")
    print("=" * 78)
    n = len(df)
    prof = int((df["total_r"] > 0).sum())
    print(f"  configurations        {n:,}")
    print(f"  profitable (total R)  {prof:,}  ({prof / n:.1%})")
    print(f"  median total R        {df['total_r'].median():+.1f}")
    print(f"  25th / 75th           {df['total_r'].quantile(.25):+.1f}"
          f" / {df['total_r'].quantile(.75):+.1f}")
    print(f"  best / worst          {df['total_r'].max():+.1f}"
          f" / {df['total_r'].min():+.1f}")
    print(f"  median trades         {df['trades'].median():,.0f}")
    if prof / n < 0.5:
        print("\n  Fewer than half the grid is profitable. Whatever wins here is")
        print("  swimming against the instrument, and deserves more suspicion.")

    print("\n" + "-" * 78)
    print("  MARGINAL EFFECT — median total R across every OTHER setting")
    print("-" * 78)
    for ax in AXES:
        col = "trade_cap" if ax == "max_trades_per_session" else ax
        if col not in df.columns or df[col].nunique() < 2:
            continue
        g = df.groupby(col).agg(med=("total_r", "median"),
                                win=("total_r", lambda s: (s > 0).mean()),
                                best=("total_r", "max"),
                                n=("total_r", "size")).sort_values(
            "med", ascending=False)
        lo, hi = g["med"].min(), g["med"].max()
        print(f"\n  {ax}")
        for k, r in g.iterrows():
            print(f"    {str(k):<16}{r['med']:>+8.1f}R median  "
                  f"{r['win']:>5.0%} profitable  best {r['best']:>+7.1f}R  "
                  f"{bar(r['med'], lo, hi)}")

    print("\n" + "-" * 78)
    print(f"  TOP {a.top} BY {a.rank.upper()}")
    print("-" * 78)
    t = df.sort_values(a.rank, ascending=False).head(a.top)
    print(f"  {'run_name':<50}{'n':>5}{'win%':>6}{'PF':>6}{'totR':>8}"
          f"{'R/trade':>9}{'dd%':>6}")
    for _, r in t.iterrows():
        rpt = r["total_r"] / r["trades"] if r["trades"] else 0
        print(f"  {r['run_name']:<50}{r['trades']:>5.0f}{r['win_rate']:>6.1f}"
              f"{r['profit_factor']:>6.2f}{r['total_r']:>+8.1f}{rpt:>9.3f}"
              f"{r['max_dd_pct']:>6.1f}")
    print("\n  R/trade is your COST HEADROOM: total cost per trade must stay")
    print("  below it or the edge is the broker's. It is lot-independent,")
    print("  which the dollar columns are not.")

    # A winner whose neighbours also win is a setting; one surrounded by losers
    # is a cell. Measured by holding every axis but one fixed and asking how
    # the immediate neighbours did.
    print("\n" + "-" * 78)
    print("  IS THE WINNER ON A PLATEAU?")
    print("-" * 78)
    best = df.loc[df[a.rank].idxmax()]
    axes = [c for c in AXES if c in df.columns and df[c].nunique() > 1]
    print(f"  {best['run_name']}   {best['total_r']:+.1f}R\n")
    print(f"  {'vary this axis':<24}{'siblings':>10}{'median R':>11}"
          f"{'% profitable':>14}")
    for ax in axes:
        mask = pd.Series(True, index=df.index)
        for other in axes:
            if other != ax:
                mask &= df[other] == best[other]
        sib = df[mask]
        if len(sib) < 2:
            continue
        print(f"  {ax:<24}{len(sib):>10}{sib['total_r'].median():>+11.1f}"
              f"{(sib['total_r'] > 0).mean():>13.0%}")
    print("\n  Siblings differ from the winner in ONE setting only. If most of")
    print("  them also make money, the winner sits on solid ground. If they do")
    print("  not, it is a single lucky cell and will not survive live.")

    hrows, chosen = [], None
    if a.halves:
        print("\n" + "-" * 78)
        print(f"  BOTH-HALVES TEST — re-running the top {a.halves}")
        print("-" * 78)
        hrows, chosen = halves(df, path, a)
    else:
        print("\n  Add --halves 40 for the test that matters: does it hold up")
        print("  when the period is cut in two?")

    if a.html:
        out = write_html(df, path, a, hrows, chosen)
        print(f"\n  Wrote {os.path.relpath(out, HERE)}")
        print("  That one covers EVERY configuration in the grid. The per-config")
        print("  HTML under backtest/<engine>/ covers only the chosen one.\n")
    return 0


def halves(df, path, a) -> int:
    """Re-run the top N on each half of the period separately.

    Real backtests, not a re-slice of the summary: the summary has one row per
    configuration for the whole period and cannot be split after the fact.
    """
    import json
    import pandas as pd
    sys.path.insert(0, HERE)
    from orb.runconfig import RunConfig                        # noqa: E402
    from orb.backtest import load_instrument_bars, make_clock, run_backtest
    from orb.logger import RbeaLogger                          # noqa: E402
    from orb.report import compute_stats                       # noqa: E402

    info = os.path.join(os.path.dirname(path), "run_info.json")
    meta = json.load(open(info)) if os.path.exists(info) else {}
    quiet = RbeaLogger(level=0)
    cand = df.sort_values(a.rank, ascending=False).head(a.halves)
    inst = str(cand.iloc[0].get("instrument", "") or "")
    engine = str(cand.iloc[0].get("engine", "orb") or "orb")

    rc = RunConfig.load(engine)
    if inst:
        rc.sweep["instruments"] = [inst]
    for k in ("start", "end"):
        if meta.get(k):
            rc.period[k] = meta[k]
    # Rebuild the grid from the RESULTS FILE, not from the engine config.
    # The config may well have moved since the sweep ran -- an axis added, a
    # list narrowed -- and a grid built from it would generate different run
    # names, match nothing, and report "0 of 0" as though every config had
    # failed. The file knows exactly which levels were swept; ask it.
    news_back = {"INCLUDE_NEWS": "include", "SKIP_NEWS": "skip"}
    be_back = {"off": "off"}
    over = {}
    for col, key, cast in (("session", "sessions", str),
                           ("signal_timeframe", "timeframes", str),
                           ("orb_minutes", "orb_minutes", int),
                           ("risk_reward", "risk_reward", float),
                           ("sl_mode", "sl_modes", str),
                           ("max_trades_per_session", "trade_caps", int),
                           ("sl_range_mult", "sl_range_mults", float)):
        if col in df.columns:
            over[key] = sorted({cast(x) for x in df[col].dropna().unique()})
    if "news_mode" in df.columns:
        over["news"] = sorted({news_back.get(str(x), str(x))
                               for x in df["news_mode"].dropna().unique()})
    if "breakeven" in df.columns:
        over["breakevens"] = sorted(
            {be_back.get(str(x), str(x).rstrip("R"))
             for x in df["breakeven"].dropna().unique()},
            key=lambda v: (v != "off", v))
    else:
        over["breakevens"] = ["off"]
    items = {i.run_name: i for i in rc.sweep_items(over)}
    missing = [n for n in cand["run_name"] if n not in items]
    if missing:
        print(f"  {len(missing)} of {len(cand)} run names could not be rebuilt "
              f"from the current config —")
        print(f"  e.g. {missing[0]}")
        print(f"  The engine config has changed since this sweep ran. Re-run "
              f"the sweep, or\n  point --in at a newer one.\n")
        if len(missing) == len(cand):
            return [], None
    app = items[next(iter(items))].cfg
    start, end = rc.period["start"], rc.period["end"]
    bars = load_instrument_bars(app, make_clock(app), start=start, end=end,
                                logger=quiet,
                                instruments=[inst] if inst else None)
    mid = bars[len(bars) // 2].time
    first = [b for b in bars if b.time < mid]
    second = [b for b in bars if b.time >= mid]
    print(f"  {start} .. {end}, split at {mid:%Y-%m-%d}")
    print(f"  {len(first):,} bars / {len(second):,} bars\n")
    print(f"  {'run_name':<48}{'H1 R':>8}{'H2 R':>8}{'worst':>8}  both?")
    rows = []
    for name in cand["run_name"]:
        it = items.get(name)
        if it is None:
            continue
        out = {"run_name": name}
        for lab, chunk in (("h1", first), ("h2", second)):
            try:
                st = compute_stats(run_backtest(it.cfg, chunk, quiet))
                out[lab] = st["total_r"]
                out[lab + "_n"] = st["total_trades"]
            except Exception:
                out[lab] = float("nan")
        both = out.get("h1", 0) > 0 and out.get("h2", 0) > 0
        out["both"] = both
        rows.append(out)
        print(f"  {name:<48}{out.get('h1', 0):>+8.1f}{out.get('h2', 0):>+8.1f}"
              f"{min(out.get('h1', 0), out.get('h2', 0)):>+8.1f}"
              f"  {'YES' if both else ''}")
    ok = [r for r in rows if r["both"]]
    print(f"\n  {len(ok)} of {len(rows)} profitable in BOTH halves")
    if rows:
        out = os.path.join(os.path.dirname(path), "halves.csv")
        pd.DataFrame(rows).to_csv(out, index=False)
        print(f"  Wrote {os.path.relpath(out, HERE)}")

    chosen = None
    if a.report:
        chosen = _report(ok or rows, items, bars, quiet, bool(ok))
    print("\n  Prefer a config that clears both halves over one with a bigger")
    print("  total. And note both halves sit inside ONE period — if that period")
    print("  is a single regime, this test cannot see past it.")
    return rows, chosen


def _bars(levels, lo, hi):
    """Diverging bars, laid out in HTML rather than drawn as an image.

    The report's own stylesheet stretches every <img> to full width, which is
    what made the first version's matplotlib panels look wrong. Bars built from
    elements scale with the page instead of being resampled, stay sharp at any
    zoom, and cost bytes in the tens rather than the tens of thousands.
    """
    span = (hi - lo) or 1.0
    zero = max(min((0 - lo) / span * 100, 100), 0)
    out = []
    for name, med, win, best, n in levels:
        if med >= 0:
            left, width = zero, med / span * 100
        else:
            left, width = (med - lo) / span * 100, -med / span * 100
        cls = "pos" if med > 0 else "neg"
        out.append(
            f'<div class="lvl"><span class="lname">{name}</span>'
            f'<span class="track"><i style="left:{left:.2f}%;'
            f'width:{max(width, .4):.2f}%" class="{cls}"></i>'
            f'<u style="left:{zero:.2f}%"></u></span>'
            f'<span class="lval {cls}">{med:+.1f}R</span>'
            f'<span class="lpct">{win:.0%}</span></div>')
    return "".join(out)


def _hist(values, width=880, height=110, bins=56):
    """The whole grid's total R as one strip. Inline SVG: no dependency, no
    resampling, and it survives being emailed."""
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    counts = [0] * bins
    for v in values:
        counts[min(int((v - lo) / span * bins), bins - 1)] += 1
    peak = max(counts) or 1
    bw = width / bins
    rects = []
    for i, c in enumerate(counts):
        h = c / peak * (height - 18)
        x = i * bw
        mid = lo + (i + .5) * span / bins
        rects.append(f'<rect x="{x:.1f}" y="{height - 18 - h:.1f}" '
                     f'width="{bw - 1:.1f}" height="{h:.1f}" '
                     f'fill="{"var(--pos)" if mid > 0 else "var(--neg)"}" '
                     f'opacity=".85"/>')
    zx = (0 - lo) / span * width
    return (f'<svg viewBox="0 0 {width} {height}" class="hist" '
            f'preserveAspectRatio="none">{"".join(rects)}'
            f'<line x1="{zx:.1f}" y1="0" x2="{zx:.1f}" y2="{height - 18}" '
            f'stroke="var(--ink)" stroke-width="1.2"/>'
            f'<text x="{zx:.1f}" y="{height - 5}" class="ht" '
            f'text-anchor="middle">0</text>'
            f'<text x="2" y="{height - 5}" class="ht">{lo:+.0f}R</text>'
            f'<text x="{width - 2}" y="{height - 5}" class="ht" '
            f'text-anchor="end">{hi:+.0f}R</text></svg>')


EXTRA_CSS = """
.lvl{display:flex;align-items:center;gap:10px;padding:3px 0;font-size:12.5px}
.lname{width:118px;flex:none;color:var(--ink)}
.track{position:relative;flex:1;height:15px;background:#f0f2f5;border-radius:3px}
.track i{position:absolute;top:0;bottom:0;border-radius:2px;display:block}
.track i.pos{background:var(--pos)}.track i.neg{background:var(--neg)}
.track u{position:absolute;top:-2px;bottom:-2px;width:1px;background:#c3c8cf}
.lval{width:58px;flex:none;text-align:right;font-variant-numeric:tabular-nums;
font-weight:600}
.lpct{width:42px;flex:none;text-align:right;color:var(--muted);
font-variant-numeric:tabular-nums}
.hist{width:100%;height:110px;display:block}
.ht{fill:var(--muted);font-size:10px}
.imp{float:right;font-weight:400;text-transform:none;letter-spacing:0;
color:var(--muted);font-size:12px}
.find{background:var(--card);border:1px solid var(--line);border-left:3px solid
var(--accent);border-radius:8px;padding:14px 18px;margin-bottom:10px}
.find b{color:var(--ink)}
.dead{border-left-color:var(--neg)}
h3{font-size:13px;margin:0 0 10px;text-transform:uppercase;letter-spacing:.03em;
color:var(--muted)}
a{color:var(--accent)}
"""


def write_html(df, path, a, hrows, chosen):
    """One page covering EVERY configuration in the grid.

    Organised by how much each setting MATTERS, not by the order the axes
    happen to appear in the file. An axis whose levels all score the same is
    telling you it is not a lever, and burying that under an axis that decides
    the whole result helps nobody -- so the panels are sorted by the spread
    between their best and worst level, and that spread is printed.
    """
    import html as H
    from orb.report import _CSS

    n = len(df)
    prof = int((df["total_r"] > 0).sum())
    inst = str(df.iloc[0].get("instrument", "") or "").upper()
    eng = str(df.iloc[0].get("engine", "orb") or "orb")

    # --- every axis, measured, then ranked by how much it moves the result --
    panels = []
    for ax_name in AXES:
        col = "trade_cap" if ax_name == "max_trades_per_session" else ax_name
        if col not in df.columns or df[col].nunique() < 2:
            continue
        g = df.groupby(col).agg(med=("total_r", "median"),
                                win=("total_r", lambda s: (s > 0).mean()),
                                best=("total_r", "max"),
                                n=("total_r", "size")).sort_values(
            "med", ascending=False)
        levels = [(H.escape(str(k)), r["med"], r["win"], r["best"], int(r["n"]))
                  for k, r in g.iterrows()]
        panels.append({"axis": ax_name, "levels": levels,
                       "impact": g["med"].max() - g["med"].min(),
                       "lo": g["med"].min(), "hi": g["med"].max(),
                       # "0% profitable" in a table is usually a rounded
                       # figure -- LONDON had ONE winner in 1,296 -- so the
                       # test is a share, not equality, and the sentence
                       # states the real count rather than the rounding.
                       "dead": [l for l in levels if l[2] < 0.02]})
    panels.sort(key=lambda p: -p["impact"])

    # --- the findings, in sentences -----------------------------------------
    finds = []
    if panels:
        t = panels[0]
        best, worst = t["levels"][0], t["levels"][-1]
        finds.append(
            f"<div class='find'><b>{H.escape(t['axis'])} decides more than "
            f"anything else here.</b> {best[0]} runs at {best[1]:+.1f}R median "
            f"against {worst[0]} at {worst[1]:+.1f}R — a spread of "
            f"{t['impact']:.1f}R. Pick this one first; the rest is tuning.</div>")
    for p in panels:
        for lv in p["dead"]:
            won = int(round(lv[2] * lv[4]))
            finds.append(
                f"<div class='find dead'><b>{lv[0]} does not work.</b> "
                + (f"Not one of its {lv[4]:,} configurations finished "
                   f"profitable." if won == 0 else
                   f"Only {won} of its {lv[4]:,} configurations finished "
                   f"profitable.")
                + " That is not a setting to optimise, it is one to leave "
                  "switched off.</div>")
    if len(panels) > 1:
        top, rest = panels[0], panels[1]
        if top["impact"] > rest["impact"] * 3:
            finds.append(
                f"<div class='find'><b>Everything else is refinement.</b> "
                f"{H.escape(top['axis'])} spans {top['impact']:.1f}R; no other "
                f"axis spans more than {rest['impact']:.1f}R. Get "
                f"{H.escape(top['axis'])} right and the remaining settings "
                f"adjust the result rather than decide it.</div>")
    flat = [p for p in panels if p["impact"] < 2.0]
    if flat:
        finds.append(
            "<div class='find'><b>"
            + ", ".join(H.escape(p["axis"]) for p in flat)
            + (" spans" if len(flat) == 1 else " span")
            + " under 2R.</b> Its levels are indistinguishable at this sample "
              "size, so a winner that depends on one of them is resting on "
              "noise rather than on the setting.</div>")
    finds.append(
        f"<div class='find{'' if prof / n >= .5 else ' dead'}'>"
        f"<b>{prof / n:.0%} of the grid is profitable.</b> "
        + ("Most ways of running this strategy on this instrument make money, "
           "so a winner is picking up something real."
           if prof / n >= .5 else
           "Fewer than half. Whatever wins here is swimming against the "
           "instrument, and deserves more suspicion than its own numbers "
           "suggest.") + "</div>")

    pan_html = "".join(
        f"<section class='card'><h3>{H.escape(p['axis'])}"
        f"<span class='imp'>spread {p['impact']:.1f}R</span></h3>"
        f"{_bars(p['levels'], p['lo'], p['hi'])}</section>" for p in panels)

    t = df.sort_values(a.rank, ascending=False).head(max(a.top, 25))
    trows = "".join(
        f"<tr><td>{H.escape(str(r['run_name']))}</td>"
        f"<td class='num'>{r['trades']:.0f}</td>"
        f"<td class='num'>{r['win_rate']:.1f}</td>"
        f"<td class='num'>{r['profit_factor']:.2f}</td>"
        f"<td class='num {'pos' if r['total_r'] > 0 else 'neg'}'>"
        f"{r['total_r']:+.1f}</td>"
        f"<td class='num'>{(r['total_r'] / r['trades'] if r['trades'] else 0):.3f}</td>"
        f"<td class='num'>{r['max_dd_pct']:.1f}</td>"
        f"<td class='num'>{r['net_profit']:+,.0f}</td></tr>"
        for _, r in t.iterrows())

    hblock = ""
    if hrows:
        ok = sum(1 for r in hrows if r.get("both"))
        rr = "".join(
            f"<tr><td>{H.escape(str(r['run_name']))}</td>"
            f"<td class='num {'pos' if r.get('h1', 0) > 0 else 'neg'}'>"
            f"{r.get('h1', 0):+.1f}</td>"
            f"<td class='num {'pos' if r.get('h2', 0) > 0 else 'neg'}'>"
            f"{r.get('h2', 0):+.1f}</td>"
            f"<td class='num'><b>{min(r.get('h1', 0), r.get('h2', 0)):+.1f}</b></td>"
            f"<td class='num'>{'YES' if r.get('both') else '—'}</td></tr>"
            for r in sorted(hrows, key=lambda x: -min(x.get('h1', 0),
                                                      x.get('h2', 0))))
        hblock = (
            f"<h2>Does it survive being cut in two?</h2>"
            f"<div class='card'><p class='muted'>Each configuration re-run on "
            f"the first and second half of the period separately. "
            f"<b>{ok} of {len(hrows)}</b> made money in both. Sorted by the "
            f"<b>worse</b> half: a configuration that earned everything in one "
            f"stretch has the same total as one that earned steadily, and only "
            f"the second is worth trading.</p>"
            f"<table><thead><tr><th>run_name</th><th class='num'>first half</th>"
            f"<th class='num'>second half</th><th class='num'>worse half</th>"
            f"<th class='num'>both?</th></tr></thead><tbody>{rr}</tbody>"
            f"</table></div>")

    cblock = ""
    if chosen:
        rel = os.path.relpath(chosen["html"], os.path.dirname(path))
        cblock = (
            f"<h2>Chosen configuration</h2><div class='card'>"
            f"<div style='font-size:16px;font-weight:600;margin-bottom:6px'>"
            f"{H.escape(chosen['name'])}</div>"
            f"<p class='muted'>First half {chosen['h1']:+.1f}R, second half "
            f"{chosen['h2']:+.1f}R. Chosen on the <b>weaker</b> half rather "
            f"than the bigger total.</p>"
            f"<p><a href='{H.escape(rel)}'>Open its full backtest report "
            f"&rarr;</a></p></div>")

    tiles = "".join(
        f"<div class='tile'><div class='k'>{k}</div>"
        f"<div class='v {c}'>{v}</div></div>"
        for k, v, c in (
            ("configurations", f"{n:,}", ""),
            ("profitable", f"{prof / n:.0%}",
             "pos" if prof / n >= .5 else "neg"),
            ("median", f"{df['total_r'].median():+.1f}R",
             "pos" if df["total_r"].median() > 0 else "neg"),
            ("best", f"{df['total_r'].max():+.1f}R", "pos"),
            ("worst", f"{df['total_r'].min():+.1f}R", "neg"),
            ("median trades", f"{df['trades'].median():,.0f}", "")))

    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sweep — {H.escape(inst or eng)}</title>{_CSS}<style>{EXTRA_CSS}</style>
</head><body><div class="wrap">
<h1>Parameter sweep — {H.escape(inst or eng)}</h1>
<p class="sub">{n:,} configurations · engine <b>{H.escape(eng)}</b> ·
every figure gross, before costs</p>

<h2>What this sweep says</h2>
{''.join(finds)}

<h2>The grid</h2>
<div class="grid">{tiles}</div>
<div class="card" style="margin-top:12px">
{_hist(df['total_r'].tolist())}
<p class="muted">Every configuration's total R. The vertical line is zero.
Mass sitting to the right means the instrument suits this strategy; a grid
straddling zero means your settings are doing the work, not the edge.</p>
</div>

<h2>Which settings matter</h2>
<p class="muted" style="margin:-4px 0 14px">For every level of every axis, the
median total R across <b>every combination of everything else</b> — so a level
that merely owns the single luckiest row cannot move it. Panels are ordered by
<b>spread</b>, the gap between an axis's best and worst level: the ones at the
top are the decisions that matter, the ones at the bottom are not worth
agonising over. The grey figure on the right of each row is the share of that
level's configurations that finished profitable.</p>
{pan_html}

<h2>Top configurations</h2>
<div class="card">
<p class="muted">Ranked by total R rather than money: with a stop-size axis in
the grid the dollar figures are not comparable across rows. <b>R/trade is your
cost headroom</b> — your total cost per trade has to stay below it, and unlike
dollars it does not move with lot size.</p>
<div class="scroll"><table><thead><tr><th>run_name</th>
<th class="num">trades</th><th class="num">win %</th><th class="num">PF</th>
<th class="num">total R</th><th class="num">R/trade</th>
<th class="num">max DD %</th><th class="num">net</th></tr></thead>
<tbody>{trows}</tbody></table></div></div>
{hblock}
{cblock}
<p class="muted" style="margin-top:30px">Generated by
<code>tools/sweep_report.py</code> from
<code>{H.escape(os.path.relpath(path, HERE))}</code>.</p>
</div></body></html>"""
    out = os.path.join(os.path.dirname(path), "sweep_report.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(doc)
    return out


def _report(rows, items, bars, quiet, survived):
    """Full HTML report for the best config that cleared both halves.

    Ranked by the WORSE half, not by the total. A config that made everything
    in one stretch and nothing in the other has the same total as one that
    earned steadily, and only the second is worth trading -- so the ranking
    should prefer the second. Sorting on the weaker half does that with no
    extra machinery.
    """
    from orb.backtest import run_backtest
    from orb.report import write_report

    print("\n" + "-" * 78)
    print("  FULL REPORT")
    print("-" * 78)
    if not survived:
        print("  NOTHING cleared both halves. Reporting the top row anyway so")
        print("  you can see what it looks like -- but it earned in one half")
        print("  and not the other, and that is not a configuration to trade.")
    best = max(rows, key=lambda r: min(r.get("h1", 0), r.get("h2", 0)))
    name = best["run_name"]
    print(f"  {name}")
    print(f"  H1 {best.get('h1', 0):+.1f}R   H2 {best.get('h2', 0):+.1f}R"
          f"   -> chosen on the WEAKER half, not the total\n")
    res = run_backtest(items[name].cfg, bars, quiet)
    paths = write_report(res, name=name)
    for k, v in paths.items():
        print(f"    {k:<14} {os.path.relpath(v, HERE)}")
    return {"name": name, "html": paths.get("html", ""),
            "h1": best.get("h1", 0), "h2": best.get("h2", 0)}


if __name__ == "__main__":
    raise SystemExit(main())
