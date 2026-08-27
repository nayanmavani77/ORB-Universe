# `pdh_engine` — the prior-day high/low engine

Yesterday's high and low as the level. A close beyond it is traded (`forward`)
or faded (`reverse`).

## It does not touch ORB

Nothing under `orb/` names this package. `orb/engines/__init__.py` lists only
`orb` and `orb_reverse`, exactly as it always has, and the golden master's 24
cases are byte-identical with this package present.

The consequence is that `run_live.py` and `tools/backtest.py` cannot see this
engine at all — ask them for `--engine pdh` and they answer *"Unknown engine
'pdh'. Available: orb, orb_reverse."* That is not a gap; it is the isolation
working. Use the runners below, which import `pdh_engine` first.

## Running it

```
python tools/backtest_all.py --engine pdh -i gc --start 2026-01-01 --end 2026-08-13
python tools/backtest_all.py --engine orb,orb_reverse,pdh -i gc
python tools/pdh_sweeps.py   -i gc --start 2026-01-01 --end 2026-08-13
python run_live_all.py       --engine orb,orb_reverse,pdh --dry-run
```

All three engines run in one process, on one account, each session keeping the
engine named in the config it came from. `MultiEngine` already did that; this
package only had to register a name.

## The files

| file | what it is |
|---|---|
| `settings.py` | `level_window`, `direction`, `stop_mode`, `order_tag` |
| `session.py`  | **a copy** of the ORB session machinery, owned by this package |
| `strategy.py` | `PdhStrategy` — the level, the stop geometry, the direction |
| `grid.py`     | sweep axes, for the engine path |
| `fast.py`     | vectorised simulator, for searching the grid |
| `config.yaml` | the complete configuration for this engine |
| `runner.py`   | tells `RunConfig` where this config lives |

The three runner scripts are named for what they do, not for this engine:
`tools/backtest_all.py` and `run_live_all.py` take ANY engine or several at
once, and `tools/pdh_sweeps.py` is the only one that really is pdh-only.

`session.py` is a fork, taken from `orb/engines/orb/strategy.py` when this
package was built. That is the whole point: a change to the ORB engine cannot
move a PDH trade and a change here cannot move an ORB trade. The cost is the
ordinary cost of a fork — an ORB fix does not arrive here unless it is carried
across deliberately.

## Fast search, slow truth

`tools/pdh_sweeps.py` runs in two stages. The vectorised simulator scores 2,048
configurations in about 16 seconds; the engine takes roughly two seconds each,
so the same grid bar-by-bar is over an hour on two cores. The tool then
re-runs the top N through the **real engine** and prints both numbers side by
side, calling out any that disagree by more than `--tolerance`.

That check has already earned its place three times:

1. It found that the engine placed stops on the WRONG SIDE of the entry for a
   fade whose bar overshot the level by more than the stop fraction — the
   trade then settled at a profit on its entry bar. `session.py` now declines
   that setup and says why.
2. It found the search computing levels from M1 while the engine computes them
   from signal-timeframe bars, which differ on M30 and H1 with `rth` levels.
   Up to 0.43 R per trade of disagreement.
3. It found the search re-arming during an open trade, which the engine never
   does — 125 trades against the engine's 118.

After all three, all 14 verified configurations agree within 0.05 R per trade
and most match exactly.

## What the research said, and did not say

Measured on GC, 2026-01-01 to 2026-08-13, 512 forward variants and 512 reverse:
forward profitable in **91.6%** of them, reverse in **28.1%**. Break-even
spread ran 4.5–12 points against the ORB engine's 2.3 on the same window.

But a **randomly shifted level** — a line near yesterday's extreme but not on
it — earned +0.07 to +0.12 R per trade against the real level's +0.12 to +0.23,
p = 0.04 to 0.28. And random entries with the same stop geometry earned +0.00
to +0.07. So most of the return belongs to the trade STRUCTURE — a wide stop
and a high R:R on gold in 2026 — not to the prior day's extreme.

**The level is not yet demonstrably special, and there is no holdout.** Treat
anything this engine produces as a candidate, not a result.
