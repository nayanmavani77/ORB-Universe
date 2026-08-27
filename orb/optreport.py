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

Everything is inlined: one file, no assets, no network. It is meant to be
mailed, archived beside the CSVs and opened years later.

The stylesheet, the KPI tiles, the tables and the bar charts are `orb.report`'s
own. A second visual language for the same numbers would be a way of making
two reports disagree about what a drawdown looks like.
"""
from __future__ import annotations

import html
import math
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from . import optimize as opt
from .report import (_VIZ_CSS, _cls, _hbar_table, _m, _money, _panel,
                     _table, _trade_table, kpi)

#: how many result rows the page renders. The CSV always has every one; a
#: table of ten thousand rows is a file no browser opens twice.
MAX_ROWS = 400
#: how many winners get their trades listed
MAX_TRADE_TABLES = 3


# ==========================================================================
def _fmt(value, pattern: str = "{:,.2f}") -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "&mdash;"
    if isinstance(value, float) and math.isinf(value):
        return "&infin;"
    try:
        return pattern.format(value)
    except (TypeError, ValueError):
        return html.escape(str(value))


def _svg_hist(values: Sequence[float], cur: str, bins: int = 28) -> str:
    """Net P&L across every combination, as a histogram.

    The most honest picture an optimisation can show of itself. A grid whose
    mass sits above zero found something the settings only shade; a grid whose
    mass sits below zero found one lucky corner, and the winner is a sample.
    """
    vals = [float(v) for v in values if v is not None and not math.isnan(v)]
    if len(vals) < 2:
        return '<p class="muted">Not enough combinations to plot.</p>'
    lo, hi = min(vals), max(vals)
    if lo == hi:
        lo, hi = lo - 1.0, hi + 1.0
    counts, edges = np.histogram(vals, bins=bins, range=(lo, hi))
    top = int(counts.max()) or 1

    w, h, pad_l, pad_b, pad_t = 900, 260, 54, 34, 14
    plot_w, plot_h = w - pad_l - 18, h - pad_b - pad_t
    zero_x = (pad_l + (0.0 - lo) / (hi - lo) * plot_w) if lo < 0 < hi else None

    bars = []
    for i, n in enumerate(counts):
        if not n:
            continue
        x = pad_l + (edges[i] - lo) / (hi - lo) * plot_w
        bw = max(1.0, plot_w / bins - 2)
        bh = n / top * plot_h
        y = pad_t + plot_h - bh
        colour = "var(--neg-soft)" if edges[i + 1] <= 0 else "var(--pos-soft)"
        tip = (f"{n} combination{'s' if n != 1 else ''} between "
               f"{_m(edges[i], cur)} and {_m(edges[i + 1], cur)}")
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{bh:.1f}" '
            f'fill="{colour}" data-tip="{html.escape(tip)}"></rect>')

    ticks = []
    for f in (0.0, 0.25, 0.5, 0.75, 1.0):
        v = lo + (hi - lo) * f
        x = pad_l + f * plot_w
        ticks.append(f'<text x="{x:.1f}" y="{h - 10}" class="ax" '
                     f'text-anchor="middle">{_m(v, "")}</text>')
    zero = (f'<line x1="{zero_x:.1f}" y1="{pad_t}" x2="{zero_x:.1f}" '
            f'y2="{pad_t + plot_h}" class="zero"></line>'
            f'<text x="{zero_x:.1f}" y="{pad_t - 2}" class="ax" '
            f'text-anchor="middle">break even</text>') if zero_x else ""
    return (f'<svg class="chart" viewBox="0 0 {w} {h}" '
            f'preserveAspectRatio="none" role="img" '
            f'aria-label="Net P&amp;L across every combination">'
            f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{w - 18}" '
            f'y2="{pad_t + plot_h}" class="axis"></line>'
            f'{"".join(bars)}{zero}{"".join(ticks)}'
            f'<text x="4" y="{pad_t + 10}" class="ax">{top}</text>'
            f'<text x="4" y="{pad_t + plot_h}" class="ax">0</text></svg>')


def _results_table(df: pd.DataFrame, axes: Sequence[str],
                   cur: str) -> str:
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
        f'<th class="srt" data-i="{i}">{html.escape(c.replace("opt.", ""))}</th>'
        for i, c in enumerate(["#", "run"] + cols + metrics))
    body = []
    for rank, (_, row) in enumerate(shown.iterrows(), 1):
        # The run name earns its column: it is the name of the folder and of
        # the trades CSV, so without it a row here cannot be traced to
        # anything on disk.
        name = html.escape(str(row.get("run_name", "")))
        cells = [f'<td class="num" data-v="{rank}">{rank}</td>',
                 f'<td data-v="{name}"><code>{name}</code></td>']
        for c in cols:
            v = row[c]
            cells.append(f'<td data-v="{html.escape(str(v))}">'
                         f'{html.escape(str(v))}</td>')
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
            klass = "num " + (_cls(v) if c in ("net_profit", "expectancy",
                                               "avg_r", "total_r") else "")
            cells.append(f'<td class="{klass}" data-v="{raw}">'
                         f'{_fmt(v, pattern)}</td>')
        body.append(f"<tr>{''.join(cells)}</tr>")

    # Always say where the full data is, not only when the table was cut. The
    # page shows the headline metrics; the CSV has all of them.
    note = (f'<p class="muted">Showing the best {MAX_ROWS:,} of {len(df):,} '
            f'combinations. ' if len(df) > MAX_ROWS else
            f'<p class="muted">All {len(df):,} combinations. ')
    note += ('Every one, with every metric, is in '
             '<code>_summary/all_results.csv</code>.</p>')
    return (f'<div class="tools"><input id="flt" type="search" '
            f'placeholder="filter rows..." aria-label="Filter results">'
            f'<span class="muted" id="cnt"></span></div>'
            f'<div class="scroll"><table id="res" class="trades">'
            f'<thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>{note}')


def _axis_panels(df: pd.DataFrame, axes: Sequence[str], cur: str,
                 by_axis) -> str:
    """One panel per setting: what each of its values was worth on average."""
    out = []
    for axis in axes:
        if axis not in df.columns or df[axis].nunique() < 2:
            continue
        table = by_axis(df, axis)
        # `_hbar_table` reads `net_profit`, `trades` and `win_rate` by name.
        # The frame is built rather than renamed: the aggregate already HAS a
        # `net_profit` column (the total), and renaming `avg_net` onto it
        # produces two columns of that name — after which the chart is handed
        # a DataFrame where it expected a Series.
        #
        # The bar shows the AVERAGE per combination, not the total: a value
        # tried in more combinations would otherwise look better for having
        # been tried more often.
        bars = pd.DataFrame({"net_profit": table["avg_net"],
                             "trades": table["trades"],
                             "win_rate": table["avg_win_rate"]})
        chart = _hbar_table(bars, cur)
        # `report._table` formats a float with `{:,.2f}`, which renders an
        # infinite profit factor as the word "inf". A value with no losing
        # trades behind it deserves the symbol, so it is turned into one here
        # rather than by changing a helper the whole project shares.
        shown = table.round(2)
        for col in shown.columns:
            if shown[col].dtype.kind == "f" and np.isinf(shown[col]).any():
                shown[col] = [("∞" if isinstance(v, float)
                               and math.isinf(v) else v) for v in shown[col]]
        out.append(_panel(
            axis.replace("opt.", ""),
            f"average net P&L per combination at each value of {axis}, with "
            f"every other setting averaged over",
            chart + _table(shown, money_cols=("net_profit", "avg_net",
                                              "median_net"),
                           pct_cols=("avg_win_rate", "worst_dd_pct"),
                           index_name=axis)))
    return "".join(out)


def _winner_panel(df: pd.DataFrame, axes: Sequence[str], cur: str,
                  trades: Mapping[str, pd.DataFrame], sort: str) -> str:
    """The best rows in full — every statistic, and the trades behind them."""
    out = []
    for _, row in df.head(MAX_TRADE_TABLES).iterrows():
        name = str(row["run_name"])
        settings = " &middot; ".join(
            f"<b>{html.escape(a.replace('opt.', ''))}</b> "
            f"{html.escape(str(row[a]))}" for a in axes if a in df.columns)
        stats = "".join(
            f"<tr><td class='idx'>{html.escape(c.replace('_', ' '))}</td>"
            f"<td class='num {_cls(row.get(c)) if c in ('net_profit',) else ''}'>"
            f"{_fmt(row.get(c))}</td></tr>"
            for c, _k in opt.METRICS if c in df.columns)
        tdf = trades.get(name)
        trade_html = (_trade_table(tdf) if tdf is not None and not tdf.empty
                      else '<p class="muted">Trades for this combination were '
                           'not kept. Re-run with --trades to write one CSV '
                           'per combination.</p>')
        out.append(_panel(
            name,
            f"ranked #{len(out) + 1} by {sort}",
            f'<p class="sub">{settings}</p>'
            f'<div class="split"><div><table class="kv"><tbody>{stats}'
            f'</tbody></table></div><div>{trade_html}</div></div>'))
    return "".join(out)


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
    best = df.iloc[0] if total else None

    pf = df["profit_factor"].replace([np.inf, -np.inf], np.nan).median() \
        if total else float("nan")
    kpis = "".join([
        kpi("Combinations", f"{total:,}",
            f"{profitable:,} made money ({profitable / total * 100:.0f}%)"
            if total else ""),
        kpi("Best net P&amp;L", _m(float(df["net_profit"].max()), cur)
            if total else "&mdash;",
            f"worst {_m(float(df['net_profit'].min()), cur)}" if total else "",
            _cls(df["net_profit"].max() if total else 0)),
        kpi("Median net P&amp;L", _m(float(df["net_profit"].median()), cur)
            if total else "&mdash;",
            "the middle of the grid, not its best corner",
            _cls(df["net_profit"].median() if total else 0)),
        kpi("Median profit factor", _fmt(pf, "{:.2f}"),
            "across every combination"),
        kpi("Deepest drawdown", _fmt(float(df["max_dd_pct"].max()), "{:.1f}%")
            if total else "&mdash;", "worst in the grid", "neg"),
        kpi("Trades", f"{int(df['trades'].sum()):,}" if total else "0",
            f"median {df['trades'].median():,.0f} per combination"
            if total else ""),
    ])

    axis_rows = "".join(
        f"<tr><td class='idx'>{html.escape(k.replace('opt.', ''))}</td>"
        f"<td class='num'>{len(v)}</td><td>"
        + html.escape(", ".join(
            opt.show_value(specs[k], x) if specs and k in specs else str(x)
            for x in v)) + "</td></tr>"
        for k, v in selection.items())
    held_html = "".join(f"<span class='chip'>{html.escape(str(h))}</span>"
                        for h in held)

    verdict = ""
    if total:
        share = profitable / total
        if share >= 0.8:
            verdict = ("Most of the grid made money, so the settings are "
                       "shading a result the strategy produces anyway rather "
                       "than creating one.")
        elif share <= 0.35:
            verdict = ("Most of the grid LOST money. The winning row is a "
                       "corner of a losing field, which is what an optimisation "
                       "looks like when it is fitting the period rather than "
                       "finding an edge.")
        else:
            verdict = ("The grid is split. Read the per-setting panels below "
                       "rather than the top row: a value that wins its own "
                       "column is worth more than a row that won once.")

    period_text = f"{period[0]} &rarr; {period[1]}" if period else ""
    inst = ", ".join(instruments) if instruments else ""

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(engine)} optimisation{f' - {html.escape(inst)}' if inst else ''}</title>
<style>{_VIZ_CSS}
.tools{{display:flex;gap:10px;align-items:center;margin:0 0 10px}}
.tools input{{flex:0 0 260px;padding:6px 9px;border:1px solid var(--line);
border-radius:6px;background:var(--card);color:var(--ink);font:inherit}}
.scroll{{overflow-x:auto;max-height:70vh;overflow-y:auto}}
.scroll thead th{{position:sticky;top:0;background:var(--card);z-index:1}}
th.srt{{cursor:pointer;user-select:none}}
th.srt:hover{{color:var(--accent)}}
th.srt::after{{content:"";opacity:.45;font-size:10px}}
th.srt.asc::after{{content:" \\25B2"}}
th.srt.desc::after{{content:" \\25BC"}}
.chip{{display:inline-block;padding:2px 8px;margin:0 6px 6px 0;border-radius:99px;
border:1px solid var(--line);color:var(--muted);font-size:12px}}
.split{{display:grid;grid-template-columns:minmax(220px,320px) 1fr;gap:18px}}
@media(max-width:820px){{.split{{grid-template-columns:1fr}}}}
table.kv td{{padding:3px 8px}}
svg.chart .axis,svg.chart .zero{{stroke:var(--line)}}
svg.chart .zero{{stroke-dasharray:3 3}}
svg.chart text.ax{{fill:var(--muted);font-size:11px}}
</style></head>
<body class="viz"><div id="tip"></div><div class="wrap">

<header>
  <div>
    <h1>{html.escape(engine)} &mdash; optimisation</h1>
    <p class="sub">{html.escape(inst)}{' &middot; ' if inst else ''}
      {period_text} &middot; {total:,} combinations
      {f'&middot; {bars:,} bars' if bars else ''}
      {f'&middot; {elapsed_min:.1f} min' if elapsed_min else ''}</p>
  </div>
</header>

<div class="kpis">{kpis}</div>

{_panel("What was optimised",
        "every combination of these values was run; everything else kept the "
        "value the config file gives it",
        f"<table><thead><tr><th>setting</th><th>values</th><th>tried</th>"
        f"</tr></thead><tbody>{axis_rows}</tbody></table>"
        f"<h4 class='muted'>Held at the config's own values</h4>"
        f"<div>{held_html}</div>"
        f"<p class='note'>Source: {html.escape(config_path)}</p>")}

{_panel("Is the grid profitable, or just its best corner?",
        "net P&L of every combination. One tall bar over a red field is a "
        "fluke with good posture",
        _svg_hist(df["net_profit"].tolist() if total else [], cur)
        + (f"<p class='note'>{html.escape(verdict)}</p>" if verdict else ""))}

{_panel("Every combination",
        f"ranked by {sort} &mdash; click a column to re-sort, type to filter",
        _results_table(df, axes, cur))}

<h2>What each setting was worth</h2>
{_axis_panels(df, axes, cur, by_axis)}

<h2>The best combinations, in full</h2>
{_winner_panel(df, axes, cur, trades, sort)}

<p class="note">Produced by <code>tools/optimize.py</code>. Every figure comes
from <code>orb.report.compute_stats</code> &mdash; the same function the
single-backtest report uses, so a number here and the same number in a full
report cannot disagree. Net P&amp;L is not comparable across a setting that
changes trade size or stop distance; compare <code>avg_r</code> there. The best
row of a grid is the best row of a grid: <code>tools/walk_optimize.py</code>
tests whether it survives out of sample.</p>

</div>
<script>
(function(){{
  var t=document.getElementById('res'); if(!t) return;
  var tb=t.tBodies[0], rows=[].slice.call(tb.rows), dir={{}};
  [].forEach.call(t.tHead.rows[0].cells,function(th,i){{
    th.addEventListener('click',function(){{
      var d=dir[i]=(dir[i]==='desc'?'asc':'desc'), s=(d==='asc'?1:-1);
      [].forEach.call(t.tHead.rows[0].cells,function(o){{
        o.classList.remove('asc','desc');}});
      th.classList.add(d);
      rows.sort(function(a,b){{
        var x=a.cells[i].dataset.v, y=b.cells[i].dataset.v;
        var nx=parseFloat(x), ny=parseFloat(y);
        if(!isNaN(nx)&&!isNaN(ny)) return (nx-ny)*s;
        return String(x).localeCompare(String(y))*s;}});
      rows.forEach(function(r){{tb.appendChild(r);}});
    }});
  }});
  var f=document.getElementById('flt'), c=document.getElementById('cnt');
  function run(){{
    var q=f.value.toLowerCase(), n=0;
    rows.forEach(function(r){{
      var hit=!q||r.textContent.toLowerCase().indexOf(q)>-1;
      r.style.display=hit?'':'none'; if(hit) n++;}});
    c.textContent=q?(n+' of '+rows.length+' rows'):'';
  }}
  f.addEventListener('input',run);
}})();
</script>
</body></html>"""


# ==========================================================================
def write_report(path: str, **kwargs) -> str:
    """Build the page and write it. Returns the path."""
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(build_html(**kwargs))
    return path
