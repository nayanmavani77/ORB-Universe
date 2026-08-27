"""Sweep axes for the `pdh` engine.

Deliberately the same grid the research script `tools/pdh_pdl.py` swept, so a
run of this engine can be checked against that study rather than taken on
trust. The one axis that engine had and this does not is the entry window —
here it comes from `orb.markets`, the shared session table, so `LONDON` means
the same hours it means everywhere else in the system.

There is no `orb_minutes` axis. The level is yesterday's high and low; there is
no opening range to size.
"""
from __future__ import annotations

import copy
from typing import Dict, List, Optional, Sequence

from orb.config import AppConfig
from orb.markets import SESSION_ORDER, add_minutes, open_time, stop_time
from orb.engines.base import GridItem
# ONE definition of what a break-even axis value means. Copying the parser here
# is how "off" ends up meaning two different things in two engines.
from orb.engines.orb.grid import _breakeven
from .settings import (FAR_SIDE, FORWARD, LEVEL_CME, LEVEL_RTH, MID,
                       REVERSE, SIG_BAR, STOP_FORWARD, STOP_REVERSE,
                       PdhSettings, parse_stop)

TIMEFRAMES = ["M5", "M15", "M30", "H1"]
RISK_REWARD = [1.0, 1.5, 2.0, 3.0]
LEVEL_WINDOWS = [LEVEL_CME, LEVEL_RTH]
DIRECTIONS = [FORWARD, REVERSE]
#: every stop mode either direction can use. `build` filters it per direction,
#: because a forward stop on a fade is not a stop — see `PdhStrategy._stop_price`.
STOP_MODES = list(dict.fromkeys(list(STOP_FORWARD) + list(STOP_REVERSE)))
TRADE_CAPS = [1, 2]
BREAKEVENS = [None, 1.0, 1.5]
NEWS_MODES = [("INCLUDE_NEWS", "on"), ("SKIP_NEWS", "off")]

#: the whole electronic day, for `session: FULL`. `orb.markets` has no entry
#: for it because no ORB engine trades a 23-hour window, but this one can: the
#: level is already known when the day opens.
#:
#: The close is 16:55, NOT 17:00. A stop time of 17:00 is never REACHED: the
#: last bar of the day closes at 16:59 and the next one arrives at 18:00, by
#: which time a new session has already started and reset the clock. The
#: position is then never flattened and rolls into the following day, which
#: blocks every subsequent entry — measured, it cut an H1 run from 119 trades
#: to 6. `orb.markets` puts NEW_YORK's stop at 16:55 for the same reason.
FULL_DAY = ("18:00", "16:55")

SESSIONS = ["FULL"] + list(SESSION_ORDER)

AXES: Dict[str, Sequence] = {
    "session": SESSIONS,
    "signal_timeframe": TIMEFRAMES,
    "risk_reward": RISK_REWARD,
    "level_window": LEVEL_WINDOWS,
    "direction": DIRECTIONS,
    "stop_mode": STOP_MODES,
    "max_trades_per_session": TRADE_CAPS,
    "breakeven": BREAKEVENS,
    "news_mode": [label for label, _ in NEWS_MODES],
}


def _tag(value) -> str:
    return f"{value:g}".replace(".", "p") if isinstance(value, float) else str(value)


def entry_window(session: str):
    """(range_start, range_end, stop_time) for one session name.

    `range_end` keeps EXACTLY the meaning it has in every other engine: the
    moment entries open. The only difference here is what the engine does with
    the window before it — the `orb` engines build their level from the bars
    inside it, and this one ignores them and reads yesterday instead.

    The window is one minute long because the core requires the two times to
    differ, and one minute is the smallest honest answer: nothing is collected
    from it, so making it longer would only delay the first entry.
    """
    if str(session).upper() == "FULL":
        start, stop = FULL_DAY
    else:
        start, stop = open_time(session), stop_time(session)
    return start, add_minutes(start, 1), stop


def build(base: AppConfig,
          sessions: Sequence[str] = ("FULL",),
          timeframes: Sequence[str] = tuple(TIMEFRAMES),
          news_modes: Sequence[str] = ("INCLUDE_NEWS", "SKIP_NEWS"),
          risk_reward: Sequence[float] = tuple(RISK_REWARD),
          level_windows: Sequence[str] = tuple(LEVEL_WINDOWS),
          directions: Sequence[str] = tuple(DIRECTIONS),
          stop_modes: Sequence[str] = tuple(STOP_MODES),
          trade_caps: Sequence[int] = tuple(TRADE_CAPS),
          breakevens: Sequence = (None,)) -> List[GridItem]:
    """Every combination requested, each as a ready-to-run `AppConfig`.

    A stop mode that is illegal for a direction is SKIPPED rather than raising,
    so one `--set stop_modes=...` covering both families does the sensible
    thing instead of failing on the first mismatch.
    """
    news_lookup = dict(NEWS_MODES)
    breakevens = [_breakeven(v) for v in breakevens]
    out: List[GridItem] = []
    for timeframe in timeframes:
        for news_label in news_modes:
            news_value = news_lookup[news_label]
            for session in sessions:
                session = str(session).upper()
                start, entries_open, stop = entry_window(session)
                for risk in risk_reward:
                    for level_window in level_windows:
                        for direction in directions:
                            for stop_mode in stop_modes:
                                # A placement that belongs to the OTHER
                                # direction is skipped rather than raising, so
                                # one list can sweep both families in a single
                                # run. Any fraction is legal for either.
                                name, _ = parse_stop(stop_mode)
                                if direction == REVERSE and name in (FAR_SIDE, MID):
                                    continue
                                if direction == FORWARD and name == SIG_BAR:
                                    continue
                                for cap in trade_caps:
                                  for be in breakevens:
                                    settings = PdhSettings(
                                        level_window=str(level_window),
                                        direction=str(direction),
                                        stop_mode=str(stop_mode))
                                    settings.validate()
                                    run_name = (
                                        f"{timeframe}_{session}_{news_label}_"
                                        f"RR{_tag(float(risk))}_"
                                        f"{level_window}_"
                                        f"{'REV' if settings.reverse else 'FWD'}_"
                                        f"{stop_mode}_"
                                        f"{settings.run_name(cap).split('_')[-1]}")
                                    if len(breakevens) > 1:
                                        run_name += ("_NOBE" if be is None
                                                     else f"_BE{_tag(float(be))}")
                                    cfg = copy.deepcopy(base)
                                    s = cfg.use_single_session(run_name)
                                    s.signal_timeframe = timeframe
                                    s.range_start = start
                                    s.range_end = entries_open  # entries open
                                    s.stop_time = stop
                                    s.risk_reward = float(risk)
                                    for _k, _l, cat in s.news.items():
                                        cat.mode = news_value
                                    s.news_days = ""
                                    s.news_trading = news_value
                                    s.log_level = "none"
                                    cfg.server_timezone = "America/New_York"
                                    cfg.server_utc_offset_hours = 0
                                    settings.apply_to_session(s)
                                    s.max_trades_per_session = int(cap)
                                    s.breakeven = be is not None
                                    if be is not None:
                                        s.breakeven_trigger_r = float(be)
                                    out.append(GridItem(
                                        run_name=run_name, cfg=cfg,
                                        settings=settings, engine="pdh",
                                        session=session,
                                        signal_timeframe=timeframe,
                                        orb_minutes=0, news_mode=news_label,
                                        risk_reward=float(risk),
                                        range_start=start,
                                        range_end=entries_open,
                                        stop_time=stop,
                                        axes={
                                            "level_window": settings.level_window,
                                            "direction": settings.direction,
                                            "stop_mode": settings.stop_mode,
                                            "max_trades_per_session": int(cap),
                                            "breakeven": ("off" if be is None
                                                          else f"{float(be):g}R"),
                                        }))
    return out
