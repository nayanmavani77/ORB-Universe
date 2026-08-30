"""Choosing settings: the grid, and the walk-forward that tests a choice.

    optimize.py      the grid — what can be varied, every combination of it,
                     and the statistics each combination is scored on
    walkforward.py   the walk — fit windows, the ranking rule that picks from
                     them, and the exact slicing that makes a window a slice
                     of one run rather than a re-run

Nothing here trades. `orb.backtest.run_backtest` does the trading, once per
combination, and everything in this package works on the trades it returns —
which is why an optimisation can never disagree with a backtest.

The pages these produce live in `orb.reporting`.
"""
