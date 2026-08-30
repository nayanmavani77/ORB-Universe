# Where everything lives

A map of the tree, and the reasoning behind each grouping. Nothing here
describes how the strategies trade — that is `ARCHITECTURE.md` and each
engine's own `config.yaml`.

## The short version

| I want to… | Go to |
|---|---|
| change how a strategy trades | `orb/engines/<engine>/config.yaml` |
| read the strategy code | `orb/engines/<engine>/strategy.py` |
| search a grid of settings | `tools/optimizer/` |
| walk-forward test a choice | `tools/optimizer/walk_optimize.py` |
| walk-forward every engine and symbol, then combine | `tools/optimizer/walk_optimize_all.py` |
| change what a grid searches | `optimize.yaml` (repo root) |
| change how a report LOOKS | `orb/reporting/optviz.py` |
| change what a report SAYS | `orb/reporting/<which>report.py` |
| download or merge data | `tools/data/` |
| check nothing broke | `tools/dev/golden_master.py` |

## `orb/` — the package

The trading core sits at the top level. Two concerns that had grown large
enough to hunt through are grouped into their own packages.

```
orb/
  config.py  engine.py  backtest.py  live_trader.py  broker.py  bars.py
  runconfig.py  registry.py  markets.py  timeutils.py  logger.py
  cli.py  outputs.py  strategy.py  data/
      the trading core — unchanged, and deliberately so. `engine.py`,
      `backtest.py` and `live_trader.py` are pinned by literal path in
      tests/test_single_source.py, which proves the live path and the
      backtest path run the same code.

  engines/            one folder per strategy: orb, orb_reverse
  optimizer/          CHOOSING settings
      optimize.py         the grid: what can be varied, every combination,
                          and the statistics each is scored on
      walkforward.py      the walk: fit windows, the ranking rule, and the
                          slicing that makes a window a slice of one run
  reporting/          every HTML page and table
      report.py           one backtest
      optviz.py           the shared look — stylesheet, charts, tables
      optreport.py        a grid
      wfreport.py         a walk-forward
      portfolioreport.py  several walks on one account
```

Nothing in `optimizer/` trades. `orb.backtest.run_backtest` does the trading,
once per combination, and everything in that package works on the trades it
returns — which is why an optimisation can never disagree with a backtest.
Nothing in `reporting/` computes a trade; every figure comes from
`orb.reporting.report.compute_stats`.

**Old import paths still work.** `orb/optimize.py`, `orb/report.py`,
`orb/walkforward.py`, `orb/optviz.py`, `orb/optreport.py`, `orb/wfreport.py`
and `orb/portfolioreport.py` are one-line shims that replace themselves in
`sys.modules` with the real module. `orb.report` and `orb.reporting.report`
are the *same object*, not two copies — so there is no way for them to drift.

## `tools/` — the scripts

```
tools/
  backtest.py  backtest_all.py     the everyday runners, left at the top
  optimizer/    optimize.py  walk_optimize.py  walk_optimize_all.py
                sweep.py  run_sweeps.py  run_matrix.py
                pdh_sweeps.py  pdh_control.py  walk_forward.py
  reports/      sweep_report.py  matrix_report.py  session_report.py
  data/         merge_data.py  tick_download.py  vp_download.py
  research/     reverse_study.py  orderflow.py  vp_measure.py
                vp_orb_filter.py  vp_profile.py
  dev/          golden_master.py  gen_cli_docs.py  verify_sources.py
                mt5_check.py
  _repo.py      finds the repository root by walking up to the folder that
                holds `orb/`, instead of counting `..` from a file
```

**Every old command still works.** A one-line launcher sits at each old path
(`tools/walk_optimize.py` and the rest). It prints where the script now lives
and forwards to it. A launcher *imports* the real script and calls `main()`
rather than re-running the file — which is what keeps the process pools inside
`optimize.py`, `sweep.py`, `walk_forward.py`, `walk_optimize.py` and
`walk_optimize_all.py` working: a worker is a fresh interpreter that re-imports
the launcher, and the functions the parent pickled are found where the pickle
says they are.

A launcher is a script, not a module to import by name.

## Two overlapping walk-forwards

`tools/optimizer/walk_forward.py` is the older, reversal-specific one written
before the general optimiser existed. `tools/optimizer/walk_optimize.py` is the
current one and works for any engine. Both are kept because the first is what
the reversal study was run with; use the second for new work.

## Why paths are found, not counted

Both packages moved one folder deeper, and both broke the same way before this
was fixed: `os.path.dirname(os.path.dirname(__file__))` silently pointed one
level short. The optimiser then reported "nothing to choose between" instead of
reading `optimize.yaml`, and every tool would have failed to `import orb`.
Neither failure names the move as the cause. `tools/_repo.py` and
`orb.optimizer.optimize.default_plan_path()` now both *search* for the root
rather than counting toward it.
