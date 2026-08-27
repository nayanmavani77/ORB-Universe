#!/usr/bin/env python3
"""Backtest ANY engine, or several at once — including the ones outside `orb/`.

    python tools/backtest_all.py --engine orb -i gc
    python tools/backtest_all.py --engine pdh -i gc --start 2026-01-01 --end 2026-08-13
    python tools/backtest_all.py --engine orb,orb_reverse,pdh -i gc

Named for what it DOES, not for one engine. It is `tools/backtest.py` with one
extra line at the top — it imports `pdh_engine`, which registers that engine —
so `--engine orb` here behaves exactly as `tools/backtest.py` does.

Nothing under `orb/` was edited to make that work, which is why the original
`tools/backtest.py` still cannot see `pdh` at all. That is the isolation, not a
gap: use this script when you want the extra engines in scope, and the original
when you want to be certain they are not.

Every flag `tools/backtest.py` accepts works here — the parser is the same one,
built by `orb/cli.py` from the config schema.

  -i / --instruments   WITHOUT IT, EVERY ENABLED CELL RUNS. The configs enable
                       gold and Nasdaq sessions, so a run with no `-i` opens
                       two instruments on one account and mixes them into one
                       equity curve. `-i gc` prunes it to gold.
"""
from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import pdh_engine                                                # noqa: E402,F401
from orb.backtest import (load_instrument_bars, make_clock,      # noqa: E402
                          run_backtest)
from orb.cli import apply_options, build_parser                  # noqa: E402
from orb.logger import RbeaLogger, parse_log_level               # noqa: E402
from orb.report import compute_stats, write_report               # noqa: E402
from orb.runconfig import merged_dates                           # noqa: E402
from pdh_engine.runner import (engines, load_configs,            # noqa: E402
                               merged_app, parse_engines)

ENGINE_DEST = "opt_strategy__engine"

EPILOG = """
examples:
  python tools/backtest_all.py --engine orb -i gc
  python tools/backtest_all.py --engine pdh -i gc --start 2026-01-01 --end 2026-08-13
  python tools/backtest_all.py --engine orb,orb_reverse,pdh -i gc

Every engine's settings live in its own config.yaml:
  orb          orb/engines/orb/config.yaml
  orb_reverse  orb/engines/orb_reverse/config.yaml
  pdh          pdh_engine/config.yaml
"""


def execute(app, name, out, start, end, level) -> int:
    """Load the bars, run, report.

    A copy of the same eight steps `tools/backtest.py` performs, kept here so
    that file does not have to be imported or edited. It calls only public
    library functions — the work is all in `orb.backtest` and `orb.report`.
    """
    os.makedirs(out, exist_ok=True)
    app.backtest.out_dir = out
    app.backtest.report_name = name
    log_path = os.path.join(out, f"{name}_journal.log")
    if os.path.exists(log_path):
        os.remove(log_path)
    for session in app.enabled_sessions():
        session.log_file = log_path
    app.strategy.log_file = log_path

    print("Loading bars ...")
    bars = load_instrument_bars(app, make_clock(app), start=start, end=end,
                                logger=RbeaLogger(level=0))
    print(f"  {len(bars):,} bars  {bars[0].time:%Y-%m-%d %H:%M} .. "
          f"{bars[-1].time:%Y-%m-%d %H:%M}  (New York time)\n")

    log = RbeaLogger(level=parse_log_level(level), file_path=log_path,
                     show_time=True)
    result = run_backtest(app, bars, logger=log)
    log.close()

    stats = compute_stats(result)
    write_report(result)

    print("=" * 68)
    print(f"  {name}")
    print("=" * 68)
    for key in ("total_trades", "wins", "losses", "win_rate", "net_profit",
                "profit_factor", "expectancy", "max_dd_money", "max_dd_pct",
                "avg_r", "total_r", "recovery_factor"):
        value = stats[key]
        print(f"  {key:<18} {value:>14,.2f}" if isinstance(value, (int, float))
              else f"  {key:<18} {value:>14}")
    by_session = {}
    for t in result.trades:
        by_session.setdefault(t.session_name, [0, 0.0])
        by_session[t.session_name][0] += 1
        by_session[t.session_name][1] += t.net_profit
    if len(by_session) > 1:
        print("\n  per session")
        for sname, (n, net) in sorted(by_session.items()):
            print(f"  {(sname or 'MAIN'):<18} {n:>5} trade(s)  {net:>14,.2f}")
    print(f"\n  Report, trades CSV and journal in {out}/")
    return 0


def main(argv=None) -> int:
    p = build_parser("tools/backtest_all.py",
                     "Backtest any engine, or several at once", EPILOG)
    g = p.add_argument_group("Run")
    g.add_argument("--instruments", "-i", default=None, metavar="A,B",
                   help="trade only these instruments this run. WITHOUT THIS "
                        "every enabled cell runs, which mixes gold and Nasdaq "
                        "into one equity curve.")
    g.add_argument("--start", default=None)
    g.add_argument("--end", default=None)
    # --data, --out and --log-level already exist on the shared parser
    # (`orb/cli.py` builds them from the config schema), so they are NOT
    # re-declared here — argparse refuses a duplicate option string.
    g.add_argument("--show", action="store_true",
                   help="print the resolved sessions and stop")
    g.add_argument("--set", dest="overrides", action="append", default=[],
                   metavar="PATH=VALUE")
    a = p.parse_args(argv)

    try:
        names = parse_engines(getattr(a, ENGINE_DEST, None))
        configs = load_configs(names)
        app = merged_app(names)
        setattr(a, ENGINE_DEST, None)
        app = apply_options(app, a)
        app.validate_sessions()
    except (ValueError, FileNotFoundError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if a.instruments:
        app.select_instruments(a.instruments)
    start, end = merged_dates(configs)
    start = a.start or start
    end = a.end or end
    level = getattr(a, "log_level", None) or "normal"
    for session in app.enabled_sessions():
        session.log_level = level

    name = "_".join(names)
    out = getattr(a, "out", None) or os.path.join("backtest", "mixed", name)

    print("=" * 68)
    print(f"  BACKTEST — {', '.join(names)}"
          f"{'  (merged, one account)' if len(names) > 1 else ''}")
    print("=" * 68)
    print(f"  engines available   {', '.join(engines())}")
    for rc in configs:
        print(f"  {rc.engine:<14} {os.path.relpath(rc.path, HERE)}")
    for session in app.enabled_sessions():
        print(f"  session        {(session.name or 'MAIN'):<14} "
              f"[{session.engine:<12}] {session.range_start}-"
              f"{session.range_end} -> {session.stop_time}  magic "
              f"{session.magic}")
    print(f"  period         {start} .. {end}")
    print(f"  output         {out}/")
    print("=" * 68 + "\n")
    if a.show:
        return 0
    return execute(app, name, out, start, end, level)


if __name__ == "__main__":
    raise SystemExit(main())
