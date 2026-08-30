"""Walk-forward: optimise on the past, trade the next stretch, repeat.

The problem with an optimisation
--------------------------------
`tools/optimize.py` runs a grid over one period and ranks it. The top row is
the best row *of that period*, and part of what makes it the best row is luck
that will not repeat. Reported as a result, it is a promise the settings cannot
keep — the more combinations you run, the larger the exaggeration.

Walk-forward removes the circularity without pretending an edge lasts forever:

    for each step through the history:
        FIT   look only at the window BEFORE this one
              rank the combinations, take the best
        TEST  trade that choice through the next window, and record it

Every recorded trade happens on data the choice never saw, and the choice is
always recent — which is how an account is really traded. Stitch the test
windows together and you have an equity curve that could have been achieved by
following the procedure, rather than one achieved by knowing the answer.

Why this is fast, and why it is exact
-------------------------------------
Each combination is run ONCE over the whole history and its trades are kept.
Every window is then a SLICE of that record. Twenty windows over a hundred
combinations costs a hundred backtests, not two thousand.

That is exact, not an approximation, because of two properties of this engine:

  * **lots are fixed** — `lot = normalize_lot(cfg.lots)`, never a fraction of
    the balance, and no margin or balance check can refuse an order. So a
    trade's P&L does not depend on the balance before it;
  * **sessions are independent** — a session builds its own range, arms its own
    breakout and (by default) is flat at its stop time.

So the trades a window-restricted run would have produced are precisely the
trades whose SESSION falls in that window. `balance_after` is the one figure
that does depend on history, and `slice_metrics` rebases it, so a window's
drawdown is measured from the balance that window started with.

If either property ever stops holding — position sizing from equity, a margin
model, a filter that reads the account — this shortcut stops being exact and
each window would have to be run for real. `tests/test_walkforward.py` locks
the equivalence down against a real re-run.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence

#: How long a window is. `2w` = two weeks, `3m` = three months, `45d`, `1y`.
#: Months and years are CALENDAR steps, not 30- and 365-day approximations, so
#: "optimise on three months" lands on the same day of the month each time.
SPAN = re.compile(r"^\s*(\d+)\s*([dwmy])\s*$", re.I)
SPAN_WORDS = {"d": "day", "w": "week", "m": "month", "y": "year"}

#: below this many trades a t-statistic is not a measurement, it is a
#: rounding error with a decimal point.
MIN_T_STAT_TRADES = 3


def parse_span(text: str):
    """`"2w"` -> a two-week offset. Anything else raises, naming the spelling."""
    match = SPAN.match(str(text))
    if not match:
        raise ValueError(
            f"a period is a number and a unit — 14d, 2w, 3m, 1y (got "
            f"{text!r}).")
    import pandas as pd
    n, unit = int(match.group(1)), match.group(2).lower()
    if n <= 0:
        raise ValueError(f"a period must be longer than zero (got {text!r}).")
    return pd.DateOffset(**{{"d": "days", "w": "weeks", "m": "months",
                             "y": "years"}[unit]: n})


def span_label(text: str) -> str:
    match = SPAN.match(str(text))
    if not match:
        return str(text)
    n, unit = int(match.group(1)), match.group(2).lower()
    word = SPAN_WORDS[unit]
    return f"{n} {word}" + ("s" if n != 1 else "")


# ==========================================================================
@dataclass
class Window:
    """One fit window and the test window that follows it.

    Both ends are dates, `start` inclusive and `end` EXCLUSIVE, so consecutive
    test windows tile the history without a day belonging to two of them.
    """
    index: int
    fit_start: date
    fit_end: date            # exclusive — and the first day of the test window
    test_start: date
    test_end: date           # exclusive

    @property
    def label(self) -> str:
        return f"{self.test_start:%Y-%m-%d}..{self.last_test_day:%Y-%m-%d}"

    @property
    def last_test_day(self) -> date:
        from datetime import timedelta
        return self.test_end - timedelta(days=1)

    def row(self) -> Dict[str, Any]:
        return {"window": self.index, "fit_start": str(self.fit_start),
                "fit_end": str(self.fit_end - _one_day()),
                "test_start": str(self.test_start),
                "test_end": str(self.last_test_day)}


def _one_day():
    from datetime import timedelta
    return timedelta(days=1)


def windows(start, end, fit: str, step: str,
            anchored: bool = False) -> List[Window]:
    """Tile `start`..`end` into fit/test pairs.

    The first test window opens one `fit` after the data starts — there is
    nothing to fit on before that. Every following one opens `step` later, so
    the test windows tile the remaining history end to end and no trade is
    counted twice or missed.

    `anchored` makes the fit window grow instead of slide: it always begins at
    the first day of data. Use it when you believe old data still says
    something; leave it off when you believe the market changes.

    The final window is kept even when it is SHORTER than a full step — it is
    real out-of-sample time, and dropping it would quietly end the test early.
    """
    import pandas as pd
    first = pd.Timestamp(start).normalize()
    last = pd.Timestamp(end).normalize()
    if last < first:
        raise ValueError(f"the period ends before it starts: {start} .. {end}")
    fit_off, step_off = parse_span(fit), parse_span(step)

    out: List[Window] = []
    test_start = first + fit_off
    while test_start <= last:
        test_end = min(test_start + step_off, last + _one_day())
        fit_start = first if anchored else max(first, test_start - fit_off)
        if fit_start >= test_start:                # a fit window with no days
            break
        out.append(Window(index=len(out) + 1,
                          fit_start=fit_start.date(),
                          fit_end=test_start.date(),
                          test_start=test_start.date(),
                          test_end=test_end.date()))
        test_start = test_start + step_off
    if not out:
        raise ValueError(
            f"No window fits in {first:%Y-%m-%d}..{last:%Y-%m-%d} with a "
            f"{span_label(fit)} fit and a {span_label(step)} step. Shorten "
            f"one of them, or widen the period.")
    return out


# ==========================================================================
def trade_date(trade) -> date:
    """Which day a trade BELONGS to — its session, not its exit.

    A session that runs past midnight exits on the following calendar day.
    Filing that trade under the exit date would move it into the next window,
    where the settings that took it were never chosen.
    """
    when = getattr(trade, "session_start", None) or trade.entry_time
    return when.date() if isinstance(when, datetime) else when


def slice_trades(trades: Sequence, start: date, end: date) -> List:
    """Every trade whose session falls in `start` <= day < `end`."""
    return [t for t in trades if start <= trade_date(t) < end]


def slice_metrics(trades: Sequence, initial_balance: float) -> Dict[str, Any]:
    """The full statistics row for a slice of a trade record.

    `balance_after` is rebased onto `initial_balance` first. Without that, a
    window's drawdown percentage would be measured against whatever the
    account happened to hold at that point in the FULL run — so the same window
    would report a different drawdown depending on how well the months before
    it went, which is not a property of the window.
    """
    from .optimize import empty_metrics, metrics
    if not trades:
        row = empty_metrics()
        row["final_balance"] = float(initial_balance)
        return row
    return metrics(as_result(trades, initial_balance))


def t_stat(trades: Sequence) -> float:
    """How much of a combination's edge is evidence rather than luck.

        t = mean(R) / sd(R) * sqrt(n)

    `avg_r` asks how big the edge looked. This asks how likely that size is to
    be real, and the `sqrt(n)` is the whole point of it: ten trades averaging
    +0.50 R is a weaker claim than sixty averaging +0.20 R, and a plain average
    ranks them the other way round.

    Returns `-inf` for a slice too thin to have a spread at all, so a
    combination with two lucky trades sorts last instead of first. A slice with
    no losing variance (every trade identical) would divide by zero, so a
    floor is used — that case is a degenerate configuration, not a perfect one.
    """
    rs = [float(getattr(t, "r_multiple", 0.0) or 0.0) for t in trades]
    n = len(rs)
    if n < MIN_T_STAT_TRADES:
        return float("-inf")
    mean = sum(rs) / n
    var = sum((r - mean) ** 2 for r in rs) / n
    return mean / max(var ** 0.5, 1e-9) * (n ** 0.5)


def fit_row(trades: Sequence, initial_balance: float) -> Dict[str, Any]:
    """A statistics row for ranking on: `slice_metrics` plus `t_stat`.

    `t_stat` needs the individual trades, which a metrics row has already
    thrown away — so it is added here, where they are still in hand. One
    function rather than two so the walk and the BEST IN HINDSIGHT control
    cannot end up ranking on different rules.
    """
    row = slice_metrics(trades, initial_balance)
    row["t_stat"] = t_stat(trades)
    return row


def rebase(trades: Sequence, initial_balance: float) -> List:
    """The same trades with `balance_after` counted from `initial_balance`.

    Copies rather than mutates: the caller's record is the FULL run's, and
    several windows read it.
    """
    import copy
    balance = float(initial_balance)
    out = []
    for trade in trades:
        clone = copy.copy(trade)
        balance += clone.net_profit
        clone.balance_after = balance
        out.append(clone)
    return out


def as_result(trades: Sequence, initial_balance: float) -> "_Slice":
    """A slice of a trade record, shaped like a backtest result.

    Enough of one for `compute_stats` and `equity_series`, so the statistics
    and the equity chart of a window come from the same functions a full
    backtest's do.
    """
    rebased = rebase(trades, initial_balance)
    return _Slice(
        trades=rebased, initial_balance=float(initial_balance),
        final_balance=(rebased[-1].balance_after if rebased
                       else float(initial_balance)),
        first_bar=rebased[0].entry_time if rebased else None,
        last_bar=rebased[-1].exit_time if rebased else None)


@dataclass
class _Slice:
    """What `compute_stats` needs of a backtest result, and nothing else."""
    trades: List
    initial_balance: float
    final_balance: float
    first_bar: Any = None
    last_bar: Any = None
    bars_processed: int = 0
    equity_curve: List = field(default_factory=list)
    config: Any = None


# ==========================================================================
@dataclass
class Step:
    """One window, decided and traded."""
    window: Window
    picks: List[str] = field(default_factory=list)
    #: the chosen combination's settings, for the report
    params: Dict[str, Any] = field(default_factory=dict)
    fit: Dict[str, Any] = field(default_factory=dict)
    test: Dict[str, Any] = field(default_factory=dict)
    trades: List = field(default_factory=list)
    #: which pick each of `trades` came from, in the same order. With one pick
    #: per window that is the same name repeated; with `top_k` above 1 it is
    #: the only record of WHICH of the chosen combinations took a given trade,
    #: and a trade that cannot name its settings cannot be checked.
    sources: List[str] = field(default_factory=list)
    #: why nothing was chosen, when nothing was
    skipped: str = ""


@dataclass
class WalkResult:
    steps: List[Step] = field(default_factory=list)
    #: every out-of-sample trade, in order — the walk-forward account
    trades: List = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)
    #: run name -> the settings it stands for, so a trade can be traced back to
    #: the settings that took it
    params_by_name: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    @property
    def traded(self) -> List[Step]:
        return [s for s in self.steps if not s.skipped]


def rank(names: Sequence[str], fit_rows: Dict[str, Dict[str, Any]],
         by: str, min_trades: int = 0) -> List[str]:
    """The combinations of a fit window, best first.

    Sorted on `by`, then on `total_r`, then on the name. The last two are not
    decoration: an optimisation grid is full of exact ties (two configurations
    that took the same trades), and without a deterministic tie-break the
    choice would depend on dict ordering and the walk would not reproduce.
    """
    from .optimize import HIGHER_IS_BETTER
    bigger = by in HIGHER_IS_BETTER
    keep = [n for n in names
            if fit_rows.get(n) and (fit_rows[n].get("trades") or 0) >= min_trades]

    def key(name: str):
        row = fit_rows[name]
        value = row.get(by)
        value = float("-inf") if value is None else float(value)
        total_r = float(row.get("total_r") or 0.0)
        return (-value, -total_r, name) if bigger else (value, -total_r, name)

    return sorted(keep, key=key)


def walk(names: Sequence[str], trades_by_name: Dict[str, List],
         wins: Sequence[Window], *, initial_balance: float,
         select: str = "net_profit", min_trades: int = 0,
         top_k: int = 1, params_by_name: Optional[Dict] = None) -> WalkResult:
    """Run the procedure and return what it would have earned.

    `top_k` above 1 trades the best K combinations together through each test
    window. That is the usual defence against selection noise — one lucky
    configuration cannot carry the result — but it is a different account:
    K positions can be open at once, so the equity curve assumes each has its
    own slot. At the default of 1 there is nothing to assume.
    """
    params_by_name = dict(params_by_name or {})
    result = WalkResult(params_by_name=params_by_name)
    for window in wins:
        fit_rows = {
            n: fit_row(slice_trades(trades_by_name.get(n, []),
                                    window.fit_start, window.fit_end),
                       initial_balance)
            for n in names}
        ordered = rank(names, fit_rows, select, min_trades)
        step = Step(window=window)
        if not ordered:
            step.skipped = (f"no combination took {min_trades}+ trades in the "
                            f"fit window")
            step.fit = {}
            step.test = slice_metrics([], initial_balance)
            result.steps.append(step)
            continue

        step.picks = list(ordered[:max(1, int(top_k))])
        step.params = dict(params_by_name.get(step.picks[0], {}))

        def taken(start, end) -> List:
            """(trade, the pick it came from) for one window, in time order."""
            out: List = []
            for name in step.picks:
                out.extend((t, name) for t in
                           slice_trades(trades_by_name.get(name, []),
                                        start, end))
            out.sort(key=lambda p: (p[0].exit_time, p[0].entry_time))
            return out

        # The fit figure covers the same picks the test figure does. With
        # `top_k` above 1 it would otherwise report ONE combination's fit
        # against K combinations' result, and the window would look as though
        # its choice had doubled its money.
        step.fit = slice_metrics(
            [t for t, _n in taken(window.fit_start, window.fit_end)],
            initial_balance)
        chosen = taken(window.test_start, window.test_end)
        step.trades = [t for t, _n in chosen]
        step.sources = [n for _t, n in chosen]
        step.test = slice_metrics(step.trades, initial_balance)
        result.steps.append(step)
        result.trades.extend(step.trades)

    result.trades.sort(key=lambda t: (t.exit_time, t.entry_time))
    result.metrics = slice_metrics(result.trades, initial_balance)
    return result


# ==========================================================================
def stability(steps: Iterable[Step]) -> Dict[str, Dict[Any, int]]:
    """How often each value of each setting was the chosen one.

    The most useful table a walk-forward produces, and the one a single ranking
    cannot give you. A setting that lands on the same value window after window
    is describing the market. A setting that lands somewhere new every time is
    describing the noise in the fit window, and the fact that it "optimised" to
    a value means nothing.
    """
    out: Dict[str, Dict[Any, int]] = {}
    for step in steps:
        if step.skipped:
            continue
        for key, value in step.params.items():
            out.setdefault(key, {})
            out[key][value] = out[key].get(value, 0) + 1
    return out
