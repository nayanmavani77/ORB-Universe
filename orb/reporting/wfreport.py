"""The HTML report for a walk-forward run.

`orb/optreport.py` reports a grid measured on the period it was chosen on.
This reports the only numbers in the project that were not: every trade on this
page happened on data the settings that took it had never seen.

So the page leads with the comparison that matters and nothing else:

    WALK FORWARD        what following the procedure would have earned
    YOUR CONFIG         the settings you already have, same period
    AVERAGE OF ALL      picking from the grid at random
    BEST IN HINDSIGHT   the best single row, chosen by looking at the answer

A walk that cannot beat YOUR CONFIG is an optimisation not earning its keep. A
walk that cannot beat AVERAGE OF ALL is a selection adding nothing. The gap to
BEST IN HINDSIGHT is the part of an ordinary optimisation's result that was
selection rather than edge — printed because it is the number a plain grid
would have reported, and nobody could have earned it.

Then the equity curve of the walk-forward account, the window-by-window record,
and the table worth the whole exercise: how often each setting landed on each
value. A setting that keeps choosing the same value is describing the market. A
setting that lands somewhere new every window is describing the noise in its own
fit window, and the fact that it "optimised" to a value means nothing.

The page is drawn by `orb/optviz.py` — self-contained, one file, no assets, no
network, light and dark.
"""
from __future__ import annotations

import html
import math
from typing import Any, Mapping, Optional, Sequence

import pandas as pd

from ..optimizer import optimize as opt
from . import optviz as viz
from ..optimizer import walkforward as wf
from .report import _trade_table, equity_series

#: rows of the out-of-sample trade list the page renders
MAX_TRADES = 1500

#: the headline row, and what each column is called
SUMMARY = (("net_profit", "Net P&amp;L", "{:,.0f}"),
           ("max_dd_money", "Max DD", "{:,.0f}"),
           ("max_dd_pct", "DD %", "{:.1f}"),
           ("profit_factor", "Profit factor", "{:.2f}"),
           ("sharpe", "Sharpe", "{:.2f}"),
           ("trades", "Trades", "{:,.0f}"),
           ("win_rate", "Win rate", "{:.1f}"),
           ("expectancy", "Expectancy", "{:,.0f}"),
           ("avg_r", "Avg R", "{:.2f}"),
           ("max_consec_wins", "Max W", "{:.0f}"),
           ("max_consec_losses", "Max L", "{:.0f}"))

#: the sections, in order — the sticky bar is built from this so a heading and
#: its tab can never drift apart.
NAV = (("verdict", "Verdict"), ("equity", "Equity"), ("windows", "Windows"),
       ("stability", "Stability"), ("grid", "The grid"), ("trades", "Trades"))

#: What each `--select` rule actually means, in one line. Printed on the page
#: because "best means highest t_stat" tells a reader nothing on its own, and
#: the rule is the single most consequential choice the walk made.
RULE_TEXT = {
    "avg_r": "the biggest edge per trade",
    "t_stat": "the edge most likely to be REAL rather than luck — "
              "mean(R) / sd(R) &times; &radic;n, so more trades count for more "
              "and a two-trade fluke cannot win",
    "sharpe": "the smoothest ride, not the biggest edge",
    "net_profit": "the most money &mdash; NOT comparable across a setting that "
                  "changes trade size or stop distance",
    "total_r": "the biggest total edge, which favours trading more often",
    "profit_factor": "the best ratio of gross win to gross loss",
    "recovery_factor": "the most profit per unit of drawdown",
    "win_rate": "the highest strike rate, whatever it won or lost",
}

_CSS = """
.controls td:first-child{min-width:210px}
.controls tr.walk td{font-weight:600}
/* the two metric groups, told apart by a tinted column band rather than by a
   rule alone — the header spans say which is which, the band keeps them
   separate once the reader is deep in the rows */
.windows tr.grp th{font-size:10.5px;letter-spacing:.08em;padding-bottom:4px;
 border-bottom:0;color:var(--text-muted);text-align:center}
.windows tr.grp th.fitcol{text-align:center}
.windows .fitcol{background:var(--surface-2)}
.windows tbody tr:hover .fitcol{background:var(--surface-3)}
.windows td.when{white-space:nowrap;color:var(--text-secondary);font-size:12px}
.windows td.free{min-width:260px}
.windows td.idxcol{text-align:right;white-space:nowrap}
.windows td.idxcol .m{margin-top:5px}
.set{display:inline-block;border:1px solid var(--line);border-radius:6px;
 padding:1px 7px;margin:0 4px 4px 0;font-size:11.5px;white-space:nowrap;
 background:var(--surface-2)}
.set i{color:var(--text-muted);font-style:normal;margin-right:6px}
.set.more{border-style:dashed;color:var(--text-muted)}
"""


def _fmt(value, pattern: str = "{:,.2f}") -> str:
    """Kept as a name other modules import."""
    return viz.num(value, pattern)


def _controls_table(walk: Mapping[str, Any], controls: Sequence) -> str:
    """The walk against everything it has to beat, one row each."""
    head = "".join(f'<th class="num">{label}</th>'
                   for _k, label, _f in SUMMARY)
    rows = []
    for name, row, note in [("WALK FORWARD", walk, "out of sample")] + \
            [(label, r, n) for label, r, n in controls]:
        cells = []
        for key, _label, pattern in SUMMARY:
            v = row.get(key)
            klass = viz.sign_class(v) \
                if key in ("net_profit", "expectancy", "avg_r") else ""
            cells.append(f'<td class="num {klass}">{viz.num(v, pattern)}</td>')
        lead = "walk" if name == "WALK FORWARD" else ""
        rows.append(f'<tr class="{lead}"><td class="idx"><b>{viz.esc(name)}'
                    f'</b><div class="m">{viz.esc(note)}</div></td>'
                    f'{"".join(cells)}</tr>')
    return (f'<div class="scroll"><table class="controls"><thead><tr>'
            f'<th></th>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def _verdict(walk: Mapping[str, Any], controls: Sequence) -> str:
    """What the comparison says, in words. Colour is never the only carrier."""
    net = float(walk.get("net_profit") or 0.0)
    lookup = {label: row for label, row, _n in controls}
    lines = []
    if net <= 0:
        lines.append("The walk-forward account LOST money. Whatever the grid "
                     "found on its fit windows did not survive into the "
                     "fortnights that followed.")
    base = lookup.get("YOUR CONFIG")
    if base is not None:
        b = float(base.get("net_profit") or 0.0)
        lines.append(
            f"It beat your existing settings by {net - b:+,.0f}."
            if net > b else
            f"It did NOT beat your existing settings ({net - b:+,.0f}). "
            f"On this evidence the re-optimising is not earning its keep — "
            f"leaving the config alone did better.")
    avg = lookup.get("AVERAGE OF ALL")
    if avg is not None:
        a = float(avg.get("net_profit") or 0.0)
        lines.append(
            f"Against picking from the grid at random it is {net - a:+,.0f}, "
            f"which is what the SELECTION was worth."
            if net > a else
            f"It did not beat picking from the grid at random "
            f"({net - a:+,.0f}) — the selection is adding nothing.")
    best = lookup.get("BEST IN HINDSIGHT")
    if best is not None:
        h = float(best.get("net_profit") or 0.0)
        lines.append(
            f"The best single row over this span made {h:,.0f}, but it was "
            f"picked by looking at the answer. The {abs(net - h):,.0f} between "
            f"them is the part of a plain optimisation's result that is "
            f"selection rather than edge."
            if net <= h else
            f"It beat the best single row over the whole span ({h:,.0f}) — "
            f"changing settings as the market changed did better here than "
            f"any one setting could have.")
    return " ".join(lines)


#: the per-window performance columns, and how each is written. Deliberately
#: the SAME list for the fit window and the test window: a reader comparing
#: them is comparing like with like, and a column that appeared on one side
#: only would be the one they reached for.
WINDOW_METRICS = (("net_profit", "net", "{:,.0f}"),
                  ("avg_r", "R/trade", "{:+.3f}"),
                  ("total_r", "total R", "{:+.1f}"),
                  ("trades", "trades", "{:,.0f}"),
                  ("win_rate", "win %", "{:.0f}"))


def _settings_cell(step) -> str:
    """The chosen settings, one labelled chip each.

    A chip per setting rather than a comma-separated string: this is the
    column the reader came for, and `orb_minutes=30, signal_timeframe=M5,
    risk_reward=3.0, sl_mode=mid_range` as running text is a thing you have to
    parse rather than read.
    """
    if not step.params:
        return f'<code>{viz.esc(step.picks[0] if step.picks else "")}</code>'
    chips = "".join(
        f'<span class="set"><i>{viz.esc(k.replace("opt.", ""))}</i>'
        f'{viz.esc(v)}</span>' for k, v in step.params.items())
    if len(step.picks) > 1:
        chips += (f'<span class="set more">+{len(step.picks) - 1} more '
                  f'traded alongside</span>')
    return chips


def _held(step) -> str:
    """Did the fit window's promise survive into the test window?

    Compared on avg_r, not on money: the two windows are different lengths and
    hold different numbers of trades, so their totals are not comparable and
    their per-trade edge is. Stated as a word before it is a colour.
    """
    if not step.test.get("trades"):
        return '<span class="verdict">NO TRADES</span>'
    fit = float(step.fit.get("avg_r") or 0.0)
    oos = float(step.test.get("avg_r") or 0.0)
    if oos > 0 and fit > 0:
        return '<span class="verdict pos">HELD</span>'
    if oos > 0:
        return '<span class="verdict pos">PAID ANYWAY</span>'
    return '<span class="verdict neg">DID NOT HOLD</span>'


def _windows_table(result) -> str:
    """Every window: what was chosen, how it had looked, and what it did.

    Two metric groups on one row — the fit window on the left, the test window
    on the right — because the whole question a walk-forward asks is whether
    the second follows from the first, and that is a comparison the reader
    should be able to make along a row rather than between two tables.
    """
    head_fit = "".join(f'<th class="num fitcol">{lab}</th>'
                       for _k, lab, _f in WINDOW_METRICS)
    head_oos = "".join(f'<th class="num">{lab}</th>'
                       for _k, lab, _f in WINDOW_METRICS)
    rows = []
    for step in result.steps:
        w = step.window
        if step.skipped:
            rows.append(
                f'<tr><td class="num">{w.index}</td>'
                f'<td>{w.fit_start} &rarr; {w.fit_end}</td>'
                f'<td>{w.test_start} &rarr; {w.last_test_day}</td>'
                f'<td class="muted" colspan="{2 * len(WINDOW_METRICS) + 1}">'
                f'{viz.esc(step.skipped)}</td></tr>')
            continue
        cells = []
        for key, _lab, pattern in WINDOW_METRICS:
            v = step.fit.get(key)
            cells.append(f'<td class="num fitcol '
                         f'{viz.sign_class(v) if key in ("net_profit", "avg_r", "total_r") else ""}">'
                         f'{viz.num(v, pattern)}</td>')
        for key, _lab, pattern in WINDOW_METRICS:
            v = step.test.get(key)
            cells.append(f'<td class="num '
                         f'{viz.sign_class(v) if key in ("net_profit", "avg_r", "total_r") else ""}">'
                         f'{viz.num(v, pattern)}</td>')
        rows.append(
            f'<tr><td class="num idxcol">{w.index}'
            f'<div class="m">{_held(step)}</div></td>'
            f'<td class="when">{w.fit_start} &rarr; {w.fit_end}</td>'
            f'<td class="when">{w.test_start} &rarr; {w.last_test_day}</td>'
            f'<td class="free">{_settings_cell(step)}</td>'
            f'{"".join(cells)}</tr>')
    return (f'<div class="scroll"><table class="windows"><thead>'
            f'<tr class="grp"><th colspan="4"></th>'
            f'<th class="fitcol" colspan="{len(WINDOW_METRICS)}">'
            f'IN THE FIT WINDOW &mdash; why it was chosen</th>'
            f'<th colspan="{len(WINDOW_METRICS)}">OUT OF SAMPLE &mdash; what '
            f'it then did</th><th></th></tr>'
            f'<tr><th class="num">#</th><th>fit window</th>'
            f'<th>test window</th><th>settings it chose</th>'
            f'{head_fit}{head_oos}<th></th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>'
            f'<p class="note" style="margin:12px 0 0">Every figure under OUT '
            f'OF SAMPLE was earned by the settings on that row, on days they '
            f'had never seen. HELD means the per-trade edge survived the fit '
            f'window; PAID ANYWAY means it worked despite looking poor '
            f'beforehand. Compared on R per trade, not money &mdash; the two '
            f'windows are different lengths.</p>')


def _rule_note(select: str, min_trades: int, top_k: int) -> str:
    """The selection rule, spelled out, above the record it produced."""
    meaning = RULE_TEXT.get(select, "")
    bits = [f'<b>best = highest <code>{viz.esc(select)}</code></b>'
            + (f" &mdash; {meaning}." if meaning else ".")]
    if min_trades:
        bits.append(f"A combination needed <b>{min_trades}+ trades</b> in the "
                    f"fit window to be eligible at all; thinner ones were not "
                    f"ranked, not merely ranked last.")
    else:
        bits.append("No minimum trade count, so a combination that took two "
                    "lucky trades in a fit window could win it.")
    if top_k > 1:
        bits.append(f"The best <b>{top_k}</b> were traded together, so the "
                    f"account held up to {top_k} positions at once &mdash; "
                    f"size each at 1/{top_k} to risk what one pick would "
                    f"have.")
    return viz.callout(" ".join(bits))


def _windows_chart(result, cur: str) -> str:
    """Out-of-sample P&L per window — the record read top to bottom."""
    traded = result.traded
    if not traded:
        return ""
    rows = []
    for s in traded:
        net = float(s.test.get("net_profit") or 0.0)
        trades = int(s.test.get("trades") or 0)
        wr = float(s.test.get("win_rate") or 0.0)
        rows.append((s.window.label, net,
                     f"{trades:,} trades &middot; {wr:.0f}%",
                     f"{s.window.label} — {trades:,} trades, {wr:.0f}% won, "
                     f"{net:,.0f}"))
    return viz.hbars(rows, cur)


def oos_trades(result, initial_balance: float):
    """Every out-of-sample trade, each carrying the settings that took it.

    Returns `(frame, setting columns)`. A walk-forward's trades were taken by
    DIFFERENT configurations — that is the whole point of it — so a trade list
    without the settings beside each row cannot be checked against anything,
    and cannot be grouped by the thing the reader actually wants to group by.

    Balances are rebased across the whole record, in the same order
    `WalkResult.trades` holds, so the last row's `balance_after` is the
    headline figure and not a number from some other account.
    """
    from .report import trades_dataframe
    pairs = []
    for step in result.traded:
        for trade, source in zip(step.trades, step.sources or
                                 [step.picks[0]] * len(step.trades)):
            pairs.append((trade, step, source))
    pairs.sort(key=lambda p: (p[0].exit_time, p[0].entry_time))
    if not pairs:
        return pd.DataFrame(), []

    frame = trades_dataframe(
        wf.rebase([t for t, _s, _n in pairs], initial_balance))
    keys, seen = [], set()
    for _t, step, _n in pairs:
        for key in step.params:
            if key not in seen:
                seen.add(key)
                keys.append(key)

    frame.insert(1, "window", [s.window.index for _t, s, _n in pairs])
    at = 2
    lead = ["window"]
    for key in keys:
        # `set_` prefixed, and not only to avoid colliding with a trade field
        # of the same name. `breakeven` means two different things here: the
        # SETTING (a trigger in R, or off) and the FACT (did this trade's stop
        # actually move to the entry). Both belong on the row, and merging
        # them into one column would be a quiet lie.
        column = "set_" + key.replace("opt.", "")
        # `params_by_name` first: with `top_k` above 1 a trade may come from a
        # pick that is not the one the window is labelled with.
        frame.insert(at, column,
                     [str(result.params_by_name.get(n, s.params).get(key, ""))
                      for _t, s, n in pairs])
        lead.append(column)
        at += 1
    if any(len(s.picks) > 1 for _t, s, _n in pairs):
        frame.insert(at, "run", [n for _t, _s, n in pairs])
        lead.append("run")
    return frame, lead


def trades_frame(trades, initial_balance: float):
    """A trade frame for a record that is not one walk's — a merged account.

    `oos_trades` above builds its frame from a `WalkResult`, because a single
    walk's rows carry the window and the settings that took them. A portfolio
    has neither: its rows come from several walks and the only thing they share
    is the account. So the balance is rebased across the whole merged record —
    in the order the trades really closed — and the cell each came from is kept
    as its own column.
    """
    from .report import trades_dataframe
    if not trades:
        return pd.DataFrame()
    frame = trades_dataframe(wf.rebase(trades, initial_balance))
    frame.insert(1, "cell", [getattr(t, "session_name", "") or ""
                             for t in trades])
    return frame


def _stability(result) -> str:
    """How often each setting landed on each value.

    The most useful table the exercise produces, so it says its own verdict in
    a word — SETTLED or MOVED — before any colour is involved.
    """
    table = wf.stability(result.steps)
    if not table:
        return '<p class="muted">Nothing was chosen.</p>'
    total = len(result.traded) or 1
    blocks = []
    for key, counts in table.items():
        rows = []
        for value, n in sorted(counts.items(),
                               key=lambda kv: (-kv[1], str(kv[0]))):
            pct = n / total * 100.0
            rows.append((str(value), float(n), f"{pct:.0f}% of windows",
                         f"{value} chosen in {n} of {total} windows"))
        settled = len(counts) == 1
        verdict = ("<span class='verdict pos'>SETTLED</span> "
                   "<span class='muted'>one value every window — this one "
                   "belongs in config.yaml</span>" if settled else
                   f"<span class='verdict'>MOVED</span> <span class='muted'>"
                   f"{len(counts)} different values across {total} windows"
                   f"</span>")
        # `span=total` so a bar means "this share of every window" in every
        # block: scaled per block, a value chosen 10 of 10 times and one chosen
        # 4 of 4 would draw the same bar and the page would say they were
        # equally settled.
        bars = viz.hbars(rows, diverging=False, series="--s-1", span=total,
                         fmt=lambda v: f"{int(v):,}")
        blocks.append(f'<h4>{viz.esc(key.replace("opt.", ""))} '
                      f'&mdash; {verdict}</h4>{bars}')
    return "".join(blocks)


# ==========================================================================
def build_html(*, engine: str, config_path: str, period, instruments,
               selection: Mapping[str, Sequence], result, controls: Sequence,
               fit: str, step: str, select: str, anchored: bool = False,
               min_trades: int = 0, top_k: int = 1,
               combinations: int = 0, initial_balance: float = 0.0,
               currency: str = "", bars: int = 0,
               specs: Optional[Mapping] = None) -> str:
    """The whole page, as one string."""
    cur = currency
    m = result.metrics
    traded = result.traded
    oos = (f"{traded[0].window.test_start} &rarr; "
           f"{traded[-1].window.last_test_day}") if traded else ""

    net = float(m.get("net_profit") or 0)
    up = sum(1 for s in traded if float(s.test.get("net_profit") or 0) > 0)
    cards = viz.kpis([
        viz.kpi("Out-of-sample P&amp;L", viz.money(net, cur),
                f"over {len(traded)} window(s)", viz.sign_class(net),
                "good" if net > 0 else "bad"),
        viz.kpi("Max drawdown", viz.num(m.get("max_dd_pct"), "{:.1f}%"),
                f"{viz.money(float(m.get('max_dd_money') or 0), cur)} on "
                f"closed trades"),
        viz.kpi("Profit factor", viz.num(m.get("profit_factor"), "{:.2f}"),
                "gross win / gross loss"),
        viz.kpi("Trades", f"{int(m.get('trades') or 0):,}",
                f"{viz.num(m.get('win_rate'), '{:.1f}')}% won"),
        viz.kpi("Windows in profit", f"{up}/{len(traded)}",
                "each traded on unseen data"),
        viz.kpi("Longest streaks",
                f"{int(m.get('max_consec_wins') or 0)}W / "
                f"{int(m.get('max_consec_losses') or 0)}L", "in a row"),
    ])

    times, eq, dd = equity_series(wf.as_result(result.trades, initial_balance))
    axis_rows = "".join(
        f'<tr><td class="idx">{viz.esc(k.replace("opt.", ""))}</td>'
        f'<td class="num">{len(v)}</td><td class="free">'
        + viz.esc(", ".join(
            opt.show_value(specs[k], x) if specs and k in specs else str(x)
            for x in v)) + "</td></tr>"
        for k, v in selection.items())

    inst = ", ".join(instruments) if instruments else ""
    trades_df, trade_lead = oos_trades(result, initial_balance)
    tone = "bad" if net <= 0 else "good"

    body = "\n".join([
        cards,
        viz.section(
            "verdict", 1, "The walk against its controls",
            "every figure on the WALK FORWARD row was earned on data the "
            "settings that took the trade had never seen",
            _controls_table(m, controls)
            + viz.callout(viz.esc(_verdict(m, controls)), tone)),
        viz.section(
            "equity", 2, "The out-of-sample equity curve",
            "the only curve here anyone could have earned — every window's "
            "trades, stitched together in order",
            viz.equity_svg(times, eq, dd, initial_balance, cur)
            if len(eq) > 1 else '<p class="muted">Not enough trades.</p>'),
        viz.section(
            "windows", 3, "Window by window",
            f"optimised on the previous {wf.span_label(fit)}, then traded "
            f"through the next {wf.span_label(step)}",
            _rule_note(select, min_trades, top_k)
            + _windows_chart(result, cur) + "<h4>The record</h4>"
            + _windows_table(result)),
        viz.section(
            "stability", 4, "What was chosen, and how often",
            "a setting that keeps landing on one value is describing the "
            "market. One that moves every window is describing the noise in "
            "its own fit window",
            _stability(result)),
        viz.section(
            "grid", 5, "What it was choosing between",
            "the grid, from optimize.yaml",
            f'<table><thead><tr><th>setting</th><th class="num">values</th>'
            f'<th>tried</th></tr></thead><tbody>{axis_rows}</tbody></table>'
            f'<p class="note" style="margin:14px 0 0">Source: '
            f'<code>{viz.esc(config_path)}</code> &middot; '
            f'{viz.esc(period[0])} to {viz.esc(period[1])}'
            + (f" &middot; the best {top_k} traded together" if top_k > 1
               else "") + "</p>"),
        viz.section(
            "trades", 6, "Every out-of-sample trade",
            "the walk-forward account, trade by trade — each row carries the "
            "window it fell in and the settings that took it, because they "
            "are not the same settings all the way down",
            f'<div class="scroll">'
            f'{_trade_table(trades_df, limit=MAX_TRADES, lead=trade_lead)}'
            f'</div>' if not trades_df.empty
            else '<p class="muted">No trades.</p>'),
    ])

    subtitle = viz.meta_line([
        f"<b>{viz.esc(inst)}</b>" if inst else "",
        f"out of sample {oos}" if oos else "",
        f"fit {viz.esc(wf.span_label(fit))}"
        f"{' (anchored)' if anchored else ''}, step "
        f"{viz.esc(wf.span_label(step))}",
        f"{combinations:,} combinations",
        f"best = highest <b>{viz.esc(select)}</b>"
        + (f", top {top_k} together" if top_k > 1 else ""),
        f"{bars:,} bars" if bars else "",
    ])

    return viz.page(
        title=f"{engine} walk-forward{f' - {inst}' if inst else ''}",
        heading=f"{viz.esc(engine)} &mdash; walk-forward",
        subtitle=subtitle, nav=NAV, body=body, extra_css=_CSS,
        footer=(
            "Produced by <code>tools/walk_optimize.py</code>. Each combination "
            "was run once over the whole period and every window is a slice of "
            "its trades &mdash; exact, because lots are fixed and sessions are "
            "independent (<code>tests/test_walkforward.py</code> checks it "
            "against a real re-run of a window). Every statistic comes from "
            "<code>orb.report.compute_stats</code>, the same function the "
            "single-backtest report uses."))


def write_report(path: str, **kwargs) -> str:
    import os
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(build_html(**kwargs))
    return path
