#!/usr/bin/env python3
"""Optimise chosen settings — every combination, run and ranked.

    python tools/optimize.py --engine orb --list          what can be optimised
    python tools/optimize.py --engine orb --dry-run       size the grid
    python tools/optimize.py --engine orb                 run it

You choose which settings to vary. Everything else keeps the value your
engine's `config.yaml` gives it, so a run is "my configuration, with these two
knobs turned" rather than a fresh strategy built from defaults.

Where the settings come from — first of these that says anything:

  1. `optimize.yaml` at the project root, section `<engine>:`. This is the
     normal way: an optimisation is a thing you edit and re-run, not a command
     line you have to remember. `--plan FILE` reads a different one,
     `--no-plan` ignores it.
  2. `-p NAME=V1,V2` on the command line, repeatable. It OVERRIDES the file
     for that one setting, so trying a variation never means editing it.
  3. the interactive picker, when neither says anything and there is a
     terminal: a numbered list of every setting, what each is set to now, and
     the values it suggests.

Reading the output
------------------
Every combination is reported on the same row of statistics:

    trades  win%  net P&L  max DD  DD%  PF  Sharpe  expectancy  avg R
    max consecutive wins  max consecutive losses  recovery factor

and the full set — gross profit and loss, largest win and loss, long/short
split, commission, average duration, the money made and lost in the longest
streaks — goes to `all_results.csv`.

Two cautions the table cannot state for you:

* **Net P&L is not comparable across any axis that changes trade size or stop
  distance** — `lots`, and `sl_range_mult` on the reversal engine. Those rows
  risk different money per trade. `avg_r` and `total_r` are risk-normalised
  and are the honest comparison; `--sort avg_r` ranks by them.
* **The best row of a grid is the best row of a grid.** The more combinations
  you run the better the top row looks and the less it means. Take a promising
  setting to `tools/walk_forward.py` before believing it.

Results go to `backtest/<engine>/optimize/` unless `--out` says otherwise.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd                                              # noqa: E402

from orb import optimize as opt                                  # noqa: E402
from orb.backtest import (load_instrument_bars, make_clock,      # noqa: E402
                          run_backtest)
from orb.logger import RbeaLogger                                # noqa: E402
from orb.outputs import sweep_dir                                # noqa: E402
from orb.report import trades_dataframe                          # noqa: E402
from orb.runconfig import RunConfig, available                   # noqa: E402

RULE = "=" * 100


def _rel(path: str) -> str:
    """A path to print. Falls back to the absolute one.

    `os.path.relpath` RAISES on Windows when the two paths are on different
    drives, so a config on D: printed from a tool run on C: killed the run
    before it started — while formatting a banner line.
    """
    try:
        return os.path.relpath(path)
    except ValueError:
        return os.path.abspath(path)

_BARS = None
_ITEMS = None
_SAVE_TRADES = False


# ==========================================================================
# Worker
# ==========================================================================
def _init_worker(engine, cfg_path, selection, start, end, data, instruments,
                 save_trades):
    """Set up a worker process.

    Windows and macOS start workers with `spawn`, which does not inherit the
    parent's memory — a module global set in `main()` arrives as None here. So
    the worker rebuilds everything from arguments that are plain data: the
    selection is a dict of lists, and `build_items` is deterministic, so index
    N means the same configuration in the parent and in every worker. The
    parent checks that with every result it receives.
    """
    global _BARS, _ITEMS, _SAVE_TRADES
    _SAVE_TRADES = save_trades
    rc = RunConfig.load(engine, cfg_path)
    rc.period["start"], rc.period["end"] = start, end
    if data:
        rc.period["data"] = data
    _ITEMS = opt.build_items(rc, opt.parse_selection(rc, selection))
    _BARS = _load_bars(rc, instruments, start, end)


def _load_bars(rc, instruments, start, end):
    """Every bar the grid needs, loaded once.

    They must cover every instrument in the GRID, not just the first
    combination's: the bars are shared by all of them, and `MultiEngine` routes
    each bar to the session that trades it, so a run only ever sees its own
    market.
    """
    import copy
    app = copy.deepcopy(rc.app)
    app.backtest.dbn_paths = rc.data_paths()
    names = [n for n in (instruments or []) if n]
    if names and app.instruments:
        app.instruments = {n: rc.app.instruments[n] for n in names
                           if n in rc.app.instruments}
    return load_instrument_bars(
        app, make_clock(app), start=start, end=end,
        logger=RbeaLogger(level=0),
        instruments=(names if names and app.instruments else None))


def _run_one(idx: int):
    """One combination. Never raises: a configuration that fails is reported
    as a failed row, so the grid it belongs to is still the grid that was
    asked for."""
    item = _ITEMS[idx]
    try:
        result = run_backtest(item.cfg, _BARS, RbeaLogger(level=0))
    except Exception as exc:                       # a bad combination, not a bug
        row = item.row() | opt.empty_metrics() | {"error": str(exc)[:200]}
        return idx, row, None
    row = item.row() | opt.metrics(result) | {"error": ""}
    tdf = trades_dataframe(result.trades) if _SAVE_TRADES else None
    return idx, row, tdf


# ==========================================================================
# Choosing what to optimise
# ==========================================================================
def _show(spec, value):
    """One suggested value, as the picker prints it."""
    shown = spec.show(value)
    if isinstance(shown, float):
        return f"{shown:g}"
    return str(shown)


def _suggestions(spec) -> str:
    if not spec.values:
        return "(no default — give your own)"
    return ", ".join(_show(spec, v) for v in spec.values)


def print_catalog(rc, specs) -> None:
    """The numbered list of everything that can be optimised."""
    session = next(iter(rc.app.enabled_sessions()), rc.app.strategy)
    print(f"\n  SETTINGS AVAILABLE — {rc.engine}   "
          f"({_rel(rc.path)})")
    print("  " + "-" * 96)
    print(f"  {'#':>3}  {'SETTING':<28}{'NOW':<18}SUGGESTED VALUES")
    print("  " + "-" * 96)
    group = None
    for i, (key, spec) in enumerate(specs.items(), 1):
        if spec.group != group:
            group = spec.group
            print(f"  {'':>3}  {group.upper()}")
        now = spec.current(session, rc.app)
        now = f"{now:g}" if isinstance(now, float) else str(now)
        print(f"  {i:>3}  {key:<28}{now[:17]:<18}{_suggestions(spec)[:48]}")
    print("  " + "-" * 96)
    print("  Anything not chosen keeps the value your config file gives it.")


def _ask_line(prompt: str) -> str:
    """One typed line, or "" when there is nobody to type it.

    `isatty()` says a terminal is attached; it does not promise anyone is
    reading from it. A piped or closed stdin raises EOFError on the first
    prompt, and a traceback is the wrong way to say "nothing was chosen".
    """
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return ""


def ask(rc, specs) -> dict:
    """The interactive picker. Returns a raw selection (key -> list of text)."""
    print_catalog(rc, specs)
    keys = list(specs)
    while True:
        raw = _ask_line("\n  Which settings? numbers or names, comma "
                        "separated (or 'all', Enter to cancel): ")
        if not raw:
            return {}
        if raw.lower() in ("all", "*"):
            chosen = keys
            break
        chosen, bad = [], []
        for word in raw.replace(" ", ",").split(","):
            word = word.strip()
            if not word:
                continue
            if word.isdigit() and 1 <= int(word) <= len(keys):
                chosen.append(keys[int(word) - 1])
            elif word in specs:
                chosen.append(word)
            else:
                bad.append(word)
        if bad:
            print(f"  Not a setting: {', '.join(bad)}. "
                  f"Use the numbers or the names in the list above.")
            continue
        if chosen:
            break
        print("  Nothing chosen.")

    print("\n  Values for each — Enter accepts the suggestion.")
    selection: dict = {}
    for key in dict.fromkeys(chosen):               # de-duplicated, in order
        spec = specs[key]
        default = _suggestions(spec) if spec.values else ""
        while True:
            prompt = f"    {key:<28}[{default}]: " if default else \
                     f"    {key:<28}: "
            raw = _ask_line(prompt)
            text = raw or default
            if not text or text.startswith("("):
                print(f"      {key} has no default — type the values you want, "
                      f"comma separated.")
                continue
            try:
                opt.parse_selection(rc, {key: text})
            except ValueError as exc:
                print(f"      {exc}")
                continue
            selection[key] = text
            break
    return selection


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


def print_table(df: pd.DataFrame, axes, top: int, sort: str) -> None:
    """The ranked results, axis columns first."""
    if df.empty:
        print("\n  No results.")
        return
    widths = {a: max(len(a), int(df[a].astype(str).str.len().max())) + 2
              for a in axes if a in df.columns}
    head = f"  {'#':>4}  " + "".join(f"{a.upper():<{widths[a]}}" for a in axes
                                     if a in df.columns)
    for column in opt.TABLE_COLUMNS:
        label, width, _ = opt.FORMAT[column]
        head += f"{label:>{width}}"
    print("\n" + RULE)
    print(f"  RESULTS — {len(df):,} combination(s), best {min(top, len(df))} "
          f"by {sort}")
    print(RULE)
    print(head)
    print("  " + "-" * (len(head) - 2))
    for rank, (_, row) in enumerate(df.head(top).iterrows(), 1):
        line = f"  {rank:>4}  " + "".join(
            f"{str(row[a]):<{widths[a]}}" for a in axes if a in df.columns)
        for column in opt.TABLE_COLUMNS:
            _label, width, pattern = opt.FORMAT[column]
            line += f"{_fmt(row.get(column), pattern):>{width}}"
        print(line)
    print(RULE)


def _save_plan(path: str, engine: str, specs, selection) -> None:
    """Write this selection out so it can be run again.

    `.yaml` comes out in exactly the shape `optimize.yaml` uses — an engine
    section of lists — so it can be pasted straight in. Anything else is the
    JSON form. Values are written as the picker SHOWS them ("off", not None;
    INCLUDE_NEWS, not "on"), because that is the spelling this file's reader
    accepts back.
    """
    shown = {k: [specs[k].show(v) for v in vals]
             for k, vals in selection.items()}
    if not path.lower().endswith((".yaml", ".yml")):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"engine": engine, "params": shown}, fh, indent=2,
                      default=str)
        return

    def one(value) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return f"{value:g}"
        # quoted, because YAML reads a bare off/on/no/yes as a boolean
        return f'"{value}"'

    width = max(len(k) for k in shown) + 2
    lines = [f"# written by tools/optimize.py --save-plan",
             f"{engine}:"]
    for key, values in shown.items():
        lines.append(f"  {key + ':':<{width}} "
                     f"[{', '.join(one(v) for v in values)}]")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def by_axis(df: pd.DataFrame, axis: str) -> pd.DataFrame:
    """What one setting is worth on its own, averaged over everything else.

    The single most useful table in an optimisation: the best ROW may be a
    fluke of one combination, but a value that wins its own column across every
    other setting is a value the data actually likes.
    """
    g = df.groupby(axis)
    out = pd.DataFrame({
        "combinations": g.size(),
        "trades": g["trades"].sum(),
        "net_profit": g["net_profit"].sum(),
        "avg_net": g["net_profit"].mean(),
        "median_net": g["net_profit"].median(),
        "avg_r": g["avg_r"].mean(),
        "total_r": g["total_r"].sum(),
        "median_profit_factor": g["profit_factor"].median(),
        "avg_win_rate": g["win_rate"].mean(),
        "avg_sharpe": g["sharpe"].mean(),
        "worst_dd_pct": g["max_dd_pct"].max(),
        "max_consec_losses": g["max_consec_losses"].max(),
        "profitable": g["net_profit"].apply(lambda x: int((x > 0).sum())),
    })
    return out.sort_values("total_r", ascending=False)


def write_outputs(out: str, df: pd.DataFrame, axes, info: dict) -> str:
    summary = os.path.join(out, "_summary")
    os.makedirs(summary, exist_ok=True)
    df.to_csv(os.path.join(summary, "all_results.csv"), index=False)
    for axis in axes:
        if axis in df.columns and df[axis].nunique() > 1:
            by_axis(df, axis).to_csv(
                os.path.join(summary, f"by_{axis.replace('.', '_')}.csv"))
    with open(os.path.join(summary, "run_info.json"), "w",
              encoding="utf-8") as fh:
        json.dump(info, fh, indent=2, default=str)
    return summary


# ==========================================================================
def main() -> int:
    global _BARS, _ITEMS, _SAVE_TRADES
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--engine", "-e", default="orb",
                   help="which engine to optimise (default: %(default)s)")
    p.add_argument("--config", "-c", default=None,
                   help="an alternative config file for this engine")
    p.add_argument("--param", "-p", dest="params", action="append", default=[],
                   metavar="NAME=V1,V2",
                   help="one setting to optimise, repeatable. "
                        "e.g. -p risk_reward=1,2,3 -p session=LONDON,NEW_YORK")
    p.add_argument("--list", "-l", action="store_true",
                   help="print every setting that can be optimised, and stop")
    p.add_argument("--dry-run", action="store_true",
                   help="print the combinations and the count, then stop")
    p.add_argument("--yes", "-y", action="store_true",
                   help="do not ask for confirmation before running")
    p.add_argument("--jobs", "-j", type=int,
                   default=max(1, (os.cpu_count() or 2) - 1),
                   help="worker processes (default: %(default)s)")
    p.add_argument("--plan", default=None, metavar="FILE",
                   help=f"read the settings from FILE instead of "
                        f"{opt.PLAN_FILE} (.yaml or .json)")
    p.add_argument("--no-plan", action="store_true",
                   help=f"ignore {opt.PLAN_FILE} for this run")
    p.add_argument("--save-plan", default=None, metavar="FILE",
                   help=f"write this selection to FILE — .yaml comes out ready "
                        f"to paste into {opt.PLAN_FILE}, anything else is JSON")

    g = p.add_argument_group("period and data")
    g.add_argument("--start", default=None)
    g.add_argument("--end", default=None)
    g.add_argument("--data", "-d", nargs="+", default=None)
    g.add_argument("--instruments", "-i", default=None, metavar="A,B",
                   help="which instruments the grid covers. Same as "
                        "-p instrument=A,B — each gets the WHOLE grid.")
    g.add_argument("--out", default=None, help="where results are written")
    g.add_argument("--trades", action="store_true", default=None,
                   help="write a trades CSV per combination")

    # These default to None, not to a value, so the plan file's own setting can
    # be told apart from "the flag was not given".
    g = p.add_argument_group("what to show")
    g.add_argument("--sort", default=None,
                   help="rank by this metric (default: net_profit). Any "
                        "column of all_results.csv, e.g. avg_r, sharpe, "
                        "profit_factor, max_dd_money")
    g.add_argument("--top", type=int, default=None,
                   help="how many rows to print (default: 25)")
    g.add_argument("--min-trades", type=int, default=None,
                   help="hide combinations with fewer trades than this — a "
                        "three-trade configuration can top any ranking")
    a = p.parse_args()

    known = available()
    if a.engine not in known:
        print(f"Unknown engine '{a.engine}'. Available: {', '.join(known)}",
              file=sys.stderr)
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
        print_catalog(rc, specs)
        print("\n  Optimise some of them:\n"
              f"    python tools/optimize.py --engine {a.engine} "
              f"-p risk_reward=1,2,3 -p breakeven=off,1\n")
        return 0

    # --- the selection ---------------------------------------------------
    # Three sources, each overriding the one before it: the plan file, then
    # -p on the command line. A flag beats the file, so trying one variation
    # never means editing it.
    raw: dict = {}
    plan = opt.Plan(path="")
    if not a.no_plan:
        try:
            plan = opt.read_plan(a.engine, a.plan)
        except ValueError as exc:
            print(f"{exc}", file=sys.stderr)
            return 2
        if a.plan and plan.empty:
            print(f"{_rel(plan.path)} says nothing about the '{a.engine}' "
                  f"engine.", file=sys.stderr)
            return 2
        if plan.axes:
            # Checked on its own, before the command line is merged in, so a
            # typo in the file is reported as a mistake IN THE FILE, naming it.
            try:
                opt.parse_selection(rc, plan.axes, where=_rel(plan.path))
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
    o = plan.options
    if a.sort is None:
        a.sort = str(o.get("sort") or "net_profit")
    if a.top is None:
        a.top = int(o.get("top") or 25)
    if a.min_trades is None:
        a.min_trades = int(o.get("min_trades") or 0)
    if a.trades is None:
        a.trades = bool(o.get("save_trades"))
    if a.out is None and o.get("out_dir"):
        a.out = str(o["out_dir"])

    if not raw:
        if not sys.stdin.isatty():
            where = _rel(plan.path or opt.default_plan_path())
            print(f"Nothing to optimise. Fill in the '{a.engine}:' section of "
                  f"{where}, name the settings with -p, or run this in a "
                  f"terminal to pick them interactively.\n"
                  f"    python tools/optimize.py --engine {a.engine} --list",
                  file=sys.stderr)
            return 2
        raw = ask(rc, specs)
        if not raw:
            print("\n  Cancelled — nothing run.")
            return 0

    try:
        selection = opt.parse_selection(rc, raw)
        items = opt.build_items(rc, selection)
    except ValueError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 2

    start, end = rc.dates()
    instruments = opt.instruments_in(rc, selection)
    out = a.out or sweep_dir([a.engine], "optimize")
    axes = [k for k in selection]

    print("\n" + RULE)
    print(f"  OPTIMIZER — {a.engine}")
    print(RULE)
    print(f"  config file    {_rel(rc.path)}")
    source = "the command line" if not plan.axes else _rel(plan.path)
    if plan.axes and a.params:
        source += " + the command line"
    print(f"  settings from  {source}")
    print(f"  period         {start} .. {end}")
    print(f"  clock          {rc.app.server_timezone or ''}"
          f"{'' if rc.app.server_timezone else f'UTC{rc.app.server_utc_offset_hours:+g}'}")
    if instruments:
        print(f"  instruments    {', '.join(instruments)}")
    enabled = sorted({(s.instrument or "") for s in rc.app.enabled_sessions()}
                     - {""})
    if "instrument" not in selection and len(enabled) > 1:
        # Every combination is a single-session run, so it trades ONE market.
        # Which one is a real choice, and the config cannot make it for you.
        print(f"                 the config enables sessions on "
              f"{', '.join(enabled)}; this grid trades {instruments[0]}. "
              f"Add -p instrument={','.join(enabled)} to cover them all.")
    print(f"  output         {out}/")
    print("\n  OPTIMISING")
    for key in axes:
        spec = specs[key]
        shown = ", ".join(_show(spec, v) for v in selection[key])
        print(f"    {key:<28}{len(selection[key]):>3} value(s)   {shown}")
    print("\n  HELD AT THE CONFIG'S OWN VALUES")
    seed = opt.base_session(rc, instruments[0] if instruments else "")
    moved = opt.shadowed(selection)
    held = []
    for key, spec in specs.items():
        if key in selection or key in moved:
            continue
        value = spec.current(seed, rc.app)
        value = f"{value:g}" if isinstance(value, float) else str(value)
        held.append(f"{key}={value}")
    for i in range(0, len(held), 3):
        print("    " + "".join(f"{h:<34}" for h in held[i:i + 3]).rstrip())
    n = len(items)
    print(f"\n  {n:,} combination(s)   "
          f"~{n * 4 / max(1, a.jobs) / 60:.0f} min on {a.jobs} core(s)")
    print(RULE)

    if a.save_plan:
        _save_plan(a.save_plan, a.engine, specs, selection)
        print(f"\n  Selection written to {a.save_plan}")
        if a.save_plan.lower().endswith((".yaml", ".yml")):
            print(f"  Paste it into {opt.PLAN_FILE} to make it the default, "
                  f"or run it with --plan {a.save_plan}")
        else:
            print(f"  Re-run it with --plan {a.save_plan}")

    if a.dry_run:
        print("\n  Dry run — nothing executed. The combinations are:")
        for item in items[:40]:
            print(f"    {item.run_name}")
        if n > 40:
            print(f"    ... and {n - 40:,} more")
        return 0
    if not a.yes and sys.stdin.isatty():
        if _ask_line(f"\n  Run {n:,} backtest(s)? [Y/n] ").lower() \
                in ("n", "no"):
            print("  Cancelled — nothing run.")
            return 0

    # --- run -------------------------------------------------------------
    _SAVE_TRADES = bool(a.trades)
    print("\n  Loading bars ...", flush=True)
    probe = _load_bars(rc, instruments, start, end)
    n_bars, first, last = len(probe), probe[0].time, probe[-1].time
    del probe
    print(f"    {n_bars:,} bars  {first:%Y-%m-%d %H:%M} .. {last:%Y-%m-%d %H:%M}"
          f"  (session time)")
    print(f"    each of the {a.jobs} worker(s) loads its own copy: "
          f"~{n_bars * 550 / 1e6:.0f} MB each — lower -j if RAM is tight\n",
          flush=True)

    os.makedirs(out, exist_ok=True)
    trades_dir = os.path.join(out, "trades")
    if _SAVE_TRADES:
        os.makedirs(trades_dir, exist_ok=True)

    rows, done, t0 = [], 0, time.time()
    init = (a.engine, a.config, {k: list(v) for k, v in selection.items()},
            start, end, rc.period.get("data"), instruments, _SAVE_TRADES)
    ctx = mp.get_context("spawn")
    with ctx.Pool(a.jobs, initializer=_init_worker, initargs=init) as pool:
        for idx, row, tdf in pool.imap_unordered(_run_one, range(n),
                                                 chunksize=1):
            if row["run_name"] != items[idx].run_name:
                raise SystemExit(
                    "Worker and parent built different grids — index "
                    f"{idx} is {items[idx].run_name!r} here but "
                    f"{row['run_name']!r} in the worker. Do not trust these "
                    "results.")
            rows.append(row)
            if tdf is not None and not tdf.empty:
                tdf.to_csv(os.path.join(trades_dir,
                                        f"{items[idx].run_name}.csv"),
                           index=False)
            done += 1
            if done % 10 == 0 or done == n:
                elapsed = time.time() - t0
                eta = elapsed / done * (n - done)
                print(f"  [{done:>5}/{n}] {row['run_name'][:52]:<52} "
                      f"net {row['net_profit']:>12,.0f}   "
                      f"elapsed {elapsed/60:5.1f}m  eta {eta/60:5.1f}m",
                      flush=True)

    # --- report ----------------------------------------------------------
    df = pd.DataFrame(rows)
    failed = df[df["error"].astype(bool)] if "error" in df.columns \
        else df.iloc[0:0]
    if df["error"].eq("").all():
        df = df.drop(columns=["error"])

    if a.sort not in df.columns:
        print(f"\n  '{a.sort}' is not a result column — ranking by net_profit "
              f"instead. Columns: {', '.join(c for c, _ in opt.METRICS)}")
        a.sort = "net_profit"
    df = df.sort_values(a.sort,
                        ascending=a.sort not in opt.HIGHER_IS_BETTER)

    summary = write_outputs(out, df, axes, {
        "engine": a.engine, "config": _rel(rc.path),
        "period": [start, end], "bars": n_bars, "combinations": n,
        "instruments": instruments,
        "selection": {k: [specs[k].show(v) for v in vals]
                      for k, vals in selection.items()},
        "sorted_by": a.sort, "elapsed_min": round((time.time() - t0) / 60, 2),
        "runner": "orb.backtest.run_backtest via orb/optimize.py",
    })

    shown = df[df["trades"] >= a.min_trades] if a.min_trades else df
    if a.min_trades and len(shown) < len(df):
        print(f"\n  {len(df) - len(shown):,} combination(s) hidden: fewer than "
              f"{a.min_trades} trades.")
    print_table(shown, axes, a.top, a.sort)

    for axis in axes:
        if axis in df.columns and df[axis].nunique() > 1:
            print(f"\n  BY {axis.upper()}   "
                  f"(every other setting averaged over; ranked by total_r)")
            print(by_axis(df, axis).round(2).to_string())

    if not failed.empty:
        print(f"\n  {len(failed):,} combination(s) failed and are reported as "
              f"zero rows:")
        for _, row in failed.head(5).iterrows():
            print(f"    {row['run_name']}: {row['error']}")

    if not shown.empty:
        best = shown.iloc[0]
        print(f"\n  BEST BY {a.sort.upper()}: {best['run_name']}")
        print("    " + " | ".join(
            f"{k}={best[k]}" for k in axes if k in shown.columns))
        print(f"    net {best['net_profit']:,.0f} | max DD "
              f"{best['max_dd_money']:,.0f} ({best['max_dd_pct']:.1f}%) | PF "
              f"{_fmt(best['profit_factor'], '{:.2f}')} | Sharpe "
              f"{_fmt(best['sharpe'], '{:.2f}')} | {best['trades']:.0f} trades "
              f"| max {best['max_consec_wins']:.0f}W / "
              f"{best['max_consec_losses']:.0f}L in a row")
    print(f"\n  Wrote {os.path.join(_rel(summary), 'all_results.csv')} "
          f"and the by-setting tables.")
    print("  Net P&L is not comparable across `lots` or a stop-distance axis; "
          "compare avg_r there.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
