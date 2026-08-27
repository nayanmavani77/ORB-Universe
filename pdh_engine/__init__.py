"""The `pdh` engine — trade, or fade, the break of the prior day's extreme.

Yesterday's high and low replace the opening range. Everything else is the
`orb` engine: the same arming and re-entry rules, the same breakout test, news
filter, stop time, trade cap, late-start guard and fill model.

    sessions:
      gold_day:
        engine: pdh
        range_start: "18:00"          # when entries OPEN — no range is built
        range_end:   "18:00"          # unused; keep it equal to range_start
        stop_time:   "17:00"          # when entries close
        max_trades_per_session: 1     # a SESSION field, NOT an engine option
        engine_options:
          level_window: cme           # cme | rth
          direction: forward          # forward = trade the break, reverse = fade
          stop_mode: r25              # forward: far_side mid r25 r50
                                      # reverse: r10 r25 r50 sig_bar

Measured on GC, 2026-01-01 to 2026-08-13, 512 forward variants and 512
reverse: forward profitable in 91.6% of them, reverse in 28.1%. The fade is
here as the CONTROL ARM, not as a recommendation. See `docs/pdh/README.md` for
what that study did and did not establish — in particular that a randomly
shifted level earns most of the same return, so the level itself is not yet
demonstrably special.
"""
from orb.registry import register
from .settings import (DIRECTIONS, FORWARD, LEVEL_CME, LEVEL_RTH,
                       LEVEL_WINDOWS, REVERSE, STOP_FORWARD, STOP_REVERSE,
                       PdhSettings)
from .strategy import PdhStrategy

#: uniform alias — every engine exposes `Strategy` and `Settings`
Strategy = PdhStrategy
Settings = PdhSettings

NAME = "pdh"

register(NAME, PdhStrategy, PdhSettings,
         description="Trade or fade the break of the prior day's high/low.")

__all__ = ["NAME", "Strategy", "Settings", "PdhStrategy", "PdhSettings",
           "FORWARD", "REVERSE", "DIRECTIONS", "LEVEL_CME", "LEVEL_RTH",
           "LEVEL_WINDOWS", "STOP_FORWARD", "STOP_REVERSE"]
