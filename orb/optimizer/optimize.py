"""Parameter optimisation — pick the settings, run every combination.

`tools/sweep.py` runs the grid an ENGINE declares: the axes are written in
`orb/engines/<engine>/grid.py`, and an axis that is not in that file cannot be
swept. That is the right shape for the standard research grid, and the wrong
shape for the question this module answers: *"optimise these three settings,
leave everything else exactly as my config has it."*

So this is the other half:

  * the axes are a CATALOGUE, built from the settings that actually exist —
    the fields of `StrategyConfig`, the account-cost fields of
    `BacktestConfig`, the declared instruments, and whatever fields THIS
    engine's `EngineSettings` subclass declares. Adding an option to an engine
    adds it to the optimizer with no edit here;
  * you choose which of them to vary, and with which values;
  * every combination is generated (a full cartesian product), run, and
    reported side by side.

Everything you do NOT select keeps the value your config file gives it, read
from the session that config would really have run. Nothing is silently reset
to a default — that is the whole point of optimising one setting at a time.

What this module is not
-----------------------
It is not a search algorithm. There is no hill-climbing, no genetic anything,
no early stopping: a full grid is exhaustive and, unlike a search, it cannot
report a local maximum as *the* answer. What it costs is combinations, and the
count is printed before anything runs so an unaffordable grid is refused by you
rather than discovered three hours in.

It is also not a verdict. The best row of an exhaustive grid is the best row of
an exhaustive grid — over one period, on one instrument. `orb/walkforward.py`
and `tools/walk_optimize.py` are what test whether a chosen setting survives out
of sample: same grid, same plan file, but every result measured on data the
choice never saw.

Layout
------
    ParamSpec / catalog()   what can be optimised, and what it does
    build_items()           the selected axes -> one ready-to-run config each
    metrics()               one finished backtest -> one row of statistics

`tools/optimize.py` is the command line around these three.
"""
from __future__ import annotations

import copy
import itertools
import math
import os
from dataclasses import dataclass, field, fields as dc_fields
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from ..config import (NEWS_MODES, SL_FULL_RANGE, SL_MIDPOINT, AppConfig,
                     StrategyConfig)
from ..markets import SESSION_ORDER, add_minutes, range_window, window_minutes
from ..outputs import safe_name
from ..registry import spec as engine_spec

# --------------------------------------------------------------------------
# Values offered by the picker when you select an axis and press Enter. They
# are SUGGESTIONS, not limits: every axis accepts any value the field accepts,
# and the engine grids' own lists are reused where one exists so a suggestion
# never disagrees with what `tools/sweep.py` would have run.
TIMEFRAMES = ("M1", "M5", "M15", "M30", "H1")
ORB_MINUTES = (15, 30, 60)
RISK_REWARD = (1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0)
SL_MODES = (SL_MIDPOINT, SL_FULL_RANGE)
#: 1 = R, 2 = RR, 3 = RRR, 0 = unlimited — the spelling the sweep already uses
TRADE_CAPS = (1, 2, 3, 0)
#: break-even trigger in R; `None` is the feature OFF, and it has to be in the
#: list — the question is whether moving the stop to the entry helps at all,
#: and only the same grid run both ways answers it
BREAKEVENS = (None, 1.0, 1.5)
NEWS = ("on", "off")

#: `news` reads better as words in a table than as the engine's on/off/only
NEWS_LABEL = {"on": "INCLUDE_NEWS", "off": "SKIP_NEWS", "only": "ONLY_NEWS"}
#: short tags for the trade cap, in run names
CAP_TAG = {0: "ALL", 1: "R", 2: "RR", 3: "RRR"}


# ==========================================================================
# One optimisable setting
# ==========================================================================
@dataclass
class ParamSpec:
    """One axis: what it is called, what it accepts, and what it changes.

    `apply` is the only thing that touches a config, so an axis can never be
    half-applied: either it is in the selection and its `apply` ran, or the
    config keeps the file's value.

    `order` sequences the appliers within one combination, because the window
    axes compose — `session` moves the whole window, `orb_minutes` then sets
    its length. Without a fixed order, "LONDON with a 15-minute range" would
    depend on dict ordering.
    """
    key: str
    label: str
    help: str
    kind: str                      # choice | int | number | bool | time | text
    values: Sequence[Any]          # the suggestions shown by the picker
    apply: Callable[[AppConfig, StrategyConfig, Any], None]
    tag: Callable[[Any], str]
    show: Callable[[Any], Any] = staticmethod(lambda v: v)
    choices: Sequence[Any] = ()
    #: other spellings one value answers to. The picker shows a value through
    #: `show` — `news` as INCLUDE_NEWS rather than `on` — and whatever it
    #: SHOWS has to be something it will then ACCEPT, or pressing Enter on the
    #: suggested values fails to parse.
    aliases: Mapping[str, Any] = field(default_factory=dict)
    order: int = 50
    group: str = "strategy"
    #: reads the value this setting has NOW, for the picker's "NOW" column.
    #: None means "look it up in `_CURRENT`", which is where the core settings
    #: are listed; an engine option supplies its own.
    read: Optional[Callable[[StrategyConfig, AppConfig], Any]] = None

    def parse(self, text: Any) -> Any:
        """One value, as written on the command line or at the prompt."""
        return _parse(self, text)

    def current(self, session: StrategyConfig, app: AppConfig) -> Any:
        """What this setting is set to now, for the "NOW" column."""
        reader = self.read or _CURRENT.get(self.key)
        if reader is None:
            return ""
        try:
            return reader(session, app)
        except Exception:               # a config that predates the option
            return ""


# --- value parsing --------------------------------------------------------
_TRUE = {"1", "true", "yes", "y", "on"}
_FALSE = {"0", "false", "no", "n", "off"}


def _parse(spec: ParamSpec, text: Any) -> Any:
    """Text -> a typed value for this axis, or ValueError naming the axis.

    Everything arrives as text — `--param rr=1,2,3` and the interactive prompt
    both hand over strings — so the type lives here rather than being guessed
    from what the string happens to look like. A guess is how `breakeven=off`
    became a phantom axis value that ran with break-even quietly enabled.
    """
    if spec.kind == "bool":
        word = str(text).strip().lower()
        if word in _TRUE:
            return True
        if word in _FALSE:
            return False
        raise ValueError(f"{spec.key}: expected true or false (got {text!r}).")
    if spec.kind == "int":
        try:
            return int(str(text).strip())
        except ValueError:
            raise ValueError(
                f"{spec.key}: expected a whole number (got {text!r}).") from None
    if spec.kind == "number":
        try:
            return float(str(text).strip())
        except ValueError:
            raise ValueError(
                f"{spec.key}: expected a number (got {text!r}).") from None
    if spec.kind == "time":
        word = str(text).strip()
        if word == "0":                       # "never stop", as the EA spells it
            return "0"
        try:
            hh, mm = word.split(":")
            if not (0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
                raise ValueError
        except ValueError:
            raise ValueError(
                f"{spec.key}: expected HH:MM (got {text!r}).") from None
        return f"{int(hh):02d}:{int(mm):02d}"
    if isinstance(text, bool) and spec.kind == "choice":
        # YAML reads a bare `on` / `off` as a boolean, so `news: [on, off]` in
        # a plan file arrives as [True, False]. Those are the words the user
        # wrote, and they mean what they say.
        text = "on" if text else "off"
    word = str(text).strip()
    if spec.choices:
        lookup = {str(c).strip().lower(): c for c in spec.choices}
        lookup.update({str(k).strip().lower(): v
                       for k, v in (spec.aliases or {}).items()})
        if word.lower() not in lookup:
            raise ValueError(
                f"{spec.key}: must be one of "
                f"{', '.join(str(c) for c in spec.choices)} (got {text!r}).")
        return lookup[word.lower()]
    return word


def _breakeven(text: Any):
    """A break-even axis value: a trigger in R, or None for the feature off.

    `off` has to survive the round trip through text, because that is how it
    arrives from both the command line and the prompt — YAML's `null` never
    gets a chance. Same spelling the engine grids use, so one value means one
    thing everywhere.
    """
    if text is None:
        return None
    word = str(text).strip().lower()
    if word in ("off", "none", "null", "no", "false", "0", ""):
        return None
    if word.endswith("r"):        # "1.5R" is how the tables print it
        word = word[:-1].strip()
    try:
        r = float(word)
    except ValueError:
        raise ValueError(
            f"breakeven takes a trigger in R or 'off' (got {text!r}). "
            f"For example: --param breakeven=off,1,1.5") from None
    if r <= 0:
        raise ValueError(
            f"a break-even trigger must be greater than zero (got {r:g}). "
            f"Use 'off' to switch the feature off.")
    return r


# --- run-name tags --------------------------------------------------------
def _num(value: float) -> str:
    """`1.5` -> `1p5` — a number that is safe in a folder name."""
    return f"{float(value):g}".replace(".", "p").replace("-", "m")


def _hhmm(value: str) -> str:
    return str(value).replace(":", "")


def _initials(name: str) -> str:
    """`sl_range_mult` -> `SRM`, for an engine option's run-name tag."""
    return "".join(part[0] for part in str(name).split("_") if part).upper()


# ==========================================================================
# The appliers — the only code that writes a setting onto a config
# ==========================================================================
def _set(field_name: str) -> Callable:
    def apply(app: AppConfig, s: StrategyConfig, value) -> None:
        setattr(s, field_name, value)
    return apply


def _set_backtest(field_name: str) -> Callable:
    def apply(app: AppConfig, s: StrategyConfig, value) -> None:
        setattr(app.backtest, field_name, value)
    return apply


def _apply_session(app: AppConfig, s: StrategyConfig, value) -> None:
    """Move the whole window to another session, keeping its length.

    Keeping the length is what makes `session` usable on its own: sweeping
    ASIA/LONDON/NEW_YORK on a config with a 30-minute range gives three
    30-minute ranges, not three windows that quietly became an hour.
    """
    minutes = window_minutes(s.range_start, s.range_end)
    s.range_start, s.range_end, s.stop_time = range_window(value, minutes)


def _apply_range_start(app: AppConfig, s: StrategyConfig, value) -> None:
    minutes = window_minutes(s.range_start, s.range_end)
    s.range_start = value
    s.range_end = add_minutes(value, minutes)


def _apply_orb_minutes(app: AppConfig, s: StrategyConfig, value) -> None:
    s.range_end = add_minutes(s.range_start, int(value))


def _apply_breakeven(app: AppConfig, s: StrategyConfig, value) -> None:
    s.breakeven = value is not None
    if value is not None:
        s.breakeven_trigger_r = float(value)


def _apply_news(app: AppConfig, s: StrategyConfig, value) -> None:
    """Switch the news filter for the whole session.

    The listed DATES are deliberately left alone. Clearing them — which the
    engine grids do — turns `only` into a session that can never trade, and
    silently drops the per-category calendars the config was written around.
    Only the mode changes here; which dates are news days is the config's
    business.
    """
    mode = str(value).strip().lower()
    s.news_mode = mode
    s.news_trading = mode
    for _key, _label, cat in s.news.items():
        cat.mode = mode


def _apply_instrument(app: AppConfig, s: StrategyConfig, value) -> None:
    """Nothing — the instrument is chosen before the config is built.

    It selects which market's bars, contract details and session defaults the
    combination starts from, so it cannot be a field written afterwards. See
    `_base_config`.
    """


def _engine_option(name: str) -> Callable:
    def apply(app: AppConfig, s: StrategyConfig, value) -> None:
        s.engine_options = dict(s.engine_options or {})
        s.engine_options[name] = value
    return apply


# --- the "NOW" column -----------------------------------------------------
_CURRENT: Dict[str, Callable[[StrategyConfig, AppConfig], Any]] = {
    "instrument": lambda s, a: s.instrument or "",
    "session": lambda s, a: f"{s.range_start}-{s.range_end}",
    "range_start": lambda s, a: s.range_start,
    "range_end": lambda s, a: s.range_end,
    "orb_minutes": lambda s, a: window_minutes(s.range_start, s.range_end),
    "stop_time": lambda s, a: s.stop_time,
    "signal_timeframe": lambda s, a: s.signal_timeframe,
    "risk_reward": lambda s, a: s.risk_reward,
    "sl_mode": lambda s, a: s.sl_mode,
    "lots": lambda s, a: s.lots,
    "max_trades_per_session": lambda s, a: s.max_trades_per_session,
    "breakeven": lambda s, a: (f"{s.breakeven_trigger_r:g}R" if s.breakeven
                               else "off"),
    "pullback_entry": lambda s, a: s.pullback_entry,
    "require_range_reentry": lambda s, a: s.require_range_reentry,
    "close_at_stop_time": lambda s, a: s.close_at_stop_time,
    "news": lambda s, a: NEWS_LABEL.get(s.news_trading, s.news_trading),
    "spread_points": lambda s, a: a.backtest.spread_points,
    "slippage_points": lambda s, a: a.backtest.slippage_points,
    "commission_per_lot_per_side":
        lambda s, a: a.backtest.commission_per_lot_per_side,
}


# ==========================================================================
# The catalogue
# ==========================================================================
def catalog(rc) -> Dict[str, ParamSpec]:
    """Every setting this engine's config can be optimised over, in order.

    `rc` is a `RunConfig` — the engine's own master config file, parsed. Two
    parts of the catalogue depend on it and cannot be a static table:

      * `instrument` exists only when the file declares instruments, and its
        values are the ones it declares;
      * the engine's own options come from its `EngineSettings` subclass, so
        `orb_reverse` offers `sl_range_mult`, `direction` and `sl_anchor`
        while `orb` (which has no options) offers none — and an engine added
        tomorrow offers whatever it declares, with no edit to this file.
    """
    app = rc.app
    out: Dict[str, ParamSpec] = {}

    def add(spec: ParamSpec) -> None:
        out[spec.key] = spec

    names = sorted(app.instruments or {})
    if names:
        add(ParamSpec(
            key="instrument", label="instrument", group="market", order=1,
            help="which market to trade — each gets the whole grid",
            kind="choice", values=tuple(names), choices=tuple(names),
            apply=_apply_instrument, tag=lambda v: str(v)))

    add(ParamSpec(
        key="session", label="session window", group="window", order=10,
        help="ASIA / LONDON / NEW_YORK — moves the window, keeps its length",
        kind="choice", values=tuple(SESSION_ORDER), choices=tuple(SESSION_ORDER),
        apply=_apply_session, tag=lambda v: str(v).upper()))
    add(ParamSpec(
        key="range_start", label="range start", group="window", order=15,
        help="a custom range start, HH:MM — shifts the window, keeps its length",
        kind="time", values=(), apply=_apply_range_start,
        tag=lambda v: f"S{_hhmm(v)}"))
    add(ParamSpec(
        key="orb_minutes", label="opening-range length", group="window",
        order=20, help="how many minutes the range is built from",
        kind="int", values=ORB_MINUTES, apply=_apply_orb_minutes,
        tag=lambda v: f"ORB{int(v)}"))
    add(ParamSpec(
        key="range_end", label="range end", group="window", order=25,
        help="a custom range end, HH:MM (use this OR orb_minutes)",
        kind="time", values=(), apply=_set("range_end"),
        tag=lambda v: f"E{_hhmm(v)}"))
    add(ParamSpec(
        key="stop_time", label="stop time", group="window", order=30,
        help="be flat by this time; \"0\" means run to the next range start",
        kind="time", values=(), apply=_set("stop_time"),
        tag=lambda v: f"T{_hhmm(v)}"))
    add(ParamSpec(
        key="signal_timeframe", label="signal timeframe", group="window",
        order=35, help="the bar size the range and the breakout are read on",
        kind="text", values=TIMEFRAMES, apply=_set("signal_timeframe"),
        tag=lambda v: str(v).upper()))

    add(ParamSpec(
        key="risk_reward", label="risk:reward", group="trade", order=40,
        help="take profit as a multiple of the trade's own risk",
        kind="number", values=RISK_REWARD, apply=_set("risk_reward"),
        tag=lambda v: f"RR{_num(v)}"))
    add(ParamSpec(
        key="sl_mode", label="stop loss", group="trade", order=41,
        help="mid_range = the range midpoint, full_range = the far side",
        kind="choice", values=SL_MODES, choices=SL_MODES,
        apply=_set("sl_mode"),
        tag=lambda v: "MID" if v == SL_MIDPOINT else "FULL"))
    add(ParamSpec(
        key="lots", label="lot size", group="trade", order=42,
        help="position size — note net P&L is not comparable across it",
        kind="number", values=(), apply=_set("lots"),
        tag=lambda v: f"LOT{_num(v)}"))
    add(ParamSpec(
        key="breakeven", label="break-even trigger", group="trade", order=43,
        help="move the stop to the entry at N x risk; 'off' disables it",
        kind="text", values=BREAKEVENS, apply=_apply_breakeven,
        tag=lambda v: "NOBE" if v is None else f"BE{_num(v)}",
        show=lambda v: "off" if v is None else f"{float(v):g}R"))
    add(ParamSpec(
        key="pullback_entry", label="pullback entry", group="trade", order=44,
        help="enter on a return to the broken level instead of on the break",
        kind="bool", values=(False, True), apply=_set("pullback_entry"),
        tag=lambda v: "PULLBACK" if v else "BREAKOUT"))
    add(ParamSpec(
        key="require_range_reentry", label="re-arm on re-entry", group="trade",
        order=45,
        help="re-arm only after a bar closes back inside the range",
        kind="bool", values=(True, False), apply=_set("require_range_reentry"),
        tag=lambda v: "REENTRY" if v else "NOREENTRY"))

    add(ParamSpec(
        key="max_trades_per_session", label="trades per session",
        group="filter", order=46,
        help="1 = R, 2 = RR, 3 = RRR, 0 = unlimited",
        kind="int", values=TRADE_CAPS, apply=_set("max_trades_per_session"),
        tag=lambda v: CAP_TAG.get(int(v), f"N{int(v)}")))
    add(ParamSpec(
        key="close_at_stop_time", label="flatten at stop time", group="filter",
        order=47, help="close any open position when the session ends",
        kind="bool", values=(True, False), apply=_set("close_at_stop_time"),
        tag=lambda v: "CLOSE" if v else "HOLD"))
    add(ParamSpec(
        key="news", label="news days", group="filter", order=48,
        help="on = trade through them, off = skip them, only = trade just them",
        kind="choice", values=NEWS, choices=tuple(NEWS_MODES),
        aliases={label: mode for mode, label in NEWS_LABEL.items()},
        apply=_apply_news, tag=lambda v: NEWS_LABEL.get(v, str(v).upper()),
        show=lambda v: NEWS_LABEL.get(v, v)))

    add(ParamSpec(
        key="spread_points", label="spread (points)", group="costs", order=60,
        help="dealing cost paid on entry — worth sweeping to test robustness",
        kind="number", values=(), apply=_set_backtest("spread_points"),
        tag=lambda v: f"SPR{_num(v)}"))
    add(ParamSpec(
        key="slippage_points", label="slippage (points)", group="costs",
        order=61, help="points given up on entry and on exit",
        kind="number", values=(), apply=_set_backtest("slippage_points"),
        tag=lambda v: f"SLP{_num(v)}"))
    add(ParamSpec(
        key="commission_per_lot_per_side", label="commission", group="costs",
        order=62, help="money per lot per side",
        kind="number", values=(),
        apply=_set_backtest("commission_per_lot_per_side"),
        tag=lambda v: f"COM{_num(v)}"))

    out.update(_engine_params(rc))
    return out


def _engine_params(rc) -> Dict[str, ParamSpec]:
    """This engine's own options, read off its `EngineSettings` subclass.

    The suggested values come from the engine's `grid.py` when it declares the
    same axis, so `sl_range_mult` here offers exactly what a sweep would run.
    An option the grid says nothing about still appears — with its current
    value as the only suggestion — because "not in the standard grid" is not
    the same as "not optimisable".
    """
    settings_cls = engine_spec(rc.engine).settings_cls
    if settings_cls is None:
        return {}
    axes = _grid_axes(rc.engine)
    current = rc.settings()
    out: Dict[str, ParamSpec] = {}
    for i, f in enumerate(dc_fields(settings_cls)):
        suggested = axes.get(f.name)
        if suggested is None:
            value = getattr(current, f.name, None) if current is not None \
                else f.default
            suggested = () if value is None else (value,)
        sample = next((v for v in suggested if v is not None), None)
        kind = ("number" if isinstance(sample, float) else
                "int" if isinstance(sample, bool) is False
                and isinstance(sample, int) else "text")
        choices = tuple(suggested) if kind == "text" and len(suggested) > 1 \
            else ()
        short = _initials(f.name)
        out[f"opt.{f.name}"] = ParamSpec(
            key=f"opt.{f.name}", label=f.name, group=f"{rc.engine} options",
            order=90 + i,
            help=f"engine option — {rc.engine}",
            kind=kind, values=tuple(suggested), choices=choices,
            apply=_engine_option(f.name), tag=_option_tag(short),
            read=lambda s, a, _n=f.name: (s.engine_options or {}).get(_n, ""))
    return out


def _option_tag(short: str) -> Callable[[Any], str]:
    """`sl_range_mult=0.75` -> `SRM0p75`, `direction=reverse` -> `DREVERSE`."""
    def tag(value) -> str:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return f"{short}{str(value).upper()}"
        return f"{short}{_num(value)}"
    return tag


def _grid_axes(engine: str) -> Dict[str, Sequence]:
    """`AXES` from the engine's `grid.py`, or `{}` if it declares none."""
    import importlib
    try:
        module = engine_spec(engine).strategy_cls.__module__.rsplit(".", 1)[0]
        grid = importlib.import_module(f"{module}.grid")
    except (ImportError, ValueError):                    # pragma: no cover
        return {}
    return dict(getattr(grid, "AXES", {}) or {})


# ==========================================================================
# Selection -> configurations
# ==========================================================================
@dataclass
class OptItem:
    """One combination: the settings it stands for, and the config that runs it."""
    run_name: str
    cfg: AppConfig
    engine: str
    instrument: str
    params: Dict[str, Any] = field(default_factory=dict)

    def row(self) -> Dict[str, Any]:
        """The flat record written to the results CSV — the axes, not the config."""
        out: Dict[str, Any] = {"run_name": self.run_name, "engine": self.engine}
        if self.instrument:
            out["instrument"] = self.instrument
        out.update(self.params)
        return out


# ==========================================================================
# The plan file
# ==========================================================================
#: Where an optimisation is written down. One section per engine, at the
#: project root, so a grid is something you EDIT and re-run rather than a
#: command line you have to remember:
#:
#:     orb:
#:       risk_reward: [1, 2, 3]
#:       breakeven:   ["off", 1.0, 1.5]
#:
#:     orb_reverse:
#:       opt.sl_range_mult: [0.5, 1.0, 1.5]
#:
#: Deliberately NOT a block inside each engine's `config.yaml`. That file
#: describes how the engine TRADES, and is the thing a live run reads; a list
#: of values to try is a research question about it, changes far more often,
#: and must never be mistaken for what the strategy is set to.
PLAN_FILE = "optimize.yaml"

#: Keys in a section that are settings for the TOOL, not settings to vary.
#: `fit`, `step`, `anchored`, `select` and `top_k` belong to
#: tools/walk_optimize.py and `sort`, `top` and `save_trades` to
#: tools/optimize.py; `out_dir` and `min_trades` are read by both. They share
#: one section deliberately — the grid you optimise is the grid you walk
#: forward, and keeping them apart would mean maintaining it twice.
PLAN_RESERVED = ("out_dir", "sort", "top", "min_trades", "save_trades",
                 "fit", "step", "anchored", "select", "top_k")


@dataclass
class Plan:
    """One engine's section of a plan file."""
    axes: Dict[str, Any] = field(default_factory=dict)
    options: Dict[str, Any] = field(default_factory=dict)
    path: str = ""
    #: True when the file exists but says nothing about this engine — which is
    #: not an error, and must not be reported as one: it is how a shipped
    #: template with every line commented out arrives.
    empty: bool = True


def rel_path(path: str) -> str:
    """A path as a message should show it — relative when that is possible.

    `os.path.relpath` RAISES on Windows when the two paths are on different
    drives, and a tool must not die while formatting a banner line.
    """
    try:
        return os.path.relpath(path)
    except ValueError:                                    # different drives
        return os.path.abspath(path)


#: the old private spelling, kept because this module uses it in messages
_where = rel_path


def default_plan_path() -> str:
    """`optimize.yaml` beside the repo, not beside the working directory.

    Anchored on the `orb` PACKAGE rather than counted as `..` from this file.
    Counting is what broke when this module was grouped into `orb/optimizer/`:
    one extra directory turned the repo root into `orb/`, and every tool
    silently reported "nothing to choose between" instead of reading the plan.
    The package's own location cannot drift that way.
    """
    import orb
    root = os.path.dirname(os.path.dirname(os.path.abspath(orb.__file__)))
    return os.path.join(root, PLAN_FILE)


def read_plan(engine: str, path: Optional[str] = None) -> Plan:
    """The plan for one engine.

    Accepts three shapes, because all three exist in the wild:

      * engine-sectioned YAML — `optimize.yaml`, the normal case;
      * a flat mapping of axis -> values, for a file that only ever describes
        one engine;
      * the JSON `--save-plan` writes, `{"engine": ..., "params": {...}}`.

    A missing default file is not an error — most runs do not use one.
    """
    path = path or default_plan_path()
    if not os.path.exists(path):
        return Plan(path=path)
    raw = _read_plan_file(path)
    if not isinstance(raw, dict):
        raise ValueError(
            f"{_where(path)}: expected a mapping of setting -> list of values.")

    # the JSON --save-plan writes
    if isinstance(raw.get("params"), dict):
        named = str(raw.get("engine") or engine).strip().lower()
        if named != str(engine).strip().lower():
            raise ValueError(
                f"{_where(path)} is a plan for the '{named}' engine, but this run is "
                f"'{engine}'.")
        return _split_plan(raw["params"], path)

    sectioned = {k: v for k, v in raw.items() if isinstance(v, dict)}
    if sectioned:
        # A file with engine sections. Missing this engine is silence, not an
        # error: one file describes several engines and you run one at a time.
        section = sectioned.get(str(engine).strip().lower())
        if section is None:
            return Plan(path=path)
        return _split_plan(section, path)
    return _split_plan(raw, path)


def _split_plan(section: Mapping[str, Any], path: str) -> Plan:
    axes, options = {}, {}
    for key, value in dict(section or {}).items():
        name = str(key).strip()
        if name in PLAN_RESERVED:
            options[name] = value
        elif value is None:
            continue                       # a commented-out axis left as null
        elif not isinstance(value, (list, tuple)):
            raise ValueError(
                f"{_where(path)}: {name} must be a list of the values to try, "
                f"e.g. [1, 2, 3] (got {value!r}).")
        else:
            axes[name] = list(value)
    return Plan(axes=axes, options=options, path=path,
                empty=not axes and not options)


def _read_plan_file(path: str):
    if path.lower().endswith(".json"):
        import json
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    try:
        import yaml
    except ImportError:                                   # pragma: no cover
        raise SystemExit(
            f"Reading {os.path.basename(path)} needs PyYAML — "
            f"`pip install pyyaml`") from None
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh.read()) or {}


# ==========================================================================
def parse_selection(rc, raw: Mapping[str, Any],
                    where: str = "") -> Dict[str, List[Any]]:
    """`{"risk_reward": "1,2,3"}` -> `{"risk_reward": [1.0, 2.0, 3.0]}`.

    Accepts a comma-separated string or an already-split list, so the same
    function serves the command line, the interactive prompt and a saved plan.
    Keys are returned in CATALOGUE order rather than the order they were
    written, so two commands that name the same axes produce the same run
    names and the same CSV column order.
    """
    specs = catalog(rc)
    unknown = [k for k in raw if k not in specs]
    if unknown:
        raise ValueError(
            f"{where + ': ' if where else ''}unknown setting(s) "
            f"{sorted(unknown)} for the '{rc.engine}' engine. "
            f"Run with --list to see what can be optimised.")
    out: Dict[str, List[Any]] = {}
    for key in specs:
        if key not in raw:
            continue
        values = raw[key]
        if isinstance(values, str):
            values = [v.strip() for v in values.split(",") if v.strip()]
        elif not isinstance(values, (list, tuple)):
            values = [values]
        if not values:
            raise ValueError(f"{key}: no values given.")
        spec = specs[key]
        try:
            parsed = [_breakeven(v) if key == "breakeven" else spec.parse(v)
                      for v in values]
        except ValueError as exc:
            raise ValueError(f"{where + ': ' if where else ''}{exc}") from None
        # A repeated value would run the same backtest twice and then be
        # counted twice in every by-axis average.
        seen, unique = set(), []
        for v in parsed:
            marker = repr(v)
            if marker not in seen:
                seen.add(marker)
                unique.append(v)
        out[key] = unique
    return out


#: Axes that overwrite another catalogue entry when both are in play. Used to
#: report what a run HOLDS: with `session` selected, printing "range_start=09:30
#: held at the config's value" is false — the session axis moves it every
#: combination. Naming the pairs here keeps that claim honest.
SHADOWS: Dict[str, Sequence[str]] = {
    "session": ("range_start", "range_end", "stop_time"),
    "range_start": ("range_end",),
    "orb_minutes": ("range_end",),
    "range_end": ("orb_minutes",),
}


def shadowed(selection: Mapping[str, Sequence]) -> set:
    """Which catalogue entries the SELECTED axes will overwrite anyway."""
    out = set()
    for key in selection:
        out.update(SHADOWS.get(key, ()))
    return out - set(selection)


def count(selection: Mapping[str, Sequence]) -> int:
    """How many backtests the selection comes to."""
    total = 1
    for values in selection.values():
        total *= max(1, len(values))
    return total


def instruments_in(rc, selection: Mapping[str, Sequence]) -> List[str]:
    """Which instruments the grid really trades.

    The axis when it is selected. Otherwise exactly ONE — the instrument of
    the session each combination is built from — because every combination is
    a single-session run. Returning every enabled session's instrument here
    would load gigabytes of bars the grid never looks at, and would print a
    banner claiming a breadth the run does not have.
    """
    chosen = [str(v) for v in selection.get("instrument", []) if str(v)]
    if chosen:
        return chosen
    seed = _seed_session(rc.app, "")
    name = (seed.instrument if seed else "") or ""
    if name:
        return [name]
    return [str(x) for x in (rc.app.instruments or {})]


def base_session(rc, instrument: str = "") -> StrategyConfig:
    """The session a combination starts from, for `instrument`.

    Public because the command line prints what is being HELD, and the honest
    answer is "whatever this session says", not "the DEFAULTS block".
    """
    seed = _seed_session(rc.app, instrument)
    return copy.deepcopy(seed) if seed is not None         else copy.deepcopy(rc.app.strategy)


def build_items(rc, selection: Mapping[str, Sequence]) -> List[OptItem]:
    """Every combination of the selected settings, each a ready-to-run config.

    The base for each one is the session the config would REALLY have run for
    that instrument — not the DEFAULTS block, and not a fresh `StrategyConfig`.
    That is what makes "optimise risk:reward, leave the rest alone" mean what
    it says: a per-instrument lot size, a custom stop time, an engine option
    set in the file, all survive into every combination untouched unless they
    are themselves an axis.
    """
    specs = catalog(rc)
    selection = {k: list(v) for k, v in selection.items() if v}
    if not selection:
        raise ValueError(
            "Nothing selected — name at least one setting to optimise.")
    keys = [k for k in specs if k in selection]
    ordered = sorted(keys, key=lambda k: specs[k].order)

    base = copy.deepcopy(rc.app)
    base.backtest.dbn_paths = rc.data_paths()

    seen: Dict[str, int] = {}
    out: List[OptItem] = []
    for combo in itertools.product(*(selection[k] for k in keys)):
        params = dict(zip(keys, combo))
        instrument = str(params.get("instrument", "") or "")
        cfg, session = _base_config(rc, base, instrument)
        for key in ordered:
            specs[key].apply(cfg, session, params[key])
        _finish(cfg, session)

        name = "_".join(specs[k].tag(params[k]) for k in keys) or "BASE"
        name = safe_name(name)
        if name in seen:                     # two axes tagging the same way
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 1
        session.name = name
        cfg.sessions = {name: session}
        out.append(OptItem(run_name=name, cfg=cfg, engine=session.engine,
                           instrument=session.instrument or instrument,
                           params={k: specs[k].show(params[k]) for k in keys}))
    return out


def base_item(rc, instrument: str = "") -> OptItem:
    """The config exactly as written, as one more combination.

    The control arm. A walk-forward that beats nothing is not a result, and
    "nothing" here means the settings the config already has — so the same
    machinery has to be able to produce that run too, over the same bars, with
    the same statistics.
    """
    base = copy.deepcopy(rc.app)
    base.backtest.dbn_paths = rc.data_paths()
    cfg, session = _base_config(rc, base, instrument)
    _finish(cfg, session)
    session.name = "BASE"
    cfg.sessions = {"BASE": session}
    return OptItem(run_name="BASE", cfg=cfg, engine=session.engine,
                   instrument=session.instrument or instrument, params={})


def _base_config(rc, base: AppConfig, instrument: str):
    """A fresh config narrowed to one instrument, collapsed to one session."""
    cfg = copy.deepcopy(base)
    declared = cfg.instruments or {}
    if instrument:
        if instrument not in declared:
            raise ValueError(
                f"Unknown instrument '{instrument}'. Declared in "
                f"{rc.path}: {sorted(declared)}.")
        cfg.instruments = {instrument: copy.deepcopy(declared[instrument])}
        if declared[instrument].data:
            cfg.backtest.dbn_paths = list(declared[instrument].data)

    seed = _seed_session(base, instrument)
    if seed is not None:
        cfg.strategy = copy.deepcopy(seed)
    session = cfg.use_single_session("OPT", instrument=instrument or None)
    # A backtest per combination, hundreds of them: a journal line per bar
    # would bury the results and cost more time than the backtest.
    session.log_level = "none"
    return cfg, session


def _seed_session(app: AppConfig, instrument: str) -> Optional[StrategyConfig]:
    """The session a combination starts from.

    The first ENABLED session trading this instrument — the one the config
    would really have run. Falling back to `strategy` (the DEFAULTS block)
    keeps a config with no sessions at all working, which is what the research
    tools have always assumed.
    """
    candidates = [s for s in app.enabled_sessions()
                  if not instrument or (s.instrument or "") == instrument]
    if not candidates:
        candidates = [s for s in app.sessions.values()
                      if not instrument or (s.instrument or "") == instrument]
    return candidates[0] if candidates else None


def _finish(cfg: AppConfig, session: StrategyConfig) -> None:
    """Validate the engine options and let the engine write itself in.

    An engine whose settings have `apply_to_session` (the reversal's does) must
    get the chance to run it: that is where a stop multiplier reaches the parts
    of the session the strategy actually reads. Calling `settings_for` also
    means a bad value fails HERE, while the grid is being built, instead of
    three hundred backtests later.
    """
    from ..registry import settings_for
    settings = settings_for(session.engine, session.engine_options)
    if settings is None:
        return
    applier = getattr(settings, "apply_to_session", None)
    if callable(applier):
        applier(session)
    else:
        session.engine_options = settings.to_options()


# ==========================================================================
# Shared by the tools
# ==========================================================================
def load_bars(rc, instruments, start, end):
    """Every bar a grid needs, loaded once.

    They must cover every instrument in the GRID, not just the first
    combination's: the bars are shared by every configuration, and
    `MultiEngine` routes each bar to the session that trades it, so a run only
    ever sees its own market.

    Lives here rather than in one of the tools because two of them load bars
    the same way, and the day those two disagreed would be the day a
    walk-forward silently measured a different market from the optimisation it
    was checking.
    """
    from ..backtest import load_instrument_bars, make_clock
    from ..logger import RbeaLogger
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


def show_value(spec: ParamSpec, value) -> str:
    """One value, spelled the way this axis prints it."""
    shown = spec.show(value)
    return f"{shown:g}" if isinstance(shown, float) else str(shown)


def suggestions(spec: ParamSpec) -> str:
    if not spec.values:
        return "(no default — give your own)"
    return ", ".join(show_value(spec, v) for v in spec.values)


def describe_catalog(rc, specs: Mapping[str, ParamSpec]) -> str:
    """The numbered list of everything that can be optimised, as text.

    Returned rather than printed so every tool shows the identical list — the
    catalogue is the user-facing vocabulary, and two tools disagreeing about it
    would be worse than either of them being wrong.
    """
    session = next(iter(rc.app.enabled_sessions()), rc.app.strategy)
    lines = [f"  SETTINGS AVAILABLE — {rc.engine}   ({rel_path(rc.path)})",
             "  " + "-" * 96,
             f"  {'#':>3}  {'SETTING':<28}{'NOW':<18}SUGGESTED VALUES",
             "  " + "-" * 96]
    group = None
    for i, (key, spec) in enumerate(specs.items(), 1):
        if spec.group != group:
            group = spec.group
            lines.append(f"  {'':>3}  {group.upper()}")
        now = spec.current(session, rc.app)
        now = f"{now:g}" if isinstance(now, float) else str(now)
        lines.append(f"  {i:>3}  {key:<28}{now[:17]:<18}"
                     f"{suggestions(spec)[:48]}")
    lines.append("  " + "-" * 96)
    lines.append("  Anything not chosen keeps the value your config file "
                 "gives it.")
    return "\n".join(lines)


# ==========================================================================
# Results
# ==========================================================================
#: (column, stat key) — the order the results CSV and the table use.
#: The headline block first: the figures a configuration is judged on.
METRICS: Sequence = (
    ("trades", "total_trades"),
    ("win_rate", "win_rate"),
    ("net_profit", "net_profit"),
    ("max_dd_money", "max_dd_money"),
    ("max_dd_pct", "max_dd_pct"),
    ("profit_factor", "profit_factor"),
    ("sharpe", "sharpe_per_trade"),
    ("expectancy", "expectancy"),
    ("avg_r", "avg_r"),
    ("total_r", "total_r"),
    ("max_consec_wins", "max_consecutive_wins"),
    ("max_consec_losses", "max_consecutive_losses"),
    ("recovery_factor", "recovery_factor"),
    # everything else, for the CSV
    ("wins", "wins"),
    ("losses", "losses"),
    ("breakeven_trades", "breakeven"),
    ("return_pct", "return_pct"),
    ("gross_profit", "gross_profit"),
    ("gross_loss", "gross_loss"),
    ("avg_win", "avg_win"),
    ("avg_loss", "avg_loss"),
    ("largest_win", "largest_win"),
    ("largest_loss", "largest_loss"),
    ("max_consec_wins_profit", "max_consecutive_wins_profit"),
    ("max_consec_losses_loss", "max_consecutive_losses_loss"),
    ("long_trades", "long_trades"),
    ("short_trades", "short_trades"),
    ("long_net", "long_net"),
    ("short_net", "short_net"),
    ("avg_duration_min", "avg_duration_min"),
    ("commission_total", "commission_total"),
    ("final_balance", "final_balance"),
)

#: what the terminal table shows, in order — the rest stays in the CSV
TABLE_COLUMNS: Sequence = ("trades", "win_rate", "net_profit", "max_dd_money",
                           "max_dd_pct", "profit_factor", "sharpe",
                           "expectancy", "avg_r", "max_consec_wins",
                           "max_consec_losses", "recovery_factor")

#: how each is displayed: (heading, width, format)
FORMAT: Dict[str, tuple] = {
    "trades": ("TRADES", 7, "{:,.0f}"),
    "win_rate": ("WIN%", 6, "{:.1f}"),
    "net_profit": ("NET P&L", 13, "{:,.0f}"),
    "max_dd_money": ("MAX DD", 12, "{:,.0f}"),
    "max_dd_pct": ("DD%", 6, "{:.1f}"),
    "profit_factor": ("PF", 6, "{:.2f}"),
    "sharpe": ("SHARPE", 7, "{:.2f}"),
    "expectancy": ("EXPECT", 9, "{:,.0f}"),
    "avg_r": ("AVG R", 7, "{:.2f}"),
    "total_r": ("TOTAL R", 9, "{:.1f}"),
    "max_consec_wins": ("MAX W", 6, "{:.0f}"),
    "max_consec_losses": ("MAX L", 6, "{:.0f}"),
    "recovery_factor": ("RECOV", 7, "{:.2f}"),
}

#: metrics where a bigger number is better, for `--sort`
HIGHER_IS_BETTER = {"trades", "win_rate", "net_profit", "profit_factor",
                    "sharpe", "expectancy", "avg_r", "total_r",
                    "recovery_factor", "return_pct", "max_consec_wins",
                    "final_balance",
                    # not a results column — `orb.walkforward.fit_row` adds it
                    # for `--select`, so it never appears in the grid CSV.
                    "t_stat"}


def by_axis(df, axis: str):
    """What one setting is worth on its own, averaged over everything else.

    The single most useful table in an optimisation: the best ROW may be a
    fluke of one combination, but a value that wins its own column across every
    other setting is a value the data actually likes.

    Analysis, not presentation — the console tables, the by-setting CSVs and
    the HTML report all read it, so it belongs here rather than in one of the
    tools.
    """
    import pandas as pd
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


def metrics(result) -> Dict[str, Any]:
    """One finished backtest -> one row of performance statistics.

    Every figure comes from `orb.report.compute_stats`, which is what the HTML
    report and the sweep already use — so a number here and the same number in
    a full report can never disagree.
    """
    from ..reporting.report import compute_stats
    stats = compute_stats(result)
    row: Dict[str, Any] = {}
    for column, key in METRICS:
        value = stats.get(key)
        if isinstance(value, float) and math.isnan(value):
            value = None
        row[column] = value
    return row


def empty_metrics() -> Dict[str, Any]:
    """A row of zeros — for a combination that failed, so it still appears.

    Dropping a failed configuration would quietly shrink the grid and make the
    by-axis averages a different population from the one that was asked for.
    """
    return {column: 0 for column, _ in METRICS}
