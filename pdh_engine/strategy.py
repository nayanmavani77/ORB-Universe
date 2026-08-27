"""The `pdh` strategy — yesterday's high and low as the level.

A subclass of `session.SessionStrategy` — this package's OWN copy of the
session machinery, forked from the ORB engine and owned here. It replaces WHERE the level comes from and
WHERE the stop goes, and inherits everything else unmodified: the arming and
re-entry rules, the breakout test, the news filter, the stop time, the trade
cap, the late-start guard, the fill model, the live path.

    `_compute_range`  the level is yesterday's high/low, not today's first bars
    `_stop_price`     geometry measured from yesterday's range height
    `_open_trade`     which way the order goes

THE ONE STRUCTURAL DIFFERENCE from every other engine here: the level survives
a session boundary. The `orb` engines build a range from bars inside the
session's own window; this one reaches back into the previous trading day.

`range_start` and `range_end` keep exactly the meaning they have everywhere
else — the session opens, then entries open — but the bars between them are
discarded rather than measured. See `config.yaml`.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional, Tuple

from orb.timeutils import date_only, fmt_dt, fmt_time
from orb.engines.base import settings_of
from .session import SessionStrategy
from .settings import FAR_SIDE, LEVEL_CME, MID, SIG_BAR, PdhSettings

#: the server-time hour a CME trading day starts, and the only instant the
#: level may change. Shared with `orb/data/dbn.py`, which buckets contract
#: rolls on the same boundary for the same reason.
DAY_BOUNDARY_HOUR = 18

#: how far back to look for a previous trading day. Covers a weekend plus a
#: run of holidays; beyond that the level is too stale to trade against.
MAX_LOOKBACK_DAYS = 7

RTH_OPEN_MIN = 9 * 60 + 30
RTH_CLOSE_MIN = 16 * 60 + 15


class PdhStrategy(SessionStrategy):
    """Trade, or fade, the break of the prior day's extreme."""

    def __init__(self, cfg, broker, store=None, logger=None):
        self.settings: PdhSettings = settings_of(cfg, PdhSettings)
        #: the timeframe bar that produced the current signal, kept so a
        #: `sig_bar` stop can be measured against it
        self._signal_bar = None
        #: the day the level came from, for the journal
        self._level_day = None
        super().__init__(cfg, broker, store=store, logger=logger)

    # ------------------------------------------------------------------
    @property
    def STRATEGY_LETTER(self) -> str:                        # noqa: N802
        """`P` for the break, `F` for the fade.

        Named after what the trade IS, not which engine made it — the same
        rule `orb_reverse` follows, so a journal read months later says what
        actually happened.
        """
        return "F" if self.settings.reverse else "P"

    @property
    def range_size(self) -> float:
        return abs(self.range_high - self.range_low)

    # ------------------------------------------------------------------
    # the level
    # ------------------------------------------------------------------
    def _trade_date(self, when):
        """The CME trade date a moment belongs to. 18:00 starts the NEXT date."""
        return date_only(when + timedelta(hours=24 - DAY_BOUNDARY_HOUR))

    def _day_bounds(self, day) -> Tuple[object, object]:
        """[start, end) of one trade date, under the configured definition."""
        if self.settings.level_window == LEVEL_CME:
            start = day - timedelta(hours=24 - DAY_BOUNDARY_HOUR)
            return start, start + timedelta(hours=23)      # 18:00 -> 17:00
        return (day + timedelta(minutes=RTH_OPEN_MIN),
                day + timedelta(minutes=RTH_CLOSE_MIN))

    def _prior_day_levels(self) -> Optional[Tuple[float, float, object]]:
        """(high, low, day) of the most recent PREVIOUS trading day with bars.

        Walks back a day at a time rather than subtracting one, because
        weekends and holidays are not trading days and the level must come from
        one that traded. Returns None when nothing usable is in reach, and the
        session is then skipped rather than trading against a level built from
        no bars.
        """
        today = self._trade_date(self.session_start)
        for back in range(1, MAX_LOOKBACK_DAYS + 1):
            day = today - timedelta(days=back)
            start, end = self._day_bounds(day)
            bars = self.store.window(start, end)
            if bars:
                return (max(b.high for b in bars),
                        min(b.low for b in bars), day)
        return None

    def _warn_boundary_rounding(self) -> None:
        """RTH levels on a timeframe that does not divide 09:30-16:15.

        The strategy only ever sees SIGNAL-TIMEFRAME bars — that is what makes
        backtest and live identical — so an RTH level is built from bars whose
        OPEN falls in the window. On M5 and M15 the boundaries land exactly. On
        M30 the 16:15 close falls mid-bar and on H1 both ends do, so the level
        can include minutes outside the pit session. Small, but it is a
        difference between what the config says and what is measured, and a
        difference nobody is told about is the kind that gets trusted.
        """
        if self.settings.level_window == LEVEL_CME:
            return
        tf_min = max(1, self.tf_seconds // 60)
        if RTH_OPEN_MIN % tf_min == 0 and RTH_CLOSE_MIN % tf_min == 0:
            return
        self.log.warn_once(
            self._once("rthrounding"),
            f"level_window: rth on {self.cfg.signal_timeframe} — 09:30-16:15 "
            f"does not divide into {tf_min}-minute bars, so the prior day's "
            f"high and low are taken from bars that OPEN inside the window and "
            f"may run past 16:15. Use M5 or M15 for an exact RTH level, or "
            f"level_window: cme, which lands exactly on every timeframe.")

    # ------------------------------------------------------------------
    def _window_bars_are_in(self) -> bool:
        """Always true — there is nothing in TODAY's window to wait for.

        The inherited version holds the range build back until the last bar of
        the range window has closed and been filed, because an `orb` level is
        made of exactly those bars. This engine's level was finished yesterday,
        so waiting buys nothing and costs a whole signal bar every day: with a
        FULL session on M15 the level appeared at 18:15 instead of 18:01, and
        on H1 the first hour of every day was unreachable.
        """
        return True

    def _compute_range(self) -> None:
        """The level, from the previous trading day.

        Replaces the `orb` version wholesale. There is no window of today's
        bars to collect and therefore no coverage-gap check to make: the bars
        this reads closed hours ago and are either in history or they are not.
        """
        self.range_computed = True
        self._warn_boundary_rounding()

        found = self._prior_day_levels()
        if found is None:
            self.range_valid = False
            self.log.warn(
                f"[{(self.cfg.name or 'MAIN')}] No previous trading day in the "
                f"last {MAX_LOOKBACK_DAYS} day(s) of history "
                f"({self.settings.level_window} hours), so there is no level to "
                f"trade against - session skipped. Live, this means the warm-up "
                f"did not reach back far enough; raise --warmup-days.")
            return

        hi, lo, day = found
        self._level_day = day
        self.range_high, self.range_low = hi, lo
        self.range_mid = (hi + lo) / 2.0
        self.range_valid = hi > lo
        self.armed = self.range_valid
        if self.range_valid and self._is_late_session():
            self._adopt_late_session()

        d = self.broker.digits
        self.log.info(
            "LEVELS BUILT    prior day {day:%Y.%m.%d} ({win})   "
            "PDH {hi}  PDL {lo}  mid {mid}  size {sz}".format(
                day=day, win=self.settings.level_window,
                hi=f"{hi:.{d}f}", lo=f"{lo:.{d}f}",
                mid=f"{self.range_mid:.{d}f}", sz=f"{hi - lo:.{d}f}"))
        if self.armed:
            self.log.info(
                "                 armed — entries from {a} until {b}, on a {tf} "
                "close beyond {lo} / {hi}".format(
                    a=fmt_time(self.session_start), b=fmt_dt(self.trade_until),
                    tf=self.cfg.signal_timeframe,
                    lo=f"{lo:.{d}f}", hi=f"{hi:.{d}f}"))
        if self.on_range_built:
            self.on_range_built(self)

    # ------------------------------------------------------------------
    # the stop
    # ------------------------------------------------------------------
    def on_bar_closed(self, bar, now) -> None:
        """Keep the bar that produced the signal, then behave exactly as before.

        `sig_bar` needs the extreme of the bar that broke the level, and the
        inherited `_stop_price(is_buy)` signature deliberately carries no bar.
        Stashing it here is the smallest way to reach it without changing a
        signature every other engine depends on.
        """
        self._signal_bar = bar
        super().on_bar_closed(bar, now)

    def _stop_loss_label(self) -> str:
        """Journal text only. `_stop_price` is what actually places the stop."""
        return self.settings.describe().split("; ")[-1]

    def _stop_price(self, is_buy: bool) -> float:
        """Where the stop goes.

        THE GEOMETRY IS OPPOSITE FOR THE TWO DIRECTIONS and it is worth being
        explicit, because getting it wrong does not produce a bad result — it
        produces a beautiful one. The research script that preceded this engine
        placed the fade's stop on the far side of the range, which for a short
        sits BELOW the entry: the "stop" was then hit on the entry bar at a
        profit, and every fade variant reported a 100% win rate and exactly
        1.000 R per trade. A number that clean is a bug, never an edge.

        forward  price closed beyond the level and we go with it, so the stop
                 sits back INSIDE yesterday's range.
        reverse  price closed beyond the level and we go against it, so the
                 stop sits FURTHER OUT, beyond the level price just broke.

        `is_buy` arrives already flipped by `_open_trade` when reversing, so
        the level the break actually pointed at is the opposite one.
        """
        s = self.settings
        rng = self.range_size
        # the level price closed beyond: for a forward BUY that is the high;
        # for a reversed BUY the break was DOWNWARD, so it is the low
        level = self.range_high if (is_buy != s.reverse) else self.range_low

        if s.stop_mode == SIG_BAR:
            bar = self._signal_bar
            if bar is not None:
                return bar.low if is_buy else bar.high
            # nothing to measure against — fall back to a tenth of the range
            # rather than placing no stop at all
            f = 0.10
        else:
            f = s.fraction

        if not s.reverse:
            # INSIDE yesterday's range. `mid` is f = 0.5 and `far_side` is
            # f = 1.0 — the level minus the whole range IS the opposite level,
            # so the named modes are fractions with names and need no special
            # case here.
            return level - f * rng if is_buy else level + f * rng
        # FURTHER OUT, beyond the level price just broke
        return level - f * rng if is_buy else level + f * rng

    # ------------------------------------------------------------------
    def _open_trade(self, is_buy: bool) -> None:
        super()._open_trade((not is_buy) if self.settings.reverse else is_buy)

    # ------------------------------------------------------------------
    def _banner(self) -> None:
        super()._banner()
        lines = [self.settings.describe()]
        if self.settings.reverse:
            lines.append("a close ABOVE yesterday's high SELLS, "
                         "a close BELOW yesterday's low BUYS")
        else:
            lines.append("a close ABOVE yesterday's high BUYS, "
                         "a close BELOW yesterday's low SELLS")
        lines.append("sl_mode is ignored here; stop_mode replaces it")
        lines.append("the range window is ignored — the level is yesterday's")
        self.log.banner(f"PDH/PDL ENGINE — {self.cfg.name or 'MAIN'}", lines)
