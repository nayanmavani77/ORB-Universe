"""The HTML report for several walk-forwards traded on ONE account.

`orb/wfreport.py` reports one walk. This reports what happens when the walks
are put together, which is a different question and the one that decides
whether the account survives.

Each cell — an engine on a symbol — chose its settings from its own history and
nothing else, so nothing here is a blend of markets. Then every cell's
out-of-sample trades go onto one balance, in the order they really closed, and
the page leads with the only number that cannot be worked out from the separate
reports:

    APART       the sum of each cell's own worst drawdown
    TOGETHER    the worst drawdown one account actually felt

Four cells at 12% each are not 48% and are not 12%. Where the answer lands
depends entirely on whether they lose at the same time, and this page measures
it rather than assuming it. If TOGETHER is close to APART the cells are one
trade wearing four names, and the diversification is imaginary.

Beneath that: the combined curve, what each cell contributed, how often several
cells held a position at once, and a link to each cell's own full report.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Mapping, Sequence

import pandas as pd

from . import optviz as viz
from ..optimizer import walkforward as wf

#: rows of the merged trade list the page renders
MAX_TRADES = 2000

NAV = (("headline", "Combined"), ("curve", "The curve"),
       ("cells", "Cell by cell"), ("windows", "Windows"),
       ("overlap", "Overlap"), ("trades", "Trades"))

_CSS = """
.big{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));
 gap:0;border:1px solid var(--line);border-radius:14px;overflow:hidden;
 background:var(--surface-0);margin:0 0 4px}
.big > div{padding:18px 20px;border-right:1px solid var(--line)}
.big > div:last-child{border-right:0}
.big .k{color:var(--text-muted);font-size:11px;text-transform:uppercase;
 letter-spacing:.075em;font-weight:700;margin-bottom:7px}
.big .v{font-size:29px;font-weight:680;letter-spacing:-.03em;
 font-variant-numeric:tabular-nums;line-height:1.1}
.big .m{color:var(--text-muted);font-size:12.5px;margin-top:5px}
.big .arrow{font-size:29px;font-weight:400;color:var(--text-muted)}
td.cell{font-weight:650;white-space:nowrap}
details.cellwin{border:1px solid var(--line);border-radius:12px;
 margin:0 0 10px;background:var(--surface-0);overflow:hidden}
details.cellwin > summary{cursor:pointer;padding:13px 17px;font-weight:650;
 list-style:none;display:flex;align-items:center;gap:14px;flex-wrap:wrap}
details.cellwin > summary::-webkit-details-marker{display:none}
/* the triangle is DRAWN, not a character: a font without U+25B8 renders the
   marker as a tofu box, and the disclosure arrow is the one thing on the row
   that has to be unmistakable */
details.cellwin > summary::before{content:"";flex:none;width:0;height:0;
 border-left:6px solid var(--text-muted);border-top:4.5px solid transparent;
 border-bottom:4.5px solid transparent;transition:transform .12s}
details.cellwin[open] > summary::before{transform:rotate(90deg)}
details.cellwin > summary .sum{color:var(--text-muted);font-weight:400;
 font-size:12.5px;font-variant-numeric:tabular-nums}
details.cellwin > div{padding:0 14px 14px}
.wtable{font-size:12.5px}
.wtable .fitcol{background:var(--surface-2)}
.wtable tr.grp th{font-size:10.5px;letter-spacing:.08em;border-bottom:0;
 color:var(--text-muted);text-align:center;padding-bottom:4px}
.set{display:inline-block;border:1px solid var(--line);border-radius:6px;
 padding:1px 7px;margin:0 4px 4px 0;font-size:11px;white-space:nowrap;
 background:var(--surface-2)}
.set i{color:var(--text-muted);font-style:normal;margin-right:6px}
tr.total td{border-top:2px solid var(--line-strong);font-weight:700;
 background:var(--surface-2)}
"""


def _cell_rows(cells: Sequence[Mapping], cur: str) -> str:
    body = []
    for c in cells:
        m = c["metrics"]
        body.append(
            f'<tr><td class="cell">{viz.esc(c["cell"])}</td>'
            f'<td>{viz.esc(c["engine"])}</td>'
            f'<td>{viz.esc(c["instrument"] or "—")}</td>'
            f'<td class="num">{c["combinations"]:,}</td>'
            f'<td class="num">{c["windows"]}</td>'
            f'<td>{viz.esc(c["select"])}</td>'
            f'<td class="num {viz.sign_class(m["net_profit"])}">'
            f'{viz.num(m["net_profit"], "{:,.0f}")}</td>'
            f'<td class="num {viz.sign_class(m["total_r"])}">'
            f'{viz.num(m["total_r"], "{:.1f}")}</td>'
            f'<td class="num">{int(m["trades"] or 0):,}</td>'
            f'<td class="num">{viz.num(m["max_dd_money"], "{:,.0f}")}</td>'
            f'<td class="num">{viz.num(m["max_dd_pct"], "{:.1f}%")}</td>'
            f'<td class="num">{viz.num(m["profit_factor"], "{:.2f}")}</td>'
            f'</tr>')
    return "".join(body)


def _overlap(trades: Sequence) -> Dict[str, Any]:
    """How often more than one cell held a position at the same moment.

    This is the mechanism behind the combined drawdown, and it is not visible
    in any single cell's report. Cells that never overlap cannot lose together
    no matter how correlated their markets are; cells that are usually all open
    at once are one position wearing several names.

    Counted by sweeping the open/close events in time, which is exact and does
    not care how long a trade ran.
    """
    if not trades:
        return {"max": 0, "share": {}, "trades": 0}
    events = []
    for t in trades:
        events.append((t.entry_time, 1))
        events.append((t.exit_time, -1))
    events.sort(key=lambda e: (e[0], -e[1]))
    open_now, peak = 0, 0
    # time spent at each concurrency level, so "usually alone" and "usually
    # three deep" can be told apart
    held: Dict[int, float] = {}
    last = events[0][0]
    for when, delta in events:
        span = (when - last).total_seconds()
        if span > 0:
            held[open_now] = held.get(open_now, 0.0) + span
        last = when
        open_now += delta
        peak = max(peak, open_now)
    busy = sum(v for k, v in held.items() if k >= 1) or 1.0
    share = {k: v / busy * 100.0 for k, v in held.items() if k >= 1}
    return {"max": peak, "share": share, "trades": len(trades)}


#: the per-window columns, the same ones a single cell's own report uses so
#: the two pages cannot describe the same window differently.
WINDOW_METRICS = (("net_profit", "net", "{:,.0f}"),
                  ("avg_r", "R/trade", "{:+.3f}"),
                  ("trades", "trades", "{:,.0f}"),
                  ("win_rate", "win %", "{:.0f}"))


def _cell_windows(cells: Sequence[Mapping]) -> str:
    """Every cell's window record: what it chose, and what that then did.

    Folded shut by default and one block per cell, because four cells over
    seventy windows is three hundred rows and nobody opens all of them at
    once. The summary line carries enough — how many windows, how many of them
    paid — to decide which one to open.
    """
    out = []
    for c in cells:
        steps = [s for s in getattr(c["result"], "steps", [])
                 if not s.skipped]
        if not steps:
            continue
        up = sum(1 for s in steps
                 if float(s.test.get("net_profit") or 0) > 0)
        head = ("".join(f'<th class="num fitcol">{lab}</th>'
                        for _k, lab, _f in WINDOW_METRICS)
                + "".join(f'<th class="num">{lab}</th>'
                          for _k, lab, _f in WINDOW_METRICS))
        rows = []
        for step in steps:
            w = step.window
            chips = "".join(
                f'<span class="set"><i>{viz.esc(k.replace("opt.", ""))}</i>'
                f'{viz.esc(v)}</span>' for k, v in step.params.items()) \
                or f'<code>{viz.esc(step.picks[0] if step.picks else "")}</code>'
            cells_html = []
            for src, klass in ((step.fit, "fitcol"), (step.test, "")):
                for key, _lab, pattern in WINDOW_METRICS:
                    v = src.get(key)
                    sign = (viz.sign_class(v)
                            if key in ("net_profit", "avg_r") else "")
                    cells_html.append(f'<td class="num {klass} {sign}">'
                                      f'{viz.num(v, pattern)}</td>')
            rows.append(
                f'<tr><td class="num">{w.index}</td>'
                f'<td class="when">{w.test_start} &rarr; {w.last_test_day}</td>'
                f'<td class="free">{chips}</td>{"".join(cells_html)}</tr>')
        out.append(
            f'<details class="cellwin"><summary>{viz.esc(c["cell"])}'
            f'<span class="sum">{len(steps)} window(s) &middot; {up} in '
            f'profit &middot; chose from {c["combinations"]:,} combinations '
            f'&middot; best = highest {viz.esc(c["select"])}</span></summary>'
            f'<div><div class="scroll"><table class="wtable"><thead>'
            f'<tr class="grp"><th colspan="3"></th>'
            f'<th class="fitcol" colspan="{len(WINDOW_METRICS)}">'
            f'IN THE FIT WINDOW</th>'
            f'<th colspan="{len(WINDOW_METRICS)}">OUT OF SAMPLE</th></tr>'
            f'<tr><th class="num">#</th><th>traded through</th>'
            f'<th>settings it chose</th>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div></div></details>')
    return "".join(out) or '<p class="muted">No windows were traded.</p>'


def build_html(*, cells: Sequence[Mapping], merged: Sequence,
               metrics: Mapping[str, Any], initial_balance: float,
               currency: str = "", out_root: str = "") -> str:
    """The whole page, as one string."""
    cur = currency
    apart = sum(float(c["metrics"].get("max_dd_money") or 0) for c in cells)
    together = float(metrics.get("max_dd_money") or 0)
    saved = (1 - together / apart) * 100.0 if apart else 0.0
    net = float(metrics.get("net_profit") or 0)

    engines = sorted({c["engine"] for c in cells})
    symbols = sorted({c["instrument"] for c in cells if c["instrument"]})
    spans = [c["oos"] for c in cells if c.get("oos")]
    oos = (f"{min(s[0] for s in spans)} &rarr; {max(s[1] for s in spans)}"
           if spans else "")

    # ---- the headline the separate reports cannot show -------------------
    verdict = (
        "One cell on its own: apart and together are the same number by "
        "definition, so there is no diversification to measure here. Run more "
        "than one cell for this section to say anything."
        if len(cells) < 2 else
        "The cells lost together. On this evidence there is no "
        "diversification to bank on — the account felt very nearly the sum of "
        "every cell's worst moment." if saved < 15 else
        "The cells did NOT bottom together. The account's worst moment was "
        f"{saved:.0f}% shallower than the sum of the separate ones, and that "
        "difference is the only thing running them side by side bought you.")
    headline = (
        f'<div class="big">'
        f'<div><div class="k">Apart</div>'
        f'<div class="v">{viz.money(apart, cur)}</div>'
        f'<div class="m">every cell at its own worst, added up — the drawdown '
        f'you would fear from reading {len(cells)} separate reports</div></div>'
        f'<div><div class="k">Together</div>'
        f'<div class="v {"pos" if saved > 0 else "neg"}">'
        f'{viz.money(together, cur)}</div>'
        f'<div class="m">what ONE account actually felt, '
        f'{viz.num(metrics.get("max_dd_pct"), "{:.1f}%")} of its balance</div>'
        f'</div>'
        f'<div><div class="k">The difference</div>'
        f'<div class="v">{"&mdash;" if len(cells) < 2 else f"{abs(saved):.0f}%"}</div>'
        f'<div class="m">'
        + ("one cell — nothing to combine" if len(cells) < 2 else
           f'{"shallower" if saved > 0 else "DEEPER"} than the sum of its '
           f'parts') + '</div></div></div>')

    cards = viz.kpis([
        viz.kpi("Combined P&amp;L", viz.money(net, cur),
                f"across {len(cells)} cell(s)", viz.sign_class(net),
                "good" if net > 0 else "bad"),
        viz.kpi("Combined drawdown",
                viz.num(metrics.get("max_dd_pct"), "{:.1f}%"),
                f"{viz.money(together, cur)} on closed trades"),
        viz.kpi("Total R", viz.num(metrics.get("total_r"), "{:.1f}"),
                f"{viz.num(metrics.get('avg_r'), '{:+.3f}')} per trade",
                viz.sign_class(metrics.get("total_r"))),
        viz.kpi("Trades", f"{int(metrics.get('trades') or 0):,}",
                f"{viz.num(metrics.get('win_rate'), '{:.1f}')}% won"),
        viz.kpi("Profit factor", viz.num(metrics.get("profit_factor"),
                                         "{:.2f}"), "gross win / gross loss"),
        viz.kpi("Cells", f"{len(cells)}",
                f"{len(engines)} engine(s) &times; "
                f"{len(symbols) or 1} symbol(s)"),
    ])

    # ---- the curve -------------------------------------------------------
    rebased = wf.rebase(list(merged), initial_balance)
    times = [rebased[0].entry_time] + [t.exit_time for t in rebased]
    eq = [initial_balance] + [t.balance_after for t in rebased]
    peak, dd = eq[0], []
    for v in eq:
        peak = max(peak, v)
        dd.append((v - peak) / peak * 100.0 if peak else 0.0)

    # ---- contribution ----------------------------------------------------
    bars = [(c["cell"], float(c["metrics"].get("net_profit") or 0),
             f'{int(c["metrics"].get("trades") or 0):,} trades &middot; '
             f'{float(c["metrics"].get("max_dd_pct") or 0):.1f}% DD',
             f'{c["cell"]} — {int(c["metrics"].get("trades") or 0):,} trades, '
             f'own drawdown {float(c["metrics"].get("max_dd_money") or 0):,.0f}')
            for c in cells]

    over = _overlap(rebased)
    share_rows = [(f"{k} open at once", v, "", f"{v:.0f}% of the time the "
                   f"account had a position, it had {k}")
                  for k, v in sorted(over["share"].items())]
    overlap_html = (
        viz.hbars(share_rows, diverging=False, series="--s-1", span=100.0,
                  fmt=lambda v: f"{v:.0f}%")
        + viz.callout(
            f"At its busiest the account held <b>{over['max']}</b> position(s) "
            f"at once. Cells that are never open together cannot lose "
            f"together, whatever their markets do; cells that are usually all "
            f"open at once are one position wearing "
            f"{len(cells)} names.")
        if share_rows else '<p class="muted">No overlap to measure.</p>')

    frame = pd.DataFrame()
    from .wfreport import trades_frame
    frame = trades_frame(list(merged), initial_balance)
    from .report import _trade_table

    body = "\n".join([
        cards,
        viz.section(
            "headline", 1, "Apart, and together",
            "the number no single cell's report can show you: whether these "
            "strategies have their bad days on the same days",
            headline + viz.callout(viz.esc(verdict),
                                   "bad" if saved < 15 else "good")),
        viz.section(
            "curve", 2, "The combined out-of-sample curve",
            "every cell's out-of-sample trades on one balance, in the order "
            "they really closed — nothing on this curve was chosen with "
            "hindsight",
            viz.equity_svg(times, eq, dd, initial_balance, cur)
            if len(eq) > 1 else '<p class="muted">Not enough trades.</p>'),
        viz.section(
            "cells", 3, "Cell by cell",
            "each of these chose its settings from its own history only — no "
            "cell ever saw another's fit window",
            f'<div class="scroll"><table><thead><tr><th>cell</th>'
            f'<th>engine</th><th>symbol</th><th class="num">combos</th>'
            f'<th class="num">windows</th><th>rule</th>'
            f'<th class="num">net</th><th class="num">total R</th>'
            f'<th class="num">trades</th><th class="num">own DD</th>'
            f'<th class="num">own DD%</th><th class="num">PF</th></tr></thead>'
            f'<tbody>{_cell_rows(cells, cur)}'
            f'<tr class="total"><td class="cell">COMBINED</td><td></td><td>'
            f'</td><td></td><td></td><td></td>'
            f'<td class="num {viz.sign_class(net)}">'
            f'{viz.num(net, "{:,.0f}")}</td>'
            f'<td class="num">{viz.num(metrics.get("total_r"), "{:.1f}")}</td>'
            f'<td class="num">{int(metrics.get("trades") or 0):,}</td>'
            f'<td class="num">{viz.num(together, "{:,.0f}")}</td>'
            f'<td class="num">{viz.num(metrics.get("max_dd_pct"), "{:.1f}%")}'
            f'</td><td class="num">'
            f'{viz.num(metrics.get("profit_factor"), "{:.2f}")}</td></tr>'
            f'</tbody></table></div>'
            f'<h4>What each cell put into the account</h4>'
            + viz.hbars(bars, cur)),
        viz.section(
            "windows", 4, "Window by window, cell by cell",
            "the settings each cell chose for each fortnight, how they had "
            "looked on the fit window that chose them, and what they then did "
            "on days they had never seen",
            _cell_windows(cells)),
        viz.section(
            "overlap", 5, "How often they were open together",
            "the mechanism behind the number at the top — cells that never "
            "hold a position at the same moment cannot draw down together",
            overlap_html),
        viz.section(
            "trades", 6, "Every trade on the combined account",
            "the merged record, in closing order, each row naming the cell it "
            "came from",
            f'<div class="scroll">'
            f'{_trade_table(frame, limit=MAX_TRADES, lead=["cell"])}</div>'
            if not frame.empty else '<p class="muted">No trades.</p>'),
    ])

    subtitle = viz.meta_line([
        f"<b>{viz.esc(', '.join(engines))}</b>",
        viz.esc(", ".join(symbols)) if symbols else "",
        f"out of sample {oos}" if oos else "",
        f"{len(cells)} independent walk-forward(s)",
        f"one {viz.money(initial_balance, cur)} account",
    ])

    return viz.page(
        title=f"portfolio walk-forward - {', '.join(engines)}",
        heading="portfolio &mdash; walk-forward",
        subtitle=subtitle, nav=NAV, body=body, extra_css=_CSS,
        footer=(
            "Produced by <code>tools/walk_optimize_all.py</code>. Each cell is "
            "an independent walk-forward written by the same code as a "
            "single-engine run &mdash; its own grid, its own fit windows, its "
            "own choices, and its own report. They are joined only at the end, "
            "on one balance, in closing order. A cell's own drawdown is "
            "measured on that cell alone; the combined drawdown is measured on "
            "the merged curve, which is the one an account would have lived "
            "through."))


def write_report(path: str, **kwargs) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(build_html(**kwargs))
    return path
