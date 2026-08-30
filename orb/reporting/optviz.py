"""The look of the optimiser reports.

`orb/report.py` styles the single-backtest report. These two pages — the grid
(`orb/optreport.py`) and the walk-forward (`orb/wfreport.py`) — ask a different
question and are read differently, so they get their own presentation layer
here rather than borrowing that one's.

What that buys, and why each piece is here:

  * **a page you can navigate.** A grid report is six thousand pixels tall. It
    gets a sticky bar with the section list, so the reader can jump to the
    stability table without scrolling past four hundred rows to find it.
  * **charts with a scale on them.** The old equity curve had two y-labels and
    no gridlines, which makes a curve decorative rather than readable. Every
    chart here carries gridlines, a labelled axis and a hover readout.
  * **light and dark, both chosen.** The dark steps are the dark column of the
    validated palette, not an inversion of the light one. The toggle wins over
    the OS setting in both directions and is remembered.
  * **numbers that survive greyscale.** Sign is always written as well as
    coloured, every bar is labelled, and every status word (SETTLED / MOVED)
    is a word before it is a colour.

The trading numbers are untouched: this module renders, it does not compute.
Nothing here imports anything that runs a backtest.
"""
from __future__ import annotations

import html
import json
import math
from typing import Any, Iterable, Mapping, Optional, Sequence

# ==========================================================================
# Palette
# ==========================================================================
# The categorical hues, the diverging pair and both surfaces are the validated
# reference palette — the same values `orb/report.py` uses. Two reports of the
# same account must not disagree about what a drawdown looks like, so the
# COLOURS are shared even though the layout is not. What changed here is
# everything else: type scale, spacing, chart anatomy, navigation.
_LIGHT = """
 --surface-0:#ffffff; --surface-1:#fbfbfa; --surface-2:#f4f3f0;
 --surface-3:#eceae5; --line:#e3e2de; --line-strong:#cfcec9;
 --text-primary:#0b0b0b; --text-secondary:#52514e; --text-muted:#78766f;
 --pos:#1b7f4d; --neg:#c0392b; --pos-soft:#1baf7a; --neg-soft:#e34948;
 --s-1:#2a78d6; --s-2:#eb6834; --s-3:#1baf7a; --s-4:#eda100;
 --grid:#e8e7e3; --chip-pos-bg:#e7f3ec; --chip-neg-bg:#fbeae8;
 --shadow:0 1px 2px rgba(11,11,11,.05),0 4px 12px rgba(11,11,11,.04);
"""
_DARK = """
 color-scheme:dark;
 --surface-0:#141413; --surface-1:#1a1a19; --surface-2:#232322;
 --surface-3:#2c2c2a; --line:#383835; --line-strong:#4a4a46;
 --text-primary:#ffffff; --text-secondary:#c3c2b7; --text-muted:#96958c;
 --pos:#4ec27f; --neg:#e66767; --pos-soft:#199e70; --neg-soft:#e66767;
 --s-1:#3987e5; --s-2:#d95926; --s-3:#199e70; --s-4:#c98500;
 --grid:#2f2f2d; --chip-pos-bg:#12331f; --chip-neg-bg:#3a1b18;
 --shadow:0 1px 2px rgba(0,0,0,.4),0 4px 14px rgba(0,0,0,.28);
"""

CSS = r"""
*{box-sizing:border-box}
:root{color-scheme:light;""" + _LIGHT + r"""}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme=light])){""" \
    + _DARK + r"""}}
:root[data-theme=dark]{""" + _DARK + r"""}

html{scroll-behavior:smooth;scroll-padding-top:76px}
body{margin:0;background:var(--surface-1);color:var(--text-primary);
 font:14.5px/1.6 ui-sans-serif,-apple-system,BlinkMacSystemFont,"Segoe UI",
 Roboto,Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased;
 text-rendering:optimizeLegibility}
.mono,code,.run{font-family:ui-monospace,SFMono-Regular,"SF Mono",Menlo,
 Consolas,"Liberation Mono",monospace}
code{background:var(--surface-3);padding:1px 6px;border-radius:5px;
 font-size:.87em}
a{color:var(--s-1)}

/* ---- the bar that stays ------------------------------------------------ */
.topbar{position:sticky;top:0;z-index:40;background:var(--surface-1);
 border-bottom:1px solid var(--line);backdrop-filter:saturate(1.6) blur(8px)}
.topbar .in{max-width:1520px;margin:0 auto;padding:0 28px;height:56px;
 display:flex;align-items:center;gap:20px}
.brand{font-weight:680;letter-spacing:-.015em;white-space:nowrap;font-size:15px}
.brand .kind{color:var(--text-muted);font-weight:500}
.tabs{display:flex;gap:2px;overflow-x:auto;flex:1;scrollbar-width:none}
.tabs::-webkit-scrollbar{display:none}
.tabs a{color:var(--text-secondary);text-decoration:none;font-size:13px;
 padding:6px 11px;border-radius:7px;white-space:nowrap}
.tabs a:hover{background:var(--surface-3);color:var(--text-primary)}
.tabs a.on{background:var(--surface-3);color:var(--text-primary);font-weight:600}
.toggle{flex:none;background:var(--surface-2);border:1px solid var(--line);
 color:var(--text-secondary);border-radius:8px;padding:6px 10px;font:inherit;
 font-size:12.5px;cursor:pointer;display:flex;align-items:center;gap:6px}
.toggle:hover{background:var(--surface-3);color:var(--text-primary)}

/* ---- page -------------------------------------------------------------- */
.wrap{max-width:1520px;margin:0 auto;padding:30px 28px 90px}
header.doc{margin:0 0 26px}
h1{font-size:31px;line-height:1.15;margin:0 0 8px;letter-spacing:-.028em;
 font-weight:700}
.sub{color:var(--text-secondary);margin:0;font-size:14px}
.sub .dot{color:var(--text-muted);margin:0 8px}
.sub b{color:var(--text-primary);font-weight:600}

section{margin:44px 0 0;scroll-margin-top:76px}
section > h2{font-size:19px;margin:0 0 4px;letter-spacing:-.018em;
 font-weight:660;display:flex;align-items:baseline;gap:11px}
section > h2 .n{font-size:11.5px;font-weight:700;color:var(--text-muted);
 letter-spacing:.09em;font-variant-numeric:tabular-nums}
.note{color:var(--text-muted);margin:0 0 14px;font-size:13.5px;max-width:82ch;
 line-height:1.55}
.card{background:var(--surface-0);border:1px solid var(--line);
 border-radius:14px;padding:20px 22px;box-shadow:var(--shadow)}
.card.flush{padding:0;overflow:hidden}
h4{margin:22px 0 8px;font-size:13.5px;font-weight:650;
 display:flex;align-items:center;gap:9px;flex-wrap:wrap}
h4:first-child{margin-top:0}

/* ---- KPI row ----------------------------------------------------------- */
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(186px,1fr));
 gap:12px;margin:0 0 6px}
.kpi{background:var(--surface-0);border:1px solid var(--line);
 border-radius:14px;padding:15px 17px 16px;box-shadow:var(--shadow);
 position:relative;overflow:hidden}
.kpi::before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;
 background:var(--line-strong)}
.kpi.lead::before{background:var(--s-1)}
.kpi.good::before{background:var(--pos)}
.kpi.bad::before{background:var(--neg)}
.kpi .k{color:var(--text-muted);font-size:11px;text-transform:uppercase;
 letter-spacing:.075em;font-weight:700;margin-bottom:7px}
.kpi .v{font-size:26px;font-weight:660;letter-spacing:-.028em;
 font-variant-numeric:tabular-nums;line-height:1.1}
.kpi .m{color:var(--text-muted);font-size:12.5px;margin-top:5px;line-height:1.4}

.pos{color:var(--pos)} .neg{color:var(--neg)} .muted{color:var(--text-muted)}

/* ---- verdict / callout ------------------------------------------------- */
.callout{background:var(--surface-2);border:1px solid var(--line);
 border-left:3px solid var(--s-1);border-radius:0 10px 10px 0;
 padding:13px 17px;margin:16px 0 0;font-size:13.5px;line-height:1.6;
 color:var(--text-secondary);max-width:96ch}
.callout.bad{border-left-color:var(--neg)}
.callout.good{border-left-color:var(--pos)}
.callout b{color:var(--text-primary)}
.verdict{display:inline-block;font-size:10.5px;font-weight:750;
 letter-spacing:.07em;padding:2.5px 8px;border-radius:5px;
 background:var(--surface-3);color:var(--text-secondary)}
.verdict.pos{background:var(--chip-pos-bg);color:var(--pos)}
.verdict.neg{background:var(--chip-neg-bg);color:var(--neg)}
.chip{display:inline-block;padding:3px 10px;margin:0 6px 6px 0;
 border-radius:99px;border:1px solid var(--line);background:var(--surface-2);
 color:var(--text-secondary);font-size:12px}

/* ---- tables ------------------------------------------------------------ */
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;padding:9px 12px;border-bottom:1px solid var(--line-strong);
 color:var(--text-muted);font-weight:650;white-space:nowrap;font-size:11.5px;
 text-transform:uppercase;letter-spacing:.05em}
td{padding:8px 12px;border-bottom:1px solid var(--line);white-space:nowrap;
 vertical-align:top}
tbody tr:last-child td{border-bottom:0}
tbody tr:hover td{background:var(--surface-2)}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
td.idx{font-weight:620;white-space:nowrap}
td .m{color:var(--text-muted);font-size:11.5px;font-weight:400;
 text-transform:none;letter-spacing:0}
/* `free`, not `wrap`: `.wrap` is the page container, and a cell sharing
   that name inherits its 30/90px padding — which is how a one-line row
   ends up 140px tall. */
td.free{white-space:normal;min-width:280px;line-height:1.5}
table.kv td{padding:5px 12px}
table.kv td.idx{color:var(--text-secondary);font-weight:500}
.tag{display:inline-block;padding:1.5px 8px;border-radius:99px;font-size:11px;
 font-weight:700;letter-spacing:.03em}
.tag.buy{background:var(--chip-pos-bg);color:var(--pos)}
.tag.sell{background:var(--chip-neg-bg);color:var(--neg)}
.run{font-size:12px;color:var(--text-secondary)}
.scroll{max-height:560px;overflow:auto;border:1px solid var(--line);
 border-radius:12px;background:var(--surface-0)}
.scroll table{font-size:12.5px}
.scroll thead th{position:sticky;top:0;background:var(--surface-2);z-index:2;
 box-shadow:inset 0 -1px 0 var(--line-strong)}
tr.walk td{background:var(--chip-pos-bg)}
tr.walk:hover td{background:var(--chip-pos-bg)}
tr.walk td.idx b{color:var(--pos)}
tr.walk td:first-child{box-shadow:inset 3px 0 0 var(--pos)}

/* sortable + filterable grid */
.tools{display:flex;gap:12px;align-items:center;margin:0 0 12px;flex-wrap:wrap}
.tools input{flex:0 0 280px;padding:8px 12px;border:1px solid var(--line);
 border-radius:9px;background:var(--surface-2);color:var(--text-primary);
 font:inherit;font-size:13px}
.tools input:focus{outline:2px solid var(--s-1);outline-offset:-1px;
 background:var(--surface-0)}
th.srt{cursor:pointer;user-select:none;position:relative}
th.srt:hover{color:var(--text-primary)}
/* drawn, not typed: these glyphs are missing from some system font stacks and
   render as tofu boxes, which reads as a broken page rather than a sort. */
th.srt::after{content:"";display:inline-block;margin-left:6px;width:0;height:0;
 border-left:4px solid transparent;border-right:4px solid transparent;
 border-top:5px solid var(--text-muted);opacity:.35;vertical-align:middle}
th.srt.desc::after{opacity:.9;border-top-color:var(--s-1)}
th.srt.asc::after{opacity:.9;border-top:0;border-bottom:5px solid var(--s-1)}

.split{display:grid;grid-template-columns:minmax(230px,300px) 1fr;gap:22px}
@media(max-width:900px){.split{grid-template-columns:1fr}}

/* ---- horizontal bars --------------------------------------------------- */
.hb{display:flex;flex-direction:column;gap:8px}
.hrow{display:flex;align-items:center;gap:14px}
.hlab{width:190px;flex:none;color:var(--text-secondary);font-size:12.5px;
 text-align:right;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
 font-variant-numeric:tabular-nums}
.htrack{position:relative;flex:1;height:24px;background:var(--surface-2);
 border-radius:5px}
.hzero{position:absolute;top:-2px;bottom:-2px;width:1px;
 background:var(--line-strong)}
.hfill{position:absolute;top:5px;bottom:5px;border-radius:4px}
.hval{width:104px;flex:none;text-align:right;font-size:12.5px;font-weight:650;
 font-variant-numeric:tabular-nums;white-space:nowrap}
.hmeta{width:126px;flex:none;color:var(--text-muted);font-size:12px;
 white-space:nowrap;font-variant-numeric:tabular-nums}
@media(max-width:820px){.hlab{width:110px}.hmeta{display:none}}

/* ---- charts ------------------------------------------------------------ */
.chart{width:100%;height:auto;display:block;overflow:visible}
.chart .grid{stroke:var(--grid);stroke-width:1}
.chart .axisline{stroke:var(--line-strong);stroke-width:1}
.chart .zero{stroke:var(--text-muted);stroke-width:1;stroke-dasharray:3 3;
 opacity:.6}
.chart text{fill:var(--text-muted);font-size:11px;
 font-variant-numeric:tabular-nums}
.chart text.val{fill:var(--text-secondary)}
.chart .cross{stroke:var(--text-muted);stroke-width:1;opacity:0}
.chart .dot{opacity:0}
.figwrap{position:relative}
.legend{display:flex;gap:18px;flex-wrap:wrap;margin:0 0 12px;
 color:var(--text-secondary);font-size:12.5px;align-items:center}
.swatch{width:11px;height:11px;border-radius:3px;display:inline-block;
 margin-right:7px;vertical-align:-1px}

#tip{position:fixed;pointer-events:none;opacity:0;transition:opacity .1s;
 background:var(--text-primary);color:var(--surface-0);padding:7px 11px;
 border-radius:8px;font-size:12px;font-weight:500;z-index:99;
 box-shadow:0 4px 16px rgba(0,0,0,.22);max-width:340px;line-height:1.45}
#tip .h{font-weight:700;display:block;margin-bottom:2px}

.foot{margin:52px 0 0;padding-top:20px;border-top:1px solid var(--line);
 color:var(--text-muted);font-size:12.5px;line-height:1.65;max-width:96ch}

@media print{
 .topbar,.tools{display:none}
 body{background:#fff}
 .card,.kpi{box-shadow:none;break-inside:avoid}
 .scroll{max-height:none;overflow:visible}
 section{break-inside:avoid-page}
}
"""

JS = r"""
(function(){
 var tip=document.getElementById('tip');
 function show(t,e){tip.innerHTML=t;tip.style.opacity=1;move(e);}
 function move(e){var w=tip.offsetWidth||0,h=tip.offsetHeight||0;
  tip.style.left=Math.max(8,Math.min(e.clientX+16,innerWidth-w-10))+'px';
  tip.style.top=Math.max(8,e.clientY-h-12)+'px';}
 function hide(){tip.style.opacity=0;}
 document.querySelectorAll('[data-tip]').forEach(function(el){
  el.addEventListener('mouseenter',function(e){show(el.dataset.tip,e);});
  el.addEventListener('mousemove',move);
  el.addEventListener('mouseleave',hide);});

 /* theme: the toggle beats the OS setting, in both directions, and is kept */
 var root=document.documentElement, btn=document.getElementById('themeToggle');
 try{var saved=localStorage.getItem('orb-theme');
     if(saved) root.dataset.theme=saved;}catch(err){}
 function label(){
  var dark=root.dataset.theme==='dark'||(!root.dataset.theme&&
    matchMedia('(prefers-color-scheme:dark)').matches);
  if(btn) btn.textContent=dark?'☀ Light':'☽ Dark';}
 label();
 if(btn) btn.addEventListener('click',function(){
  var dark=root.dataset.theme==='dark'||(!root.dataset.theme&&
    matchMedia('(prefers-color-scheme:dark)').matches);
  root.dataset.theme=dark?'light':'dark';
  try{localStorage.setItem('orb-theme',root.dataset.theme);}catch(err){}
  label();});

 /* which section am I in */
 var tabs=[].slice.call(document.querySelectorAll('.tabs a'));
 var secs=tabs.map(function(a){return document.querySelector(a.getAttribute('href'));});
 function spy(){
  var best=0;
  secs.forEach(function(s,i){if(s&&s.getBoundingClientRect().top<=90) best=i;});
  tabs.forEach(function(a,i){a.classList.toggle('on',i===best);});}
 if(tabs.length){spy();addEventListener('scroll',spy,{passive:true});}

 /* crosshair readout on every line chart that carries its own points */
 document.querySelectorAll('svg.chart[data-pts]').forEach(function(svg){
  var pts=JSON.parse(svg.dataset.pts), x0=+svg.dataset.x0, x1=+svg.dataset.x1;
  var cross=svg.querySelector('.cross'), dot=svg.querySelector('.dot');
  svg.addEventListener('mousemove',function(e){
   var r=svg.getBoundingClientRect();
   var vb=svg.viewBox.baseVal;
   var vx=(e.clientX-r.left)/r.width*vb.width;
   var f=(vx-x0)/(x1-x0);
   if(f<0||f>1){cross.style.opacity=0;dot.style.opacity=0;hide();return;}
   var i=Math.round(f*(pts.length-1)); var p=pts[i];
   var px=x0+i/(pts.length-1)*(x1-x0);
   cross.setAttribute('x1',px);cross.setAttribute('x2',px);
   cross.style.opacity=.7;
   dot.setAttribute('cx',px);dot.setAttribute('cy',p[3]);dot.style.opacity=1;
   show('<span class="h">'+p[0]+'</span>'+p[1]+'<br>'+p[2],e);});
  svg.addEventListener('mouseleave',function(){
   cross.style.opacity=0;dot.style.opacity=0;hide();});});

 /* the results grid: sort on the RAW value, filter on the rendered text */
 document.querySelectorAll('table[data-grid]').forEach(function(t){
  var tb=t.tBodies[0], rows=[].slice.call(tb.rows), dir={};
  [].forEach.call(t.tHead.rows[0].cells,function(th,i){
   th.addEventListener('click',function(){
    var d=dir[i]=(dir[i]==='desc'?'asc':'desc'), s=(d==='asc'?1:-1);
    [].forEach.call(t.tHead.rows[0].cells,function(o){
     o.classList.remove('asc','desc');});
    th.classList.add(d);
    rows.sort(function(a,b){
     var x=a.cells[i].dataset.v,y=b.cells[i].dataset.v;
     var nx=parseFloat(x),ny=parseFloat(y);
     if(!isNaN(nx)&&!isNaN(ny)) return (nx-ny)*s;
     return String(x).localeCompare(String(y))*s;});
    rows.forEach(function(r){tb.appendChild(r);});});});
  var f=document.getElementById(t.dataset.grid), c=document.getElementById(
    t.dataset.grid+'-count');
  if(!f) return;
  f.addEventListener('input',function(){
   var q=f.value.toLowerCase(), n=0;
   rows.forEach(function(r){
    var hit=!q||r.textContent.toLowerCase().indexOf(q)>-1;
    r.style.display=hit?'':'none'; if(hit) n++;});
   if(c) c.textContent=q?(n.toLocaleString()+' of '+
     rows.length.toLocaleString()+' rows'):'';});});
})();
"""


# ==========================================================================
# Formatting
# ==========================================================================
def esc(v) -> str:
    return html.escape(str(v))


def money(v, cur: str = "") -> str:
    """Compact money for labels: 1.2M / 41.3k / 940."""
    if v is None:
        return "&mdash;"
    v = float(v)
    if math.isinf(v):
        return "&infin;"
    a, sign = abs(v), ("-" if v < 0 else "")
    if a >= 1_000_000:
        s = f"{sign}{a / 1_000_000:,.2f}M"
    elif a >= 10_000:
        s = f"{sign}{a / 1_000:,.1f}k"
    else:
        s = f"{sign}{a:,.0f}"
    return f"{s}{(' ' + cur) if cur else ''}"


def num(value, pattern: str = "{:,.2f}") -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "&mdash;"
    if isinstance(value, float) and math.isinf(value):
        return "&infin;"
    try:
        return pattern.format(value)
    except (TypeError, ValueError):
        return esc(value)


def sign_class(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return ""
    return "pos" if f > 0 else ("neg" if f < 0 else "")


def _ticks(lo: float, hi: float, count: int = 4):
    """Round gridline values inside [lo, hi].

    Round, because a gridline at 87,613.42 is a number the reader has to parse
    before it can be used as a reference. `nice` steps are 1 / 2 / 2.5 / 5 x a
    power of ten, which is what a person would have chosen.
    """
    if hi <= lo:
        return [lo]
    raw = (hi - lo) / max(1, count)
    mag = 10.0 ** math.floor(math.log10(raw)) if raw > 0 else 1.0
    for mult in (1, 2, 2.5, 5, 10):
        if raw / mag <= mult:
            step = mult * mag
            break
    else:
        step = 10 * mag
    start = math.ceil(lo / step) * step
    out, v = [], start
    while v <= hi + step * 1e-9:
        out.append(v)
        v += step
    return out


# ==========================================================================
# Blocks
# ==========================================================================
def kpi(label: str, value: str, meta: str = "", cls: str = "",
        accent: str = "") -> str:
    """One headline figure.

    `label` and `value` are inserted as written, NOT escaped: every caller
    passes text that already carries HTML entities (`P&amp;L`, `&mdash;`), and
    escaping it a second time is how a card ends up reading `P&AMP;L`.
    """
    m = f'<div class="m">{meta}</div>' if meta else ""
    return (f'<div class="kpi {accent}"><div class="k">{label}</div>'
            f'<div class="v {cls}">{value}</div>{m}</div>')


def kpis(cards: Iterable[str]) -> str:
    return f'<div class="kpis">{"".join(cards)}</div>'


def section(anchor: str, index: int, title: str, note: str,
            body: str) -> str:
    """A numbered section, addressable from the sticky bar."""
    n = f'<span class="n">{index:02d}</span>' if index else ""
    return (f'<section id="{esc(anchor)}"><h2>{n}{esc(title)}</h2>'
            f'<p class="note">{esc(note)}</p>'
            f'<div class="card">{body}</div></section>')


def callout(text: str, tone: str = "") -> str:
    return f'<div class="callout {tone}">{text}</div>'


def chips(values: Iterable) -> str:
    return "".join(f'<span class="chip">{esc(v)}</span>' for v in values)


def hbars(rows: Sequence, cur: str = "", diverging: Optional[bool] = None,
          series: str = "", span: Optional[float] = None,
          fmt=None) -> str:
    """Label / bar / value / detail, one row per category.

    Four flex columns rather than absolutely positioned text: a long bar can
    then never push its own number underneath the detail beside it. The bar
    carries magnitude and the number carries the detail, so no row depends on
    reading a colour.

    `rows` are `(label, value, meta, tip)`.

    `span` fixes the value a full-width bar means. Left to itself each block
    scales to its own largest bar, which is right for one chart and wrong for a
    column of them: two settings chosen 10 and 4 times out of 10 would both
    draw a full bar in their own block. `fmt` renders the value, for the bars
    that are not money.
    """
    rows = [r for r in rows]
    if not rows:
        return '<p class="muted">No data.</p>'
    vals = [float(r[1]) for r in rows]
    if diverging is None:
        diverging = any(v < 0 for v in vals)
    if span is None:
        span = max((abs(v) for v in vals), default=1.0)
    span = float(span) or 1.0
    show = fmt or (lambda v: money(v, cur))
    out = []
    for (label, value, meta, tip), v in zip(rows, vals):
        w = abs(v) / span * (50.0 if diverging else 100.0)
        left = (50.0 if v >= 0 else 50.0 - w) if diverging else 0.0
        colour = (f"var({series})" if series else
                  ("var(--pos-soft)" if v >= 0 else "var(--neg-soft)"))
        zero = ('<div class="hzero" style="left:50%"></div>'
                if diverging else "")
        out.append(
            f'<div class="hrow" data-tip="{esc(tip)}">'
            f'<div class="hlab">{esc(label)}</div>'
            f'<div class="htrack">{zero}<div class="hfill" '
            f'style="left:{left:.2f}%;width:{w:.2f}%;background:{colour}">'
            f'</div></div>'
            f'<div class="hval {sign_class(v)}">{show(v)}</div>'
            f'<div class="hmeta">{meta}</div></div>')
    return f'<div class="hb">{"".join(out)}</div>'


# ==========================================================================
# Charts
# ==========================================================================
#: geometry shared by the two-panel equity figure
_W, _PAD_L, _PAD_R = 1000.0, 88.0, 16.0
_EQ_TOP, _EQ_BOT = 16.0, 224.0
_DD_TOP, _DD_BOT = 256.0, 330.0
_X_LABEL_Y = 352.0


def equity_svg(times: Sequence, eq: Sequence[float], dd: Sequence[float],
               initial: float, cur: str = "") -> str:
    """The balance curve, with the underwater curve beneath it.

    Two stacked panels sharing one x-axis rather than two y-scales on one plot:
    drawdown is a percentage and equity is money, and putting them on a single
    axis is the dual-axis mistake.

    Both panels carry rounded gridlines with labels, which is the difference
    between a curve you can read a number off and a curve that only shows a
    shape. A crosshair follows the pointer and reports the balance and the
    drawdown at that trade, so the detail does not have to be printed on every
    point.
    """
    if len(eq) < 2:
        return '<p class="muted">Not enough trades to draw a curve.</p>'
    n = len(eq)
    lo, hi = min(eq), max(eq)
    if hi == lo:
        lo, hi = lo - 1.0, hi + 1.0
    pad = (hi - lo) * 0.06
    lo, hi = lo - pad, hi + pad
    inner_w = _W - _PAD_L - _PAD_R
    eq_h = _EQ_BOT - _EQ_TOP

    def x(i: int) -> float:
        return _PAD_L + i / (n - 1) * inner_w

    def y(v: float) -> float:
        return _EQ_BOT - (v - lo) / (hi - lo) * eq_h

    worst = min(dd) if dd else 0.0
    dd_lo = min(worst, -1.0)
    dd_h = _DD_BOT - _DD_TOP

    def yd(v: float) -> float:
        return _DD_TOP + (v / dd_lo) * dd_h if dd_lo else _DD_TOP

    line = " ".join(f"{x(i):.2f},{y(v):.2f}" for i, v in enumerate(eq))
    area = (f"{x(0):.2f},{_EQ_BOT:.2f} " + line +
            f" {x(n - 1):.2f},{_EQ_BOT:.2f}")
    dline = " ".join(f"{x(i):.2f},{yd(v):.2f}" for i, v in enumerate(dd))
    darea = (f"{x(0):.2f},{_DD_TOP:.2f} " + dline +
             f" {x(n - 1):.2f},{_DD_TOP:.2f}")

    grid = []
    for v in _ticks(lo, hi, 4):
        gy = y(v)
        grid.append(f'<line class="grid" x1="{_PAD_L}" x2="{_W - _PAD_R}" '
                    f'y1="{gy:.1f}" y2="{gy:.1f}"></line>'
                    f'<text class="val" x="{_PAD_L - 10}" y="{gy + 4:.1f}" '
                    f'text-anchor="end">{money(v, cur)}</text>')
    for v in _ticks(dd_lo, 0.0, 2):
        gy = yd(v)
        grid.append(f'<line class="grid" x1="{_PAD_L}" x2="{_W - _PAD_R}" '
                    f'y1="{gy:.1f}" y2="{gy:.1f}"></line>'
                    f'<text class="val" x="{_PAD_L - 10}" y="{gy + 4:.1f}" '
                    f'text-anchor="end">{v:.1f}%</text>')

    start_y = y(initial)
    marks = []
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        i = int(frac * (n - 1))
        anchor = "start" if frac == 0 else ("end" if frac == 1 else "middle")
        label = times[i].strftime("%Y-%m-%d") if hasattr(times[i], "strftime") \
            else str(times[i])
        marks.append(f'<text x="{x(i):.1f}" y="{_X_LABEL_Y}" '
                     f'text-anchor="{anchor}">{esc(label)}</text>')

    pts = json.dumps([
        [(times[i].strftime("%Y-%m-%d %H:%M")
          if hasattr(times[i], "strftime") else str(times[i])),
         f"Balance {eq[i]:,.0f}{(' ' + cur) if cur else ''}",
         f"Drawdown {dd[i]:.2f}%",
         round(y(eq[i]), 2)]
        for i in range(n)], separators=(",", ":"))

    return f"""
<div class="legend">
  <span><i class="swatch" style="background:var(--s-1)"></i>balance on closed
  trades</span>
  <span><i class="swatch" style="background:var(--neg-soft)"></i>drawdown from
  the running peak</span>
  <span class="muted">hover for the balance at any trade</span>
</div>
<svg class="chart" viewBox="0 0 {_W:.0f} {_X_LABEL_Y + 8:.0f}" role="img"
     data-x0="{_PAD_L}" data-x1="{_W - _PAD_R}"
     data-pts='{pts}'
     aria-label="Out-of-sample balance and drawdown">
  <defs><linearGradient id="eqfill" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0%" stop-color="var(--s-1)" stop-opacity=".24"/>
    <stop offset="100%" stop-color="var(--s-1)" stop-opacity="0"/>
  </linearGradient></defs>
  {''.join(grid)}
  <line class="zero" x1="{_PAD_L}" x2="{_W - _PAD_R}" y1="{start_y:.1f}"
        y2="{start_y:.1f}"></line>
  <text x="{_W - _PAD_R}" y="{start_y - 7:.1f}" text-anchor="end">start
    {money(initial, cur)}</text>
  <polygon points="{area}" fill="url(#eqfill)"></polygon>
  <polyline points="{line}" fill="none" stroke="var(--s-1)" stroke-width="2"
            stroke-linejoin="round" stroke-linecap="round"></polyline>
  <line class="axisline" x1="{_PAD_L}" x2="{_W - _PAD_R}" y1="{_DD_TOP}"
        y2="{_DD_TOP}"></line>
  <polygon points="{darea}" fill="var(--neg-soft)" fill-opacity=".2"></polygon>
  <polyline points="{dline}" fill="none" stroke="var(--neg-soft)"
            stroke-width="1.5" stroke-linejoin="round"></polyline>
  <line class="cross" x1="0" x2="0" y1="{_EQ_TOP}" y2="{_DD_BOT}"></line>
  <circle class="dot" cx="0" cy="0" r="4" fill="var(--s-1)"
          stroke="var(--surface-0)" stroke-width="2"></circle>
  {''.join(marks)}
</svg>"""


def hist_svg(values: Sequence[float], cur: str = "", bins: int = 30) -> str:
    """Net P&L across every combination in the grid.

    The most honest picture an optimisation can show of itself. A grid whose
    mass sits above zero found something the settings only shade; a grid whose
    mass sits below zero found one lucky corner, and the winner is a sample of
    it. Sign is carried by position against the break-even rule as well as by
    colour.
    """
    import numpy as np
    vals = [float(v) for v in values
            if v is not None and not math.isnan(float(v))]
    if len(vals) < 2:
        return '<p class="muted">Not enough combinations to plot.</p>'
    lo, hi = min(vals), max(vals)
    if lo == hi:
        lo, hi = lo - 1.0, hi + 1.0
    counts, edges = np.histogram(vals, bins=bins, range=(lo, hi))
    top = int(counts.max()) or 1

    W, H, PAD_L, PAD_R, PAD_T, PAD_B = 1000.0, 280.0, 64.0, 14.0, 18.0, 46.0
    pw, ph = W - PAD_L - PAD_R, H - PAD_T - PAD_B
    zero_x = PAD_L + (0.0 - lo) / (hi - lo) * pw if lo < 0 < hi else None

    grid = []
    for c in _ticks(0, top, 3):
        gy = PAD_T + ph - c / top * ph
        grid.append(f'<line class="grid" x1="{PAD_L}" x2="{W - PAD_R}" '
                    f'y1="{gy:.1f}" y2="{gy:.1f}"></line>'
                    f'<text class="val" x="{PAD_L - 10}" y="{gy + 4:.1f}" '
                    f'text-anchor="end">{c:,.0f}</text>')

    bars = []
    slot = pw / bins
    for i, count in enumerate(counts):
        if not count:
            continue
        bx = PAD_L + (edges[i] - lo) / (hi - lo) * pw
        bh = count / top * ph
        colour = "var(--neg-soft)" if edges[i + 1] <= 0 else "var(--pos-soft)"
        tip = (f"{count} combination{'s' if count != 1 else ''} between "
               f"{money(edges[i], cur)} and {money(edges[i + 1], cur)}")
        bars.append(
            f'<rect x="{bx:.1f}" y="{PAD_T + ph - bh:.1f}" '
            f'width="{max(1.5, slot - 2):.1f}" height="{bh:.1f}" rx="2" '
            f'fill="{colour}" data-tip="{esc(tip)}"></rect>')

    labels = []
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        v = lo + (hi - lo) * frac
        anchor = "start" if frac == 0 else ("end" if frac == 1 else "middle")
        labels.append(f'<text x="{PAD_L + frac * pw:.1f}" y="{H - 20:.0f}" '
                      f'text-anchor="{anchor}">{money(v, cur)}</text>')

    zero = ""
    if zero_x is not None:
        zero = (f'<line class="zero" x1="{zero_x:.1f}" x2="{zero_x:.1f}" '
                f'y1="{PAD_T}" y2="{PAD_T + ph}"></line>'
                f'<text x="{zero_x:.1f}" y="{PAD_T - 5:.0f}" '
                f'text-anchor="middle">break even</text>')

    return f"""
<svg class="chart" viewBox="0 0 {W:.0f} {H:.0f}" role="img"
     aria-label="Net P&amp;L across every combination in the grid">
  {''.join(grid)}
  {''.join(bars)}
  {zero}
  <line class="axisline" x1="{PAD_L}" x2="{W - PAD_R}"
        y1="{PAD_T + ph:.1f}" y2="{PAD_T + ph:.1f}"></line>
  {''.join(labels)}
  <text x="{PAD_L - 10}" y="{PAD_T - 5:.0f}" text-anchor="end"
        class="val">combinations</text>
  <text x="{W / 2:.0f}" y="{H - 3:.0f}" text-anchor="middle">net P&amp;L of one
    combination over the whole period</text>
</svg>"""


# ==========================================================================
# The page
# ==========================================================================
def filter_box(grid_id: str, placeholder: str = "filter rows…") -> str:
    """The search field a `data-grid` table is wired to."""
    return (f'<div class="tools"><input id="{esc(grid_id)}" type="search" '
            f'placeholder="{esc(placeholder)}" aria-label="Filter rows">'
            f'<span class="muted" id="{esc(grid_id)}-count"></span></div>')


def meta_line(parts: Sequence[str]) -> str:
    """The one-line run summary under the title, dot-separated."""
    kept = [p for p in parts if p]
    return '<span class="dot">&middot;</span>'.join(kept)


def page(*, title: str, heading: str, subtitle: str,
         nav: Sequence, body: str, footer: str = "",
         extra_css: str = "") -> str:
    """The whole document.

    `nav` is `(anchor, label)` pairs; the bar tracks which section is on
    screen. The page is one file with no assets and no network — it is meant
    to be mailed, archived beside the CSVs and opened years later, and a
    stylesheet fetched from somewhere is a report that stops rendering when
    that somewhere goes away.
    """
    tabs = "".join(f'<a href="#{esc(a)}">{esc(l)}</a>' for a, l in nav)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<style>{CSS}{extra_css}</style></head>
<body>
<div id="tip"></div>
<div class="topbar"><div class="in">
  <span class="brand">{heading}</span>
  <nav class="tabs">{tabs}</nav>
  <button class="toggle" id="themeToggle" type="button"
          aria-label="Switch between light and dark">Dark</button>
</div></div>
<div class="wrap">
<header class="doc">
  <h1>{heading}</h1>
  <p class="sub">{subtitle}</p>
</header>
{body}
{f'<p class="foot">{footer}</p>' if footer else ''}
</div>
<script>{JS}</script>
</body></html>"""
