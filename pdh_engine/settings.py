"""Options for the `pdh` engine — prior-day high and low as the level.

They arrive in a session's `engine_options` dict:

    sessions:
      london:
        engine: pdh
        range_start: "03:00"          # when entries OPEN
        stop_time:   "09:30"          # when they close
        max_trades_per_session: 1     # a SESSION field, NOT an engine option
        engine_options:
          level_window: cme
          direction: forward
          stop_mode: r25

`stop_mode` is deliberately NOT called `sl_mode`. That name belongs to
`StrategyConfig` in the core, and `EngineSettings.from_options` rejects a core
field name written under `engine_options` — a setting that looks like it
applies and silently does not is the worst kind of bug in a backtest.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Dict

from orb.engines.base import EngineSettings

#: which part of yesterday defines the level
LEVEL_CME = "cme"      # the whole electronic session, 18:00 -> 17:00
LEVEL_RTH = "rth"      # the New York pit hours, 09:30 -> 16:15
LEVEL_WINDOWS = (LEVEL_CME, LEVEL_RTH)

FORWARD = "forward"    # a close beyond the level is traded WITH the break
REVERSE = "reverse"    # a close beyond the level is FADED
DIRECTIONS = (FORWARD, REVERSE)

#: NAMED stop placements. Everything else is a FRACTION of yesterday's range,
#: written however you like — see `parse_stop`.
#:
#: The two directions need opposite geometry and cannot share a list. See
#: `PdhStrategy._stop_price` for why mixing them is dangerous.
FAR_SIDE = "far_side"    # forward only: the opposite level  (= fraction 1.0)
MID = "mid"              # forward only: the range midpoint  (= fraction 0.5)
SIG_BAR = "sig_bar"      # reverse only: beyond the bar that broke the level
NAMED_FORWARD = (FAR_SIDE, MID)
NAMED_REVERSE = (SIG_BAR,)

#: kept only so an old config and the sweep grid still read naturally
STOP_FORWARD = (FAR_SIDE, MID, "r25", "r50")
STOP_REVERSE = ("r10", "r25", "r50", SIG_BAR)
STOP_MODES = tuple(dict.fromkeys(STOP_FORWARD + STOP_REVERSE))

#: legacy table, still exported because `grid.py` and `fast.py` read it
FRACTION = {"r10": 0.10, "r25": 0.25, "r50": 0.50}


def parse_stop(value):
    """`stop_mode` -> (canonical name, fraction or None).

    ANY fraction of yesterday's range is allowed. The named modes are just
    fractions with names — for a forward trade `mid` IS 0.5 and `far_side` IS
    1.0, because the level minus the whole range is the opposite level. Only
    `sig_bar` is genuinely different, because it measures against the signal
    bar rather than the range.

    Accepted spellings, all meaning 20% of yesterday's range:

        r20        0.2        20%        r20p0

    and fractional percentages too:

        r7p5       0.075      7.5%

    Returns the canonical `rNN` spelling so run names and reports stay
    comparable however it was written.
    """
    if value is None:
        raise ValueError("stop_mode is required.")
    text = str(value).strip().lower()
    if text in (FAR_SIDE, MID, SIG_BAR):
        return text, {FAR_SIDE: 1.0, MID: 0.5, SIG_BAR: None}[text]

    raw = text
    percent = raw.endswith("%")
    if percent:
        raw = raw[:-1]
    if raw.startswith("r"):
        raw = raw[1:]
        percent = True                      # `r20` has always meant 20%
    raw = raw.replace("p", ".")
    try:
        number = float(raw)
    except ValueError:
        raise ValueError(
            f"stop_mode {value!r} is not a placement I understand. Use a name "
            f"({FAR_SIDE}, {MID}, {SIG_BAR}) or a fraction of yesterday's "
            f"range written as r20, 0.2 or 20%.") from None
    fraction = number / 100.0 if percent else number
    if fraction <= 0:
        raise ValueError(
            f"stop_mode {value!r} resolves to {fraction:g}, and a stop "
            f"distance has to be greater than zero.")
    return canonical(fraction), fraction


def canonical(fraction: float) -> str:
    """0.2 -> `r20`, 0.075 -> `r7p5` — a file-safe, sortable spelling."""
    return "r" + f"{fraction * 100:g}".replace(".", "p")


@dataclass
class PdhSettings(EngineSettings):
    """One prior-day-level configuration.

    level_window
        Which hours of yesterday produce the high and the low.

        "cme"  18:00 -> 17:00 server time — the whole electronic session, and
               the definition the trade date itself uses. Aligns with every
               signal timeframe, so the level is exact.
        "rth"  09:30 -> 16:15 — the New York pit hours only. Narrower levels
               and therefore tighter stops. NOTE the boundary is rounded to the
               signal timeframe, because the strategy only ever sees timeframe
               bars: on M5 and M15 it is exact, on M30 and H1 the closing
               boundary lands mid-bar and the level may include a few minutes
               either side. The strategy warns once when that applies.

    direction
        "forward" trades the break: a close above yesterday's high BUYS.
        "reverse" fades it: the same close SELLS.

        Run both. In the research that produced this engine the forward side
        was profitable in 91.6% of 512 variants and the fade in 28.1%, so the
        fade is here as the control arm rather than as a recommendation.

    stop_mode
        Where the stop goes, always measured from yesterday's range HEIGHT so
        a wide day gives a wide stop. Which values are legal depends on the
        direction, because the stop must end up on the correct side of the
        entry:

        forward — the stop sits back INSIDE yesterday's range
            far_side  the opposite level (a BUY stops at yesterday's low)
            mid       the midpoint of yesterday's range
            r25 r50   the level broken, minus 0.25 / 0.50 of the range

        reverse — the stop sits FURTHER OUT, beyond the level just broken
            r10 r25 r50  the level, plus 0.10 / 0.25 / 0.50 of the range
            sig_bar      beyond the extreme of the bar that broke the level

    order_tag
        Prefix written into the order comment so these positions are
        identifiable on the broker side.
    """

    ALIASES: ClassVar[Dict[str, str]] = {
        "levels": "level_window",
        "window": "level_window",
        "stop": "stop_mode",
        "tag": "order_tag",
    }

    level_window: str = LEVEL_CME
    direction: str = FORWARD
    stop_mode: str = "r25"
    order_tag: str = "PDH"

    #: sweep-axis name -> where that setting actually belongs. A grid axis is
    #: PLURAL and lives under the top-level `sweep:` block; a session takes the
    #: SINGULAR and one value. Writing the plural into `engine_options` is the
    #: easiest mistake to make with this engine, and the inherited error just
    #: says "unknown option" and lists the aliases, which does not help.
    SWEEP_AXES: ClassVar[Dict[str, str]] = {
        "stop_modes":    "stop_mode, under engine_options",
        "directions":    "direction, under engine_options",
        "level_windows": "level_window, under engine_options",
        "timeframes":    "signal_timeframe, on the session itself",
        "trade_caps":    "max_trades_per_session, on the session itself",
        "breakevens":    "breakeven, on the session itself",
        "sessions":      "the session's own range_start / stop_time",
        "news":          "the news: block, or news_trading",
    }

    @classmethod
    def from_options(cls, options):
        """Build from `engine_options`, catching the sweep-axis mix-up first."""
        wrong = [k for k in dict(options or {}) if str(k).lower() in cls.SWEEP_AXES]
        if wrong:
            lines = [f"  {k}  ->  set {cls.SWEEP_AXES[str(k).lower()]}"
                     for k in wrong]
            raise ValueError(
                "these are SWEEP AXES, not session settings:\n"
                + "\n".join(lines) +
                "\n\nA plural name is a LIST of values for the grid and belongs "
                "under the top-level `sweep:` block. A session takes the "
                "singular and exactly one value:\n"
                "    sweep:\n"
                "      stop_modes: [r10, r20, mid, far_side]   # the grid\n"
                "    sessions:\n"
                "      gold_day:\n"
                "        engine_options:\n"
                "          stop_mode: r20                      # this run")
        return super().from_options(options)

    # ------------------------------------------------------------------
    @property
    def reverse(self) -> bool:
        return self.direction == REVERSE

    def validate(self) -> None:
        lw = str(self.level_window).strip().lower()
        if lw not in LEVEL_WINDOWS:
            raise ValueError(
                f"level_window must be one of {', '.join(LEVEL_WINDOWS)} "
                f"(got {self.level_window!r}).")
        self.level_window = lw

        direction = str(self.direction).strip().lower()
        if direction not in DIRECTIONS:
            raise ValueError(
                f"direction must be one of {', '.join(DIRECTIONS)} "
                f"(got {self.direction!r}).")
        self.direction = direction

        mode, fraction = parse_stop(self.stop_mode)
        if direction == REVERSE:
            if mode in NAMED_FORWARD:
                raise ValueError(
                    f"stop_mode {self.stop_mode!r} is a FORWARD placement: it "
                    f"puts the stop back inside yesterday's range, which for a "
                    f"fade sits on the wrong side of the entry. Use "
                    f"{SIG_BAR}, or a fraction such as r10.")
        elif mode == SIG_BAR:
            raise ValueError(
                f"stop_mode {SIG_BAR!r} is a REVERSE placement — it measures "
                f"against the bar that broke the level, which only makes sense "
                f"when fading it. Use {FAR_SIDE}, {MID}, or a fraction such "
                f"as r25.")
        self.stop_mode = mode
        self._fraction = fraction

    @property
    def fraction(self):
        """The stop distance as a fraction of yesterday's range height.

        None only for `sig_bar`, which is measured against the signal bar.
        """
        f = getattr(self, "_fraction", None)
        if f is None and self.stop_mode != SIG_BAR:
            _, f = parse_stop(self.stop_mode)
            self._fraction = f
        return f

    # ------------------------------------------------------------------
    def run_name(self, max_trades_per_session: int = 0) -> str:
        """File-safe description, e.g. `PDHfwd_cme_r25_R`."""
        head = "PDHrev" if self.reverse else "PDHfwd"
        cap = {0: "ALL", 1: "R", 2: "RR", 3: "RRR"}.get(
            int(max_trades_per_session), f"N{int(max_trades_per_session)}")
        return f"{head}_{self.level_window}_{self.stop_mode}_{cap}"

    def describe(self) -> str:
        side = ("fade the break of yesterday's extreme"
                if self.reverse else "trade the break of yesterday's extreme")
        where = ("18:00-17:00" if self.level_window == LEVEL_CME
                 else "09:30-16:15")
        if self.stop_mode == FAR_SIDE:
            stop = "stop at the opposite level (1.0 x range)"
        elif self.stop_mode == MID:
            stop = "stop at the midpoint of yesterday's range (0.5 x range)"
        elif self.stop_mode == SIG_BAR:
            stop = "stop beyond the bar that broke the level"
        else:
            way = "outside" if self.reverse else "inside"
            stop = f"stop {self.fraction:g} x range {way} the level"
        return f"{side}; levels from {where}; {stop}"

    # ------------------------------------------------------------------
    def apply_to_session(self, cfg):
        self.validate()
        cfg.engine = "pdh"
        cfg.engine_options = self.to_options()
        return cfg

    def apply_to(self, app):
        for session in app.enabled_sessions():
            self.apply_to_session(session)
        return app
