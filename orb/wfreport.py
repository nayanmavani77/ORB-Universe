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

Self-contained, like every other report here: one file, no assets, no network.
"""
from __future__ import annotations

import html
import math
from typing import Any, Dict, Mapping, Optional, Sequence

import pandas as pd

from . import optimize as opt
from . import walkforward as wf
from .optreport import _fmt
from .report import (_VIZ_CSS, _cls, _hbar_table, _m, _panel, _svg_equity,
                     _trade_table, equity_series, kpi)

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


def _controls_table(walk: Mapping[str, Any],
                    controls: Sequence) -> str:
    """The walk against everything it has to beat, one row each."""
    head = "".join(f"<th>{label}</th>" for _k, label, _f in SUMMARY)
    rows = []
    for name, row, note in [("WALK FORWARD", walk, "out of sample")] + \
            [(label, r, n) for label, r, n in controls]:
        cells = []
        for key, _label, pattern in SUMMARY:
            v = row.get(key)
            klass = _cls(v) if key in ("net_profit", "expectancy", "avg_r") \
                else ""
            cells.append(f'<td class="num {klass}">{_fmt(v, pattern)}</td>')
        lead = "walk" if name == "WALK FORWARD" else ""
        rows.append(f'<tr class="{lead}"><td class="idx"><b>'
                    f'{html.escape(name)}</b><div class="m">'
                    f'{html.escape(note)}</div></td>{"".join(cells)}</tr>')
    return (f'<div class="scroll"><table><thead><tr><th></th>{head}</tr>'
            f'</thead><tbody>{"".join(rows)}</tbody></table></div>')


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


def _windows_table(result) -> str:
    rows = []
    for step in result.steps:
        w = step.window
        fit = f"{w.fit_start} &rarr; {w.fit_end}"
        test = f"{w.test_start} &rarr; {w.last_test_day}"
        if step.skipped:
            rows.append(
                f'<tr><td class="num">{w.index}</td><td>{fit}</td>'
                f'<td>{test}</td><td colspan="4" class="muted">'
                f'{html.escape(step.skipped)}</td></tr>')
            continue
        chosen = ", ".join(
            f"{html.escape(k.replace('opt.', ''))}=<b>{html.escape(str(v))}</b>"
            for k, v in step.params.items()) or html.escape(step.picks[0])
        if len(step.picks) > 1:
            chosen += f' <span class="muted">(+{len(step.picks) - 1} more)</span>'
        rows.append(
            f'<tr><td class="num">{w.index}</td><td>{fit}</td><td>{test}</td>'
            f'<td>{chosen}</td>'
            f'<td class="num">{_fmt(step.fit.get("net_profit"), "{:,.0f}")}</td>'
            f'<td class="num {_cls(step.test.get("net_profit"))}">'
            f'{_fmt(step.test.get("net_profit"), "{:,.0f}")}</td>'
            f'<td class="num">{_fmt(step.test.get("trades"), "{:,.0f}")}</td>'
            f'</tr>')
    return (f'<div class="scroll"><table><thead><tr><th>#</th>'
            f'<th>fit window</th><th>test window</th><th>chosen</th>'
            f'<th>fit net</th><th>out-of-sample net</th><th>trades</th>'
            f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def _windows_chart(result, cur: str) -> str:
    """Out-of-sample P&L per window — the record read left to right."""
    traded = result.traded
    if not traded:
        return ""
    frame = pd.DataFrame(
        {"net_profit": [float(s.test.get("net_profit") or 0.0) for s in traded],
         "trades": [int(s.test.get("trades") or 0) for s in traded],
         "win_rate": [float(s.test.get("win_rate") or 0.0) for s in traded]},
        index=[s.window.label for s in traded])
    return _hbar_table(frame, cur)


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


def _stability(result) -> str:
    """How often each setting landed on each value."""
    table = wf.stability(result.steps)
    if not table:
        return '<p class="muted">Nothing was chosen.</p>'
    total = len(result.traded) or 1
    blocks = []
    for key, counts in table.items():
        bars = []
        for value, n in sorted(counts.items(), key=lambda kv: (-kv[1],
                                                              str(kv[0]))):
            pct = n / total * 100.0
            bars.append(
                f'<div class="hrow" data-tip="{html.escape(str(value))} chosen '
                f'in {n} of {total} windows">'
                f'<div class="hlab">{html.escape(str(value))}</div>'
                f'<div class="htrack"><div class="hfill" style="left:0;'
                f'width:{pct:.1f}%;background:var(--s-1)"></div></div>'
                f'<div class="hval">{n}</div>'
                f'<div class="hmeta">{pct:.0f}% of windows</div></div>')
        settled = len(counts) == 1
        verdict = ("<span class='verdict pos'>SETTLED</span> one value every "
                   "window" if settled else
                   f"<span class='verdict'>MOVED</span> {len(counts)} "
                   f"different values across {total} windows")
        blocks.append(f'<h4>{html.escape(key.replace("opt.", ""))} '
                      f'&mdash; {verdict}</h4><div class="hb">'
                      f'{"".join(bars)}</div>')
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

    up = sum(1 for s in traded if float(s.test.get("net_profit") or 0) > 0)
    kpis = "".join([
        kpi("Out-of-sample P&amp;L", _m(float(m.get("net_profit") or 0), cur),
            f"over {len(traded)} window(s)", _cls(m.get("net_profit"))),
        kpi("Max drawdown", _fmt(m.get("max_dd_pct"), "{:.1f}%"),
            f"{_m(float(m.get('max_dd_money') or 0), cur)} on closed trades",
            "neg"),
        kpi("Profit factor", _fmt(m.get("profit_factor"), "{:.2f}"),
            "gross win / gross loss"),
        kpi("Trades", f"{int(m.get('trades') or 0):,}",
            f"{_fmt(m.get('win_rate'), '{:.1f}')}% won"),
        kpi("Windows in profit", f"{up}/{len(traded)}",
            "each traded on unseen data"),
        kpi("Longest streaks", f"{int(m.get('max_consec_wins') or 0)}W / "
            f"{int(m.get('max_consec_losses') or 0)}L", "in a row"),
    ])

    times, eq, dd = equity_series(wf.as_result(result.trades, initial_balance))
    axis_rows = "".join(
        f"<tr><td class='idx'>{html.escape(k.replace('opt.', ''))}</td>"
        f"<td class='num'>{len(v)}</td><td>"
        + html.escape(", ".join(
            opt.show_value(specs[k], x) if specs and k in specs else str(x)
            for x in v)) + "</td></tr>"
        for k, v in selection.items())

    inst = ", ".join(instruments) if instruments else ""
    trades_df, trade_lead = oos_trades(result, initial_balance)

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(engine)} walk-forward{f' - {html.escape(inst)}' if inst else ''}</title>
<style>{_VIZ_CSS}
.scroll{{overflow-x:auto}}
tr.walk td{{background:var(--chip-pos-bg,#eef7f1)}}
tr.walk td.idx b{{color:var(--pos)}}
h4{{margin:18px 0 6px;font-size:13px}}
td .m{{color:var(--muted);font-size:11px}}
</style></head>
<body class="viz"><div id="tip"></div><div class="wrap">

<header>
  <div>
    <h1>{html.escape(engine)} &mdash; walk-forward</h1>
    <p class="sub">{html.escape(inst)}{' &middot; ' if inst else ''}
      out of sample {oos} &middot; fit {html.escape(wf.span_label(fit))}
      {'(anchored)' if anchored else ''}, step
      {html.escape(wf.span_label(step))} &middot; {combinations:,} combinations
      {f'&middot; {bars:,} bars' if bars else ''}</p>
  </div>
</header>

<div class="kpis">{kpis}</div>

{_panel("The walk against its controls",
        "every figure on the WALK FORWARD row was earned on data the settings "
        "that took the trade had never seen",
        _controls_table(m, controls)
        + f"<p class='note'>{html.escape(_verdict(m, controls))}</p>")}

{_panel("The out-of-sample equity curve",
        "the only curve here anyone could have earned — every window's trades, "
        "stitched together in order",
        _svg_equity(times, eq, dd, initial_balance, cur)
        if len(eq) > 1 else '<p class="muted">Not enough trades.</p>')}

{_panel("Window by window",
        f"optimised on the previous {html.escape(wf.span_label(fit))}, then "
        f"traded through the next {html.escape(wf.span_label(step))}; "
        f"best means highest {html.escape(select)}"
        + (f", over {min_trades}+ trades in the fit window"
           if min_trades else ""),
        _windows_chart(result, cur) + _windows_table(result))}

{_panel("What was chosen, and how often",
        "a setting that keeps landing on one value is describing the market — "
        "that one belongs in config.yaml. One that moves every window is "
        "describing the noise in its own fit window",
        _stability(result))}

{_panel("What it was choosing between",
        "the grid, from optimize.yaml",
        f"<table><thead><tr><th>setting</th><th>values</th><th>tried</th>"
        f"</tr></thead><tbody>{axis_rows}</tbody></table>"
        f"<p class='note'>Source: {html.escape(config_path)} &middot; "
        f"{html.escape(str(period[0]))} to {html.escape(str(period[1]))}"
        + (f" &middot; the best {top_k} traded together" if top_k > 1 else "")
        + "</p>")}

{_panel("Every out-of-sample trade",
        "the walk-forward account, trade by trade — each row carries the "
        "window it fell in and the settings that took it, because they are "
        "not the same settings all the way down",
        _trade_table(trades_df, limit=MAX_TRADES, lead=trade_lead)
        if not trades_df.empty else '<p class="muted">No trades.</p>')}

<p class="note">Produced by <code>tools/walk_optimize.py</code>. Each
combination was run once over the whole period and every window is a slice of
its trades &mdash; exact, because lots are fixed and sessions are independent
(<code>tests/test_walkforward.py</code> checks it against a real re-run of a
window). Every statistic comes from <code>orb.report.compute_stats</code>, the
same function the single-backtest report uses.</p>

</div></body></html>"""


def write_report(path: str, **kwargs) -> str:
    import os
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(build_html(**kwargs))
    return path
