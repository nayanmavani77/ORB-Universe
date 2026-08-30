#!/usr/bin/env python3
"""Walk-forward optimisation — fit on the past, trade the next stretch, repeat.

    python tools/walk_optimize.py --engine orb --fit 8w --step 2w

Optimise over the previous `--fit` window, take the best settings, trade them
through the next `--step` window, move on, and keep going to the end of the
data. Every recorded trade happens on data the choice never saw.

The settings it chooses BETWEEN are the ones in `optimize.yaml` — the same file
and the same `-p` flags `tools/optimize.py` uses, so a grid worth optimising is
a grid worth walking forward without rewriting it:

    python tools/walk_optimize.py --engine orb --fit 3m --step 2w \
        -p risk_reward=1,2,3 -p breakeven=off,1

Periods are `14d`, `2w`, `3m`, `1y` — days, weeks, calendar months, calendar
years. `--anchored` grows the fit window from the first day of data instead of
sliding it.

What it prints
--------------
    1. the walk-forward account — every out-of-sample window stitched together,
       with the same statistics the optimizer reports (net P&L, drawdown,
       profit factor, Sharpe, trades, longest streaks);
    2. the three controls it has to beat: the settings your config already has,
       the average of every combination in the grid, and the single best
       combination over the whole period WITH hindsight — the number a plain
       optimisation would have reported;
    3. window by window: what was chosen, what that choice made in the fit
       window, and what it then made out of sample;
    4. how often each setting landed on each value. A setting that keeps
       choosing the same value is describing the market; one that lands
       somewhere new every window is describing noise.

Cost
----
Each combination is run ONCE over the whole history and every window is a slice
of that record — exact here, because lots are fixed and sessions are
independent (see `orb/walkforward.py`). Twenty windows over a hundred
combinations costs a hundred backtests, not two thousand.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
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

sys.path.insert(0, ROOT)

import pandas as pd                                              # noqa: E402

from orb import optimize as opt                                  # noqa: E402
from orb import walkforward as wf                                # noqa: E402
from orb import wfreport                                         # noqa: E402
from orb.backtest import run_backtest                            # noqa: E402
from orb.logger import RbeaLogger                                # noqa: E402
from orb.outputs import sweep_dir                                # noqa: E402
from orb.report import trades_dataframe                          # noqa: E402
from orb.runconfig import RunConfig, available                   # noqa: E402

#: the same helpers tools/optimize.py uses, from the same place — this tool
#: has to describe the identical catalogue and load the identical bars
_rel = opt.rel_path
_show = opt.show_value
_load_bars = opt.load_bars

RULE = "=" * 100

_BARS = None
_ITEMS = None


# ==========================================================================
# Worker — one combination over the WHOLE history
# ==========================================================================
def _init_worker(engine, cfg_path, selection, start, end, data, instruments,
                 with_base):
    global _BARS, _ITEMS
    rc = RunConfig.load(engine, cfg_path)
    rc.period["start"], rc.period["end"] = start, end
    if data:
        rc.period["data"] = data
    _ITEMS = build_items(rc, selection, with_base)
    _BARS = _load_bars(rc, instruments, start, end)


def build_items(rc, selection, with_base: bool):
    """The grid, plus the config's own settings as the control arm.

    Built by one function so the parent and every worker agree on what index N
    means — the control arm has to sit at the same place in both lists.
    """
    items = opt.build_items(rc, opt.parse_selection(rc, selection))
    if with_base:
        base = opt.base_item(rc, items[0].instrument)
        if base.run_name not in {i.run_name for i in items}:
            items = items + [base]
    return items


def _run_one(idx: int):
    """One combination, whole history, trades kept.

    The TRADES come back, not a statistics row: the windows are slices of this
    record, and a row summarising the whole period cannot be sliced.
    """
    item = _ITEMS[idx]
    try:
        result = run_backtest(item.cfg, _BARS, RbeaLogger(level=0))
    except Exception as exc:                       # a bad combination, not a bug
        return idx, item.run_name, [], str(exc)[:200]
    return idx, item.run_name, result.trades, ""


# ==========================================================================
# Reporting
# ==========================================================================
def _fmt(value, pattern: str) -> str:
    if value is None or (isinstance(value, float) and value != value):
        return "-"
    if isinstance(value, float) and value in (float("inf"), float("-inf")):
        return "inf"
    try:
        return pattern.format(value)
    except (TypeError, ValueError):
        return str(value)


def metric_line(row) -> str:
    return (f"net {row['net_profit']:>12,.0f} | max DD "
            f"{row['max_dd_money']:>10,.0f} ({row['max_dd_pct']:>4.1f}%) | PF "
            f"{_fmt(row['profit_factor'], '{:>5.2f}')} | Sharpe "
            f"{_fmt(row['sharpe'], '{:>5.2f}')} | {row['trades']:>4.0f} trades "
            f"| win {row['win_rate']:>4.1f}% | max "
            f"{row['max_consec_wins']:.0f}W/{row['max_consec_losses']:.0f}L")


def print_headline(result, controls, top_k: int = 1) -> None:
    print("\n" + RULE)
    print("  WALK-FORWARD RESULT — every trade below is out of sample")
    print(RULE)
    print(f"  {'WALK FORWARD':<18} {metric_line(result.metrics)}")
    print("\n  the controls it has to beat")
    for label, row, _note in controls:
        print(f"  {label:<18} {metric_line(row)}")
    if top_k > 1:
        # Otherwise the comparison flatters the walk: K combinations book
        # roughly K times the trades of a control that runs one.
        print(f"\n  Not like for like: the walk trades {top_k} combinations at "
              f"once, the controls trade one.\n  Compare avg_r and the "
              f"drawdown, or re-run with --top-k 1.")
    print(RULE)


def print_windows(result) -> None:
    print("\n  WINDOW BY WINDOW")
    head = (f"  {'#':>3}  {'FIT WINDOW':<24}{'TEST WINDOW':<24}"
            f"{'CHOSEN':<46}{'FIT NET':>12}{'OOS NET':>12}{'TRADES':>8}")
    print(head)
    print("  " + "-" * (len(head) - 2))
    for step in result.steps:
        w = step.window
        fit = f"{w.fit_start:%Y-%m-%d}..{w.fit_end - _day():%Y-%m-%d}"
        test = f"{w.test_start:%Y-%m-%d}..{w.last_test_day:%Y-%m-%d}"
        if step.skipped:
            print(f"  {w.index:>3}  {fit:<24}{test:<24}"
                  f"{'— ' + step.skipped:<46}{'-':>12}{'-':>12}{'-':>8}")
            continue
        chosen = ", ".join(f"{k.replace('opt.', '')}={v}"
                           for k, v in step.params.items()) or step.picks[0]
        if len(step.picks) > 1:
            chosen = f"{len(step.picks)} best"
        print(f"  {w.index:>3}  {fit:<24}{test:<24}{chosen[:45]:<46}"
              f"{step.fit.get('net_profit', 0):>12,.0f}"
              f"{step.test['net_profit']:>12,.0f}"
              f"{step.test['trades']:>8.0f}")


def print_stability(result, of_set: bool = False) -> None:
    table = wf.stability(result.steps)
    if not table:
        return
    total = len(result.traded)
    note = "  (the best of each window's set)" if of_set else ""
    print(f"\n  WHAT WAS CHOSEN, AND HOW OFTEN   ({total} window(s) traded)"
          f"{note}")
    print("  a setting that keeps landing on one value is describing the "
          "market; one that moves\n  every window is describing the noise in "
          "its fit window")
    for key, counts in table.items():
        parts = ", ".join(
            f"{value} x{n}" for value, n in
            sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0]))))
        print(f"    {key:<28}{parts}")


def _day():
    from datetime import timedelta
    return timedelta(days=1)


# ==========================================================================
def main() -> int:
    global _BARS, _ITEMS
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--engine", "-e", default="orb")
    p.add_argument("--config", "-c", default=None,
                   help="an alternative config file for this engine")
    p.add_argument("--param", "-p", dest="params", action="append", default=[],
                   metavar="NAME=V1,V2",
                   help="one setting to choose between, repeatable. Overrides "
                        f"{opt.PLAN_FILE} for that setting.")
    p.add_argument("--list", "-l", action="store_true",
                   help="print every setting that can be optimised, and stop")
    p.add_argument("--plan", default=None, metavar="FILE",
                   help=f"read the settings from FILE instead of "
                        f"{opt.PLAN_FILE}")
    p.add_argument("--no-plan", action="store_true",
                   help=f"ignore {opt.PLAN_FILE} for this run")

    g = p.add_argument_group("the walk")
    g.add_argument("--fit", "-f", default=None, metavar="PERIOD",
                   help="how much history to optimise on: 14d, 2w, 3m, 1y "
                        "(default: 3m)")
    g.add_argument("--step", "-s", default=None, metavar="PERIOD",
                   help="how long to trade the chosen settings before "
                        "re-optimising (default: 2w)")
    g.add_argument("--anchored", action="store_true",
                   help="grow the fit window from the first day of data "
                        "instead of sliding it")
    g.add_argument("--select", default=None, metavar="RULE",
                   help="what 'best' means in the fit window (default: "
                        "avg_r). avg_r = biggest edge per trade; t_stat = "
                        "edge most likely to be real, not luck (mean R / sd "
                        "* sqrt(n), so more trades count for more); sharpe = "
                        "smoothest; net_profit = most money, NOT comparable "
                        "across a setting that changes trade size or stop "
                        "distance. Also total_r, profit_factor, "
                        "recovery_factor, win_rate")
    g.add_argument("--min-trades", type=int, default=None, metavar="N",
                   help="a combination needs this many trades in the fit "
                        "window to be eligible — without it a 2-trade fluke "
                        "wins every time (default: 5)")
    g.add_argument("--top-k", type=int, default=None, metavar="K",
                   help="trade the best K combinations together through each "
                        "test window (default: 1) — the usual defence against "
                        "one lucky pick carrying a window. Above 1 the "
                        "account holds K positions at once, so size each at "
                        "1/K to risk the same money")
    g.add_argument("--no-baseline", action="store_true",
                   help="skip the control run of your config's own settings")
    g.add_argument("--no-report", action="store_true",
                   help="skip the HTML report")

    g = p.add_argument_group("period and data")
    g.add_argument("--start", default=None)
    g.add_argument("--end", default=None)
    g.add_argument("--data", "-d", nargs="+", default=None)
    g.add_argument("--instruments", "-i", default=None, metavar="A,B")
    g.add_argument("--out", default=None)
    g.add_argument("--jobs", "-j", type=int,
                   default=max(1, (os.cpu_count() or 2) - 1))
    g.add_argument("--dry-run", action="store_true",
                   help="print the windows and the grid size, then stop")
    a = p.parse_args()

    if a.engine not in available():
        print(f"Unknown engine '{a.engine}'. Available: "
              f"{', '.join(available())}", file=sys.stderr)
        return 2
    rc = RunConfig.load(a.engine, a.config)
    if a.start:
        rc.period["start"] = a.start
    if a.end:
        rc.period["end"] = a.end
    if a.data:
        rc.period["data"] = a.data
    specs = opt.catalog(rc)

    if a.list:
        print()
        print(opt.describe_catalog(rc, specs))
        return 0

    # --- what to choose between ------------------------------------------
    raw: dict = {}
    plan = opt.Plan(path="")
    if not a.no_plan:
        try:
            plan = opt.read_plan(a.engine, a.plan)
        except ValueError as exc:
            print(f"{exc}", file=sys.stderr)
            return 2
        raw.update(plan.axes)
    for pair in a.params:
        if "=" not in pair:
            print(f"--param needs NAME=V1,V2 (got {pair!r})", file=sys.stderr)
            return 2
        key, _, values = pair.partition("=")
        raw[key.strip()] = values
    if a.instruments:
        raw["instrument"] = a.instruments
    if not raw:
        where = _rel(plan.path or opt.default_plan_path())
        print(f"Nothing to choose between. Fill in the '{a.engine}:' section "
              f"of {where}, or name the settings with -p.\n"
              f"    python tools/walk_optimize.py --engine {a.engine} --list",
              file=sys.stderr)
        return 2

    # The plan file may carry the walk itself, not just the grid — a flag beats
    # it, so one command can try a different step without editing the file.
    o = plan.options
    if a.fit is None:
        a.fit = str(o.get("fit") or "3m")
    if a.step is None:
        a.step = str(o.get("step") or "2w")
    if a.select is None:
        a.select = str(o.get("select") or "net_profit")
    # Caught here rather than in `rank`, where an unknown key reads as None,
    # sorts as -inf for every combination and quietly turns the whole walk
    # into the alphabetical tie-break. A silent wrong answer is worse than a
    # refusal.
    if a.select not in opt.HIGHER_IS_BETTER:
        print(f"--select {a.select!r} is not something to rank on. Choose "
              f"one of:\n    " + ", ".join(sorted(opt.HIGHER_IS_BETTER)),
              file=sys.stderr)
        return 2
    if a.min_trades is None:
        # `in`, not `or`: a file that deliberately says 0 must not silently get
        # this tool's default of 5 back.
        a.min_trades = int(o["min_trades"]) if "min_trades" in o else 5
    if a.top_k is None:
        a.top_k = int(o.get("top_k") or 1)
    if not a.anchored:
        a.anchored = bool(o.get("anchored"))
    if a.out is None and o.get("out_dir"):
        a.out = str(o["out_dir"])

    try:
        selection = opt.parse_selection(rc, raw)
        items = build_items(rc, selection, not a.no_baseline)
        wins = wf.windows(*rc.dates(), fit=a.fit, step=a.step,
                          anchored=a.anchored)
    except ValueError as exc:
        print(f"{exc}", file=sys.stderr)
        return 2

    start, end = rc.dates()
    instruments = opt.instruments_in(rc, selection)
    out = a.out or sweep_dir([a.engine], "walk_forward")
    axes = list(selection)
    grid = [i for i in items if i.run_name != "BASE"]

    print("\n" + RULE)
    print(f"  WALK-FORWARD OPTIMISER — {a.engine}")
    print(RULE)
    print(f"  config file    {_rel(rc.path)}")
    print(f"  settings from  "
          f"{_rel(plan.path) if plan.axes else 'the command line'}")
    print(f"  period         {start} .. {end}")
    if instruments:
        print(f"  instruments    {', '.join(instruments)}")
    print(f"  output         {out}/")
    print(f"\n  CHOOSING BETWEEN   {len(grid):,} combination(s)")
    for key in axes:
        shown = ", ".join(_show(specs[key], v) for v in selection[key])
        print(f"    {key:<28}{len(selection[key]):>3} value(s)   {shown}")
    print(f"\n  THE WALK")
    print(f"    fit on         {wf.span_label(a.fit)}"
          f"{' (anchored — the fit window grows)' if a.anchored else ''}")
    print(f"    then trade     {wf.span_label(a.step)}")
    print(f"    best means     highest {a.select}"
          f"{f', over {a.min_trades}+ trades' if a.min_trades else ''}")
    if a.top_k > 1:
        print(f"    trading        the best {a.top_k} together — the account "
              f"holds {a.top_k} positions at once")
    print(f"    windows        {len(wins)}, "
          f"{wins[0].test_start:%Y-%m-%d} .. {wins[-1].last_test_day:%Y-%m-%d} "
          f"out of sample")
    print(f"\n  {len(items):,} backtest(s) — each combination runs ONCE over "
          f"the whole period and every\n  window is a slice of its trades "
          f"(exact: lots are fixed, sessions are independent)")
    print(RULE)

    if a.dry_run:
        print("\n  Dry run — nothing executed. The windows are:\n")
        print(f"    {'#':>3}  {'FIT':<27}{'TEST':<27}")
        for w in wins:
            print(f"    {w.index:>3}  "
                  f"{f'{w.fit_start:%Y-%m-%d}..{w.fit_end - _day():%Y-%m-%d}':<27}"
                  f"{f'{w.test_start:%Y-%m-%d}..{w.last_test_day:%Y-%m-%d}':<27}")
        return 0

    # --- run every combination once --------------------------------------
    print("\n  Loading bars ...", flush=True)
    probe = _load_bars(rc, instruments, start, end)
    n_bars = len(probe)
    print(f"    {n_bars:,} bars  {probe[0].time:%Y-%m-%d} .. "
          f"{probe[-1].time:%Y-%m-%d}", flush=True)
    del probe

    trades_by_name, failures, done, t0 = {}, [], 0, time.time()
    init = (a.engine, a.config, {k: list(v) for k, v in selection.items()},
            start, end, rc.period.get("data"), instruments, not a.no_baseline)
    ctx = mp.get_context("spawn")
    with ctx.Pool(a.jobs, initializer=_init_worker, initargs=init) as pool:
        for idx, name, trades, error in pool.imap_unordered(
                _run_one, range(len(items)), chunksize=1):
            if name != items[idx].run_name:
                raise SystemExit(
                    f"Worker and parent built different grids — index {idx} is "
                    f"{items[idx].run_name!r} here but {name!r} in the worker. "
                    f"Do not trust these results.")
            trades_by_name[name] = trades
            if error:
                failures.append((name, error))
            done += 1
            if done % 10 == 0 or done == len(items):
                el = time.time() - t0
                print(f"  [{done:>5}/{len(items)}] {name[:52]:<52} "
                      f"{len(trades):>5} trades   elapsed {el/60:5.1f}m",
                      flush=True)

    # --- walk it ----------------------------------------------------------
    balance = rc.app.backtest.initial_balance
    names = [i.run_name for i in grid]
    params_by_name = {i.run_name: i.params for i in items}
    result = wf.walk(names, trades_by_name, wins, initial_balance=balance,
                     select=a.select, min_trades=a.min_trades, top_k=a.top_k,
                     params_by_name=params_by_name)

    # --- the controls, measured over the SAME out-of-sample span ----------
    oos_start, oos_end = wins[0].test_start, wins[-1].test_end
    # Each control carries a note saying what it IS, because a column of
    # numbers with a shouty label is exactly how "best in hindsight" gets
    # quoted later as though someone could have earned it.
    controls = []
    if not a.no_baseline and "BASE" in trades_by_name:
        controls.append(("YOUR CONFIG", wf.slice_metrics(
            wf.slice_trades(trades_by_name["BASE"], oos_start, oos_end),
            balance), "the settings your config already has"))
    # `fit_row`, not `slice_metrics`: BEST IN HINDSIGHT is ranked by the same
    # `--select` the walk used, and `t_stat` only exists on a fit row.
    per_name = {n: wf.fit_row(
        wf.slice_trades(trades_by_name.get(n, []), oos_start, oos_end), balance)
        for n in names}
    best_name = ""
    if per_name:
        average = {c: (sum(float(per_name[n][c] or 0) for n in names)
                       / len(names))
                   for c, _ in opt.METRICS}
        controls.append(("AVERAGE OF ALL", average,
                         "picking from the grid at random"))
        # The number a plain optimisation would have reported: the single best
        # combination over the whole span, chosen WITH hindsight. It is not
        # achievable — that is the point of printing it next to the walk.
        # The same eligibility rule the walk applied, so the control is not
        # allowed to win with a thin combination the walk could never pick.
        ranked = (wf.rank(names, per_name, a.select, a.min_trades)
                  or wf.rank(names, per_name, a.select))
        best_name = ranked[0]
        controls.append(("BEST IN HINDSIGHT", per_name[best_name],
                         f"{best_name} — chosen by looking at the answer"))

    print_headline(result, controls, a.top_k)
    print_windows(result)
    print_stability(result, a.top_k > 1)

    if per_name:
        gap = result.metrics["net_profit"] - per_name[best_name]["net_profit"]
        print(f"\n  BEST IN HINDSIGHT is {best_name}, picked by looking at the "
              f"answer — nobody could have")
        if gap < 0:
            print(f"  chosen it in advance. Walking forward came up "
                  f"{gap:,.0f} short of it, and that shortfall is\n"
                  f"  the part of a plain optimisation's result that was "
                  f"selection rather than edge.")
        else:
            print(f"  chosen it in advance. Walking forward beat it by "
                  f"{gap:+,.0f} — changing settings as the\n  market changed "
                  f"did better here than any single setting could have.")
    if failures:
        print(f"\n  {len(failures)} combination(s) failed and took no trades:")
        for name, error in failures[:5]:
            print(f"    {name}: {error}")

    # --- write it out -----------------------------------------------------
    summary = os.path.join(out, "_summary")
    os.makedirs(summary, exist_ok=True)
    rows = []
    for step in result.steps:
        row = step.window.row()
        row["chosen"] = ";".join(step.picks)
        row.update({f"chose_{k}": v for k, v in step.params.items()})
        row.update({f"fit_{k}": step.fit.get(k) for k, _ in opt.METRICS})
        row.update({f"oos_{k}": step.test.get(k) for k, _ in opt.METRICS})
        row["skipped"] = step.skipped
        rows.append(row)
    pd.DataFrame(rows).to_csv(os.path.join(summary, "windows.csv"), index=False)

    # The same frame the report renders: every trade with the window it fell
    # in and the settings that took it, so the CSV can be pivoted on them.
    oos, _lead = wfreport.oos_trades(result, balance)
    if not oos.empty:
        oos.to_csv(os.path.join(summary, "oos_trades.csv"), index=False)
        equity = oos[["exit_time", "net_profit"]].copy()
        equity["balance"] = balance + equity["net_profit"].cumsum()
        equity.to_csv(os.path.join(summary, "oos_equity.csv"), index=False)

    stab = wf.stability(result.steps)
    if stab:
        pd.DataFrame([{"setting": k, "value": v, "times_chosen": n}
                      for k, counts in stab.items()
                      for v, n in counts.items()]).to_csv(
            os.path.join(summary, "chosen_settings.csv"), index=False)

    with open(os.path.join(summary, "run_info.json"), "w",
              encoding="utf-8") as fh:
        json.dump({
            "engine": a.engine, "config": _rel(rc.path),
            "period": [start, end], "bars": n_bars,
            "fit": a.fit, "step": a.step, "anchored": bool(a.anchored),
            "select": a.select, "min_trades": a.min_trades, "top_k": a.top_k,
            "combinations": len(grid), "windows": len(wins),
            "out_of_sample": [str(oos_start), str(wins[-1].last_test_day)],
            "selection": {k: [specs[k].show(v) for v in vals]
                          for k, vals in selection.items()},
            "walk_forward": result.metrics,
            "controls": {label: row for label, row, _n in controls},
            "runner": "orb.backtest.run_backtest, sliced by orb/walkforward.py",
        }, fh, indent=2, default=str)

    if not a.no_report:
        report = wfreport.write_report(
            os.path.join(out, "report.html"),
            engine=a.engine, config_path=_rel(rc.path), period=(start, end),
            instruments=instruments, selection=selection, result=result,
            controls=controls, fit=a.fit, step=a.step, select=a.select,
            anchored=bool(a.anchored), min_trades=a.min_trades,
            top_k=a.top_k, combinations=len(grid),
            initial_balance=balance, currency=rc.app.symbol.currency,
            bars=n_bars, specs=specs)
        print(f"\n  REPORT  {_rel(report)}")

    print(f"\n  Wrote {os.path.join(_rel(summary), 'windows.csv')}, "
          f"oos_trades.csv, oos_equity.csv and chosen_settings.csv")
    print("  The out-of-sample equity curve is the only one of these numbers "
          "you could have earned.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
