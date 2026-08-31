#!/usr/bin/env python3
"""One walk-forward per engine and per symbol, then all of them on one account.

    python tools/walk_optimize_all.py --engine orb,orb_reverse -i gc,nq
    python tools/walk_optimize_all.py --engine orb,orb_reverse,pdh -i gc

WHY THIS EXISTS
`tools/walk_optimize.py` runs ONE walk. Give it two engines or two symbols and
they become axes of a single grid, so one window picks `instrument=gc` and the
next picks `instrument=nq` — the account switches markets every fortnight, and
what it reports is not "how did gold do" or "how did the Nasdaq do" but a
blend of the two that nobody would trade.

So this splits first and joins second:

    SPLIT   one independent walk per (engine x symbol) CELL. orb/gc chooses
            its settings from orb/gc's own history and nothing else. It can
            never borrow nq's fit window, and orb_reverse can never borrow
            orb's.
    JOIN    every cell's out-of-sample trades onto ONE account, ordered by
            exit time, and measure the drawdown of that.

The join is the point. Four cells each with a 12% drawdown do NOT give a 48%
drawdown, and they do not give 12% either — the answer depends on whether they
lose at the same time, and the only way to find out is to put them on one
balance and look. The combined report prints that number beside the sum of the
separate ones, so the diversification is a measurement rather than a hope.

WHAT IS SHARED, AND WHAT IS NOT
Every DECISION here is imported: the grid comes from `orb.optimize`, the
windows and the ranking from `orb.walkforward`, the per-cell page from
`orb.wfreport`. Only the loop over cells and the joining are new. A cell's
report is the same page `tools/walk_optimize.py` writes, because it is written
by the same function.

Like `tools/backtest_all.py`, this imports `pdh_engine`, so engines living
outside `orb/` are in scope. Nothing under `orb/` was edited to make that work.

WHAT IT COSTS
Every cell runs its own full grid, so the work is (cells x combinations)
backtests. Four cells against a 1,000-combination grid is 4,000 backtests.
Size it with --dry-run first.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import sys
import time
from typing import Dict, List, Sequence, Tuple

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

import pdh_engine                                            # noqa: E402,F401
import pandas as pd                                          # noqa: E402

from orb import optimize as opt                              # noqa: E402
from orb import portfolioreport                              # noqa: E402
from orb import walkforward as wf                            # noqa: E402
from orb import wfreport                                     # noqa: E402
from orb.backtest import run_backtest                        # noqa: E402
from orb.logger import RbeaLogger                            # noqa: E402
from orb.registry import names as registered                # noqa: E402
from orb.runconfig import RunConfig, available               # noqa: E402
from pdh_engine import NAME as PDH_NAME                      # noqa: E402
from pdh_engine.runner import CONFIG_PATH as PDH_CONFIG      # noqa: E402

RULE = "=" * 100

#: filled in each worker process by `_init_worker`
_BARS = None
_ITEMS = None


# ==========================================================================
# Worker — one combination of one cell, over the whole history
# ==========================================================================
def _init_worker(engine, cfg_path, selection, start, end, data, instrument,
                 with_base):
    """Rebuild the cell inside the worker.

    The pool uses the `spawn` start method, so a worker is a fresh interpreter
    that re-imports THIS module — which is why the `import pdh_engine` at the
    top has to live here and not in the caller. A worker that had not imported
    it would fail to resolve the `pdh` engine and every combination would come
    back empty with a confusing message.
    """
    global _BARS, _ITEMS
    rc = RunConfig.load(engine, cfg_path)
    rc.period["start"], rc.period["end"] = start, end
    if data:
        rc.period["data"] = data
    _ITEMS = build_items(rc, selection, with_base)
    _BARS = opt.load_bars(rc, [instrument] if instrument else None, start, end)


def build_items(rc, selection, with_base: bool):
    """The grid, plus the config's own settings as the control arm.

    One function for parent and worker so index N means the same combination
    in both — the control arm has to sit at the same place in each list.
    """
    items = opt.build_items(rc, opt.parse_selection(rc, selection))
    if with_base:
        base = opt.base_item(rc, items[0].instrument)
        if base.run_name not in {i.run_name for i in items}:
            items = items + [base]
    return items


def _run_one(idx: int):
    item = _ITEMS[idx]
    try:
        result = run_backtest(item.cfg, _BARS, RbeaLogger(level=0))
    except Exception as exc:                   # a bad combination, not a bug
        return idx, item.run_name, [], str(exc)[:200]
    return idx, item.run_name, result.trades, ""


# ==========================================================================
def config_for(engine: str) -> str:
    """Where an engine's config.yaml is.

    `orb/runconfig.py` looks under `orb/engines/<name>/`, which is right for
    the engines that live there and wrong for every engine that does not. The
    path is passed explicitly rather than by changing that rule, because
    changing it would mean editing `orb/`.
    """
    return PDH_CONFIG if engine == PDH_NAME else ""


def _config_exists(engine: str) -> bool:
    path = config_for(engine)
    return bool(path) and os.path.exists(path)


def cell_name(engine: str, instrument: str) -> str:
    return f"{engine}_{instrument}" if instrument else engine


# ==========================================================================
def run_cell(engine: str, instrument: str, a, out_root: str) -> Dict:
    """One independent walk-forward. Returns everything the join needs."""
    rc = RunConfig.load(engine, a.config or config_for(engine))
    if a.start:
        rc.period["start"] = a.start
    if a.end:
        rc.period["end"] = a.end
    if a.data:
        rc.period["data"] = a.data
    start, end = rc.dates()
    specs = opt.catalog(rc)

    raw: Dict[str, List] = {}
    plan = opt.Plan(path="")
    if not a.no_plan:
        plan = opt.read_plan(engine, a.plan)
        raw.update(plan.axes)
    for pair in a.params:
        if "=" not in pair:
            raise SystemExit(f"--param needs NAME=V1,V2 (got {pair!r})")
        key, _, values = pair.partition("=")
        raw[key.strip()] = values
    # The cell IS one symbol, so `instrument` stops being something to choose
    # between and becomes the thing being held fixed. Pinned after the plan so
    # a grid that lists several symbols cannot leak one cell into another.
    if instrument:
        raw["instrument"] = [instrument]
    if not raw:
        raise SystemExit(
            f"Nothing to choose between for {engine!r}. Fill in the "
            f"'{engine}:' section of {opt.rel_path(plan.path or opt.default_plan_path())}, "
            f"or name the settings with -p.")

    o = plan.options
    fit = a.fit or str(o.get("fit") or "3m")
    step = a.step or str(o.get("step") or "2w")
    select = a.select or str(o.get("select") or "avg_r")
    min_trades = (a.min_trades if a.min_trades is not None else
                  (int(o["min_trades"]) if "min_trades" in o else 5))
    top_k = a.top_k if a.top_k is not None else int(o.get("top_k") or 1)
    anchored = bool(a.anchored or o.get("anchored"))
    if select not in opt.HIGHER_IS_BETTER:
        raise SystemExit(
            f"--select {select!r} is not something to rank on. Choose one of:"
            f"\n    " + ", ".join(sorted(opt.HIGHER_IS_BETTER)))

    selection = opt.parse_selection(rc, raw)
    items = build_items(rc, selection, not a.no_baseline)
    wins = wf.windows(start, end, fit=fit, step=step, anchored=anchored)
    name = cell_name(engine, instrument)

    head = {"cell": name, "engine": engine, "instrument": instrument,
            "combinations": len(items), "windows": len(wins),
            "fit": fit, "step": step, "select": select,
            "min_trades": min_trades, "top_k": top_k, "anchored": anchored,
            "period": (start, end), "selection": selection, "specs": specs,
            "config": rc.path, "axes": list(selection)}
    if a.dry_run:
        return head

    print(f"\n  {name}  —  {len(items):,} backtest(s), {len(wins)} window(s)",
          flush=True)
    trades_by_name, failures, done, t0 = {}, [], 0, time.time()
    init = (engine, rc.path, {k: list(v) for k, v in selection.items()},
            start, end, rc.period.get("data"), instrument,
            not a.no_baseline)
    ctx = mp.get_context("spawn")
    with ctx.Pool(a.jobs, initializer=_init_worker, initargs=init) as pool:
        for idx, run_name, trades, error in pool.imap_unordered(
                _run_one, range(len(items)), chunksize=1):
            if run_name != items[idx].run_name:
                raise SystemExit(
                    f"Worker and parent built different grids for {name} — "
                    f"index {idx} is {items[idx].run_name!r} here but "
                    f"{run_name!r} in the worker. Do not trust these results.")
            trades_by_name[run_name] = trades
            if error:
                failures.append((run_name, error))
            done += 1
            if done % 25 == 0 or done == len(items):
                print(f"    [{done:>5}/{len(items)}] elapsed "
                      f"{(time.time() - t0) / 60:5.1f}m", flush=True)

    balance = rc.app.backtest.initial_balance
    names = [i.run_name for i in items if i.run_name != "BASE"]
    result = wf.walk(names, trades_by_name, wins, initial_balance=balance,
                     select=select, min_trades=min_trades, top_k=top_k,
                     params_by_name={i.run_name: dict(i.params)
                                     for i in items})

    oos_start = wins[0].test_start if wins else start
    oos_end = wins[-1].test_end if wins else end
    controls = []
    if not a.no_baseline and "BASE" in trades_by_name:
        controls.append(("YOUR CONFIG", wf.slice_metrics(
            wf.slice_trades(trades_by_name["BASE"], oos_start, oos_end),
            balance), "the settings your config already has"))
    per_name = {n: wf.fit_row(
        wf.slice_trades(trades_by_name.get(n, []), oos_start, oos_end),
        balance) for n in names}
    if per_name:
        controls.append(("AVERAGE OF ALL",
                         {c: sum(float(per_name[n][c] or 0) for n in names)
                          / len(names) for c, _ in opt.METRICS},
                         "picking from the grid at random"))
        ranked = (wf.rank(names, per_name, select, min_trades)
                  or wf.rank(names, per_name, select))
        controls.append(("BEST IN HINDSIGHT", per_name[ranked[0]],
                         f"{ranked[0]} — chosen by looking at the answer"))

    cell_out = os.path.join(out_root, name)
    os.makedirs(cell_out, exist_ok=True)
    report = ""
    if not a.no_report:
        report = wfreport.write_report(
            os.path.join(cell_out, "report.html"),
            engine=engine, config_path=opt.rel_path(rc.path),
            period=(start, end), instruments=[instrument] if instrument else [],
            selection=selection, result=result, controls=controls,
            fit=fit, step=step, select=select, anchored=anchored,
            min_trades=min_trades, top_k=top_k, combinations=len(items),
            initial_balance=balance,
            currency=rc.app.symbol.currency, specs=specs)

    frame, _lead = wfreport.oos_trades(result, balance)
    if not frame.empty:
        frame.insert(0, "cell", name)
        frame.to_csv(os.path.join(cell_out, "oos_trades.csv"), index=False)

    head.update({"result": result, "controls": controls, "metrics":
                 result.metrics, "balance": balance, "report": report,
                 "out": cell_out, "failures": failures,
                 "currency": rc.app.symbol.currency,
                 "oos": (oos_start, wins[-1].last_test_day if wins else end)})
    return head


# ==========================================================================
def combine(cells: Sequence[Dict], balance: float) -> Tuple[List, Dict]:
    """Every cell's out-of-sample trades on ONE account.

    Ordered by exit time, because that is the order the balance really moved
    in, and rebased onto a single starting balance rather than one per cell.
    The whole question is what happens when several cells are losing at the
    same moment; giving each its own capital would answer a different, easier
    question.

    Trades are tagged with the cell they came from BEFORE the merge, so the
    combined record can still be taken apart afterwards.
    """
    tagged = []
    for cell in cells:
        for trade in cell["result"].trades:
            clone = __import__("copy").copy(trade)
            clone.session_name = cell["cell"]
            tagged.append(clone)
    tagged.sort(key=lambda t: (t.exit_time, t.entry_time))
    return tagged, wf.slice_metrics(wf.rebase(tagged, balance), balance)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="walk_optimize_all.py",
        description="One walk-forward per engine and per symbol, then all of "
                    "them on one account.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--engine", "-e", default="orb",
                   help="comma separated: orb,orb_reverse,pdh")
    p.add_argument("--instruments", "-i", default=None, metavar="A,B",
                   help="comma separated symbols. Each becomes its OWN "
                        "walk-forward, never an axis of one grid")
    p.add_argument("--config", "-c", default=None,
                   help="one config file, for a single-engine run")
    p.add_argument("--param", "-p", dest="params", action="append", default=[],
                   metavar="NAME=V1,V2", help="override one grid axis")
    p.add_argument("--plan", default=None, metavar="FILE")
    p.add_argument("--no-plan", action="store_true")
    p.add_argument("--fit", "-f", default=None, metavar="PERIOD")
    p.add_argument("--step", "-s", default=None, metavar="PERIOD")
    p.add_argument("--anchored", action="store_true")
    p.add_argument("--select", default=None, metavar="RULE",
                   help="avg_r, t_stat, sharpe, net_profit, ...")
    p.add_argument("--min-trades", type=int, default=None, metavar="N")
    p.add_argument("--top-k", type=int, default=None, metavar="K")
    p.add_argument("--no-baseline", action="store_true")
    p.add_argument("--no-report", action="store_true")
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--data", "-d", nargs="+", default=None)
    p.add_argument("--out", default=None, metavar="DIR")
    p.add_argument("--jobs", "-j", type=int,
                   default=max(1, (os.cpu_count() or 2) - 1))
    p.add_argument("--dry-run", action="store_true",
                   help="size the work and list the cells, run nothing")
    a = p.parse_args(argv)

    engines = [e.strip() for e in str(a.engine).split(",") if e.strip()]
    # Checked against the REGISTRY, not `runconfig.available()`. That helper
    # asks "is there a config at orb/engines/<name>/config.yaml", which is
    # false for every engine living outside orb/ — it rejected `pdh` even
    # though this tool imports it and knows where its config is. An engine is
    # usable here if it is registered AND its config can be found.
    usable = [e for e in registered()
              if e in available() or _config_exists(e)]
    unknown = [e for e in engines if e not in usable]
    if unknown:
        print(f"Unknown engine(s) {', '.join(unknown)}. Available: "
              f"{', '.join(usable)}", file=sys.stderr)
        return 2
    instruments = [i.strip() for i in str(a.instruments or "").split(",")
                   if i.strip()] or [""]
    if a.config and len(engines) > 1:
        print("--config names ONE file; it cannot describe several engines.",
              file=sys.stderr)
        return 2

    out_root = a.out or os.path.join("backtest", "portfolio",
                                     "_".join(engines))
    cells_wanted = [(e, i) for e in engines for i in instruments]

    print(RULE)
    print("  WALK-FORWARD, ONE PER CELL")
    print(RULE)
    print(f"  engines        {', '.join(engines)}")
    print(f"  symbols        {', '.join(i or '(config default)' for i in instruments)}")
    print(f"  cells          {len(cells_wanted)} — each chooses its settings "
          f"from its OWN history only")
    print(f"  output         {out_root}/")

    heads = []
    for engine, instrument in cells_wanted:
        try:
            heads.append(run_cell(engine, instrument, a, out_root))
        except SystemExit as exc:
            print(f"\n  {cell_name(engine, instrument)}: {exc}",
                  file=sys.stderr)
            return 2

    total = sum(h["combinations"] for h in heads)
    print(f"\n  {total:,} backtest(s) in total across {len(heads)} cell(s)")
    for h in heads:
        print(f"    {h['cell']:<28}{h['combinations']:>6,} combos  "
              f"{h['windows']:>3} windows  fit {h['fit']}/step {h['step']}  "
              f"best = highest {h['select']}")
    print(RULE)
    if a.dry_run:
        print("\n  Dry run — nothing executed.")
        return 0

    traded = [h for h in heads if h.get("result") and h["result"].trades]
    if not traded:
        print("\n  No cell produced an out-of-sample trade.", file=sys.stderr)
        return 1

    balance = traded[0]["balance"]
    merged, metrics = combine(traded, balance)

    # --- the headline ----------------------------------------------------
    apart = sum(float(h["metrics"].get("max_dd_money") or 0) for h in traded)
    together = float(metrics.get("max_dd_money") or 0)
    print(f"\n{RULE}\n  ALL CELLS ON ONE ACCOUNT — the real combined result\n"
          f"{RULE}")
    print(f"  {'cell':<28}{'net':>12}{'total R':>10}{'trades':>8}"
          f"{'own maxDD':>12}{'own DD%':>9}")
    print("  " + "-" * 77)
    for h in traded:
        m = h["metrics"]
        print(f"  {h['cell']:<28}{m['net_profit']:>12,.0f}"
              f"{m['total_r']:>10.1f}{int(m['trades']):>8}"
              f"{m['max_dd_money']:>12,.0f}{m['max_dd_pct']:>8.1f}%")
    print("  " + "-" * 77)
    print(f"  {'COMBINED':<28}{metrics['net_profit']:>12,.0f}"
          f"{metrics['total_r']:>10.1f}{int(metrics['trades']):>8}"
          f"{together:>12,.0f}{metrics['max_dd_pct']:>8.1f}%")
    # With ONE cell there is nothing to combine: `apart` and `together` are
    # the same number by definition, and printing "0% MORE" beside them reads
    # as a finding when it is an identity.
    if apart and len(traded) > 1:
        saved = (1 - together / apart) * 100.0
        print(f"\n  Worst case if every cell had bottomed on the same day: "
              f"{apart:,.0f}")
        print(f"  What one account actually felt:                          "
              f"{together:,.0f}"
              f"   ({abs(saved):.0f}% {'shallower' if saved > 0 else 'DEEPER'})")
        if saved <= 0:
            print("  The cells lost together. There is no diversification "
                  "here to bank on.")

    # --- write it out -----------------------------------------------------
    os.makedirs(out_root, exist_ok=True)
    frame = wfreport.trades_frame(merged, balance)
    frame.to_csv(os.path.join(out_root, "combined_oos_trades.csv"),
                 index=False)
    equity = frame[["exit_time", "cell", "net_profit", "balance_after"]]
    equity.to_csv(os.path.join(out_root, "combined_equity.csv"), index=False)
    with open(os.path.join(out_root, "run_info.json"), "w",
              encoding="utf-8") as fh:
        json.dump({"cells": [{k: v for k, v in h.items()
                              if k in ("cell", "engine", "instrument",
                                       "combinations", "windows", "fit",
                                       "step", "select", "min_trades",
                                       "top_k", "anchored")}
                             | {"metrics": h["metrics"]} for h in traded],
                   "combined": metrics, "initial_balance": balance,
                   "sum_of_separate_drawdowns": apart,
                   "runner": "tools/walk_optimize_all.py"},
                  fh, indent=2, default=str)

    page = ""
    if not a.no_report:
        page = portfolioreport.write_report(
            os.path.join(out_root, "report.html"), cells=traded,
            merged=merged, metrics=metrics, initial_balance=balance,
            currency=traded[0]["currency"], out_root=out_root)
        print(f"\n  REPORT  {page}")
    print(f"  Wrote combined_oos_trades.csv, combined_equity.csv and "
          f"run_info.json in {out_root}/")
    for h in traded:
        print(f"    {h['cell']:<28}{h['out']}/report.html")
    return 0


if __name__ == "__main__":
    mp.freeze_support()
    raise SystemExit(main())
