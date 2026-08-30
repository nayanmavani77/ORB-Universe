"""The HTML report for an optimisation run.

`orb/report.py` reports ONE backtest: an equity curve, a trade list, the
questions that decide whether to trade it. This reports a GRID of them, which
is a different question — not "how did this configuration do?" but "what did
the settings do, and is the answer worth anything?"

So the page is built around the three things a ranking cannot tell you:

  * **the distribution.** One row won. The histogram says whether the whole
    grid made money or whether one lucky corner is carrying a field of losers.
    A single tall winner over a red field is a fluke with good posture.
  * **what each setting is worth on its own**, averaged over every other
    setting. The best ROW may be an accident of one combination; a value that
    wins its own column across the whole grid is one the data actually likes.
  * **the winner in full** — every statistic, and its trades, so the top row
    can be read rather than trusted.

The page is drawn by `orb/optviz.py`: one file, no assets, no network, light
and dark. It is meant to be mailed, archived beside the CSVs and opened years
later.
"""
from __future__ import annotations

import math
import os
from typing import Any, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from ..optimizer import optimize as opt
from . import optviz as viz
from .report import _table, _trade_table

#: how many result rows the page renders. The CSV always has every one; a
#: table of ten thousand rows is a file no browser opens twice.
MAX_ROWS = 400
#: how many winners get their trades listed
MAX_TRADE_TABLES = 3

#: the sections, in order — the sticky bar is built from this.
NAV = (("optimised", "What was optimised"), ("spread", "Distribution"),
       ("results", "Every combination"), ("settings", "Per setting"),
       ("winners", "The winners"))

_CSS = """
.axisblock{padding:20px 0;border-top:1px solid var(--line)}
.axisblock:first-child{padding-top:0;border-top:0}
/* Bars first, then the numbers underneath — both full width. Side by side,
   the aggregate table (eight columns) was clipped inside a 420px column, and
   a table you have to scroll sideways to read is a table nobody reads. */
.axisblock .cols{display:block}
.axisblock .cols .scroll{margin-top:14px;max-height:none}
.winner{padding:22px 0;border-top:1px solid var(--line)}
.winner:first-child{padding-top:0;border-top:0}
.winner .name{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
 font-size:15px;font-weight:650}
.settings{margin:4px 0 14px;color:var(--text-secondary);font-size:13px;
 line-height:1.7}
.settings b{color:var(--text-primary)}
.statgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(178px,1fr));
 background:var(--surface-0);border:1px solid var(--line);border-radius:10px;
 overflow:hidden;margin:0 0 20px}
/* Cell borders rather than a 1px grid gap over a coloured background: the gap
   trick paints the trailing empty cells of the last row in the line colour. */
.stat{padding:9px 13px;display:flex;flex-direction:column;gap:2px;
 border-right:1px solid var(--line);border-bottom:1px solid var(--line)}
.stat .k{color:var(--text-muted);font-size:11px;text-transform:uppercase;
 letter-spacing:.05em;font-weight:650}
.stat .v{font-size:15px;font-weight:620;font-variant-numeric:tabular-nums}
"""


def _fmt(value, pattern: str = "{:,.2f}") -> str:
    """Kept as a name other modules import."""
    return viz.num(value, pattern)


def _results_table(df: pd.DataFrame, axes: Sequence[str], cur: str) -> str:
    """Every combination, sortable and filterable in the browser.

    Sorting is client-side and on the RAW value, read from a data attribute:
    sorting the rendered text would put 1,000,000 before 900 and quietly
    reorder the thing the reader came here to rank.
    """
    if df.empty:
        return '<p class="muted">No results.</p>'
    shown = df.head(MAX_ROWS)
    cols = [c for c in axes if c in df.columns]
    metrics = [c for c in opt.TABLE_COLUMNS if c in df.columns]

    head = "".join(
        f'<th class="srt{" num" if i > 1 + len(cols) - 1 else ""}" '
        f'data-i="{i}">{viz.esc(c.replace("opt.", ""))}</th>'
        for i, c in enumerate(["#", "run"] + cols + metrics))
    body = []
    for rank, (_, row) in enumerate(shown.iterrows(), 1):
        # The run name earns its column: it is the name of the folder and of
        # the trades CSV, so without it a row here cannot be traced to
        # anything on disk.
        name = viz.esc(row.get("run_name", ""))
        cells = [f'<td class="num" data-v="{rank}">{rank}</td>',
                 f'<td data-v="{name}"><span class="run">{name}</span></td>']
        for c in cols:
            v = viz.esc(row[c])
            cells.append(f'<td data-v="{v}">{v}</td>')
        for c in metrics:
            v = row.get(c)
            raw = "" if v is None or (isinstance(v, float) and math.isnan(v)) \
                else v
            if isinstance(raw, float) and math.isinf(raw):
                raw = 1e18
            pattern = ("{:,.0f}" if c in ("trades", "net_profit",
                                          "max_dd_money", "expectancy",
                                          "max_consec_wins",
                                          "max_consec_losses")
                       else "{:,.2f}")
            klass = "num " + (viz.sign_class(v)
                              if c in ("net_profit", "expectancy", "avg_r",
                                       "total_r") else "")
            cells.append(f'<td class="{klass}" data-v="{raw}">'
                         f'{viz.num(v, pattern)}</td>')
        body.append(f"<tr>{''.join(cells)}</tr>")

    # Always say where the full data is, not only when the table was cut. The
    # page shows the headline metrics; the CSV has all of them.
    note = (f'<p class="note" style="margin:12px 0 0">Showing the best '
            f'{MAX_ROWS:,} of {len(df):,} combinations. '
            if len(df) > MAX_ROWS else
            f'<p class="note" style="margin:12px 0 0">All {len(df):,} '
            f'combinations. ')
    note += ("Every one, with every metric, is in "
             "<code>_summary/all_results.csv</code>.</p>")
    return (viz.filter_box("res", "filter combinations…")
            + f'<div class="scroll"><table id="restable" data-grid="res">'
              f'<thead><tr>{head}</tr></thead>'
              f'<tbody>{"".join(body)}</tbody></table></div>{note}')


def _axis_blocks(df: pd.DataFrame, axes: Sequence[str], cur: str,
                 by_axis) -> str:
    """One block per setting: what each of its values was worth on average."""
    out = []
    for axis in axes:
        if axis not in df.columns or df[axis].nunique() < 2:
            continue
        table = by_axis(df, axis)
        # The bar shows the AVERAGE per combination, not the total: a value
        # tried in more combinations would otherwise look better for having
        # been tried more often.
        rows = [(str(idx), float(table["avg_net"][idx]),
                 f'{int(table["trades"][idx]):,} trades &middot; '
                 f'{float(table["avg_win_rate"][idx]):.0f}%',
                 f'{axis}={idx} — {int(table["trades"][idx]):,} trades, '
                 f'{float(table["avg_win_rate"][idx]):.0f}% won, '
                 f'{float(table["avg_net"][idx]):,.0f} average per combination')
                for idx in table.index]
        # `report._table` formats a float with `{:,.2f}`, which renders an
        # infinite profit factor as the word "inf". A value with no losing
        # trades behind it deserves the symbol, so it is turned into one here
        # rather than by changing a helper the whole project shares.
        shown = table.round(2)
        for col in shown.columns:
            if shown[col].dtype.kind == "f" and np.isinf(shown[col]).any():
                shown[col] = [("∞" if isinstance(v, float) and math.isinf(v)
                               else v) for v in shown[col]]
        name = axis.replace("opt.", "")
        out.append(
            f'<div class="axisblock"><h4>{viz.esc(name)}<span class="muted" '
            f'style="font-weight:400">average net P&amp;L per combination at '
            f'each value, every other setting averaged over</span></h4>'
            f'<div class="cols"><div>{viz.hbars(rows, cur)}</div>'
            f'<div class="scroll">'
            f'{_table(shown, money_cols=("net_profit", "avg_net", "median_net"), pct_cols=("avg_win_rate", "worst_dd_pct"), index_name=name)}'
            f'</div></div></div>')
    return "".join(out) or '<p class="muted">Only one setting was varied.</p>'


def _winner_blocks(df: pd.DataFrame, axes: Sequence[str], cur: str,
                   trades: Mapping[str, pd.DataFrame], sort: str) -> str:
    """The best rows in full — every statistic, and the trades behind them."""
    out = []
    for _, row in df.head(MAX_TRADE_TABLES).iterrows():
        name = str(row["run_name"])
        settings = " &middot; ".join(
            f"<b>{viz.esc(a.replace('opt.', ''))}</b> {viz.esc(row[a])}"
            for a in axes if a in df.columns)
        # A grid of small label/value pairs across the full width, not a
        # 30-row table in a narrow column beside the trades: the two used to
        # be side by side, and the statistics ran a screen further down the
        # page than the trade list they belonged to.
        stats = "".join(
            f'<div class="stat"><span class="k">'
            f'{viz.esc(c.replace("_", " "))}</span>'
            f'<span class="v '
            f'{viz.sign_class(row.get(c)) if c in ("net_profit", "avg_r", "total_r", "expectancy") else ""}">'
            f'{viz.num(row.get(c))}</span></div>'
            for c, _k in opt.METRICS if c in df.columns)
        tdf = trades.get(name)
        trade_html = (f'<h4>Its trades</h4><div class="scroll">'
                      f'{_trade_table(tdf)}</div>'
                      if tdf is not None and not tdf.empty
                      else '<p class="muted">Trades for this combination were '
                           'not kept. Re-run with --trades to write one CSV '
                           'per combination.</p>')
        out.append(
            f'<div class="winner"><h4><span class="name">{viz.esc(name)}</span>'
            f'<span class="verdict">#{len(out) + 1} by '
            f'{viz.esc(sort)}</span></h4>'
            f'<p class="settings">{settings}</p>'
            f'<div class="statgrid">{stats}</div>'
            f'{trade_html}</div>')
    return "".join(out) or '<p class="muted">No combinations.</p>'


# ==========================================================================
def build_html(*, engine: str, config_path: str, period, instruments,
               selection: Mapping[str, Sequence], held: Sequence,
               df: pd.DataFrame, axes: Sequence[str], sort: str,
               by_axis=None, currency: str = "", bars: int = 0,
               elapsed_min: float = 0.0,
               trades: Optional[Mapping[str, pd.DataFrame]] = None,
               specs: Optional[Mapping] = None) -> str:
    """The whole page, as one string."""
    by_axis = by_axis or opt.by_axis
    trades = trades or {}
    cur = currency
    total = len(df)
    profitable = int((df["net_profit"] > 0).sum()) if total else 0
    best = float(df["net_profit"].max()) if total else 0.0
    median = float(df["net_profit"].median()) if total else 0.0

    pf = df["profit_factor"].replace([np.inf, -np.inf], np.nan).median() \
        if total else float("nan")
    cards = viz.kpis([
        viz.kpi("Combinations", f"{total:,}",
                f"{profitable:,} made money "
                f"({profitable / total * 100:.0f}%)" if total else "",
                "", "lead"),
        viz.kpi("Best net P&amp;L", viz.money(best, cur) if total
                else "&mdash;",
                f"worst {viz.money(float(df['net_profit'].min()), cur)}"
                if total else "", viz.sign_class(best),
                "good" if best > 0 else "bad"),
        viz.kpi("Median net P&amp;L", viz.money(median, cur) if total
                else "&mdash;", "the middle of the grid, not its best corner",
                viz.sign_class(median), "good" if median > 0 else "bad"),
        viz.kpi("Median profit factor", viz.num(pf, "{:.2f}"),
                "across every combination"),
        viz.kpi("Deepest drawdown",
                viz.num(float(df["max_dd_pct"].max()), "{:.1f}%")
                if total else "&mdash;", "worst in the grid"),
        viz.kpi("Trades", f"{int(df['trades'].sum()):,}" if total else "0",
                f"median {df['trades'].median():,.0f} per combination"
                if total else ""),
    ])

    axis_rows = "".join(
        f'<tr><td class="idx">{viz.esc(k.replace("opt.", ""))}</td>'
        f'<td class="num">{len(v)}</td><td class="free">'
        + viz.esc(", ".join(
            opt.show_value(specs[k], x) if specs and k in specs else str(x)
            for x in v)) + "</td></tr>"
        for k, v in selection.items())

    verdict, tone = "", ""
    if total:
        share = profitable / total
        if share >= 0.8:
            tone = "good"
            verdict = ("Most of the grid made money, so the settings are "
                       "shading a result the strategy produces anyway rather "
                       "than creating one.")
        elif share <= 0.35:
            tone = "bad"
            verdict = ("Most of the grid LOST money. The winning row is a "
                       "corner of a losing field, which is what an "
                       "optimisation looks like when it is fitting the period "
                       "rather than finding an edge.")
        else:
            verdict = ("The grid is split. Read the per-setting blocks below "
                       "rather than the top row: a value that wins its own "
                       "column is worth more than a row that won once.")

    inst = ", ".join(instruments) if instruments else ""
    body = "\n".join([
        cards,
        viz.section(
            "optimised", 1, "What was optimised",
            "every combination of these values was run; everything else kept "
            "the value the config file gives it",
            f'<table><thead><tr><th>setting</th><th class="num">values</th>'
            f'<th>tried</th></tr></thead><tbody>{axis_rows}</tbody></table>'
            f'<h4>Held at the config\'s own values</h4>'
            f'<div>{viz.chips(held)}</div>'
            f'<p class="note" style="margin:14px 0 0">Source: '
            f'<code>{viz.esc(config_path)}</code></p>'),
        viz.section(
            "spread", 2, "Is the grid profitable, or just its best corner?",
            "net P&L of every combination. One tall bar over a red field is a "
            "fluke with good posture",
            viz.hist_svg(df["net_profit"].tolist() if total else [], cur)
            + (viz.callout(viz.esc(verdict), tone) if verdict else "")),
        viz.section(
            "results", 3, "Every combination",
            f"ranked by {sort} — click a column to re-sort, type to filter",
            _results_table(df, axes, cur)),
        viz.section(
            "settings", 4, "What each setting was worth",
            "the best ROW can be an accident of one combination; a value that "
            "wins its own column across the whole grid is one the data "
            "actually likes",
            _axis_blocks(df, axes, cur, by_axis)),
        viz.section(
            "winners", 5, "The best combinations, in full",
            "every statistic and the trades behind it, so the top row can be "
            "read rather than trusted",
            _winner_blocks(df, axes, cur, trades, sort)),
    ])

    subtitle = viz.meta_line([
        f"<b>{viz.esc(inst)}</b>" if inst else "",
        f"{period[0]} &rarr; {period[1]}" if period else "",
        f"{total:,} combinations",
        f"{bars:,} bars" if bars else "",
        f"{elapsed_min:.1f} min" if elapsed_min else "",
    ])

    return viz.page(
        title=f"{engine} optimisation{f' - {inst}' if inst else ''}",
        heading=f"{viz.esc(engine)} &mdash; optimisation",
        subtitle=subtitle, nav=NAV, body=body, extra_css=_CSS,
        footer=(
            "Produced by <code>tools/optimize.py</code>. Every figure comes "
            "from <code>orb.report.compute_stats</code> &mdash; the same "
            "function the single-backtest report uses, so a number here and "
            "the same number in a full report cannot disagree. Net P&amp;L is "
            "not comparable across a setting that changes trade size or stop "
            "distance; compare <code>avg_r</code> there. The best row of a "
            "grid is the best row of a grid: "
            "<code>tools/walk_optimize.py</code> tests whether it survives "
            "out of sample."))


# ==========================================================================
def write_report(path: str, **kwargs) -> str:
    """Build the page and write it. Returns the path."""
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(build_html(**kwargs))
    return path
