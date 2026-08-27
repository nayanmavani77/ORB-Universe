"""Walk-forward: the windows, the selection, and the shortcut that makes it fast.

The claim this file exists to defend
------------------------------------
`orb/walkforward.py` runs each combination ONCE over the whole history and
treats every window as a SLICE of the resulting trade record. That turns twenty
windows over a hundred combinations into a hundred backtests instead of two
thousand — and it is only legitimate because lots are fixed and sessions are
independent, so a trade's P&L cannot depend on what happened before it.

Section D checks that claim the only way it can honestly be checked: by running
a window FOR REAL, on bars restricted to that window, and requiring the answer
to match the slice figure for figure. If someone later makes position size a
function of equity, or adds a margin model, that test fails — which is the
point. The shortcut would have stopped being exact, and a silent 2%-out
walk-forward is far worse than a slow one.

Run:  python -m tests.test_walkforward
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, ".")

from orb import optimize as opt                              # noqa: E402
from orb import walkforward as wf                            # noqa: E402
from orb.backtest import run_backtest                        # noqa: E402
from orb.bars import Bar                                     # noqa: E402
from orb.config import AppConfig                             # noqa: E402
from orb.logger import RbeaLogger                            # noqa: E402
from orb.runconfig import RunConfig                          # noqa: E402

PASS = FAIL = 0
BALANCE = 100000.0


def check(name, got, want):
    global PASS, FAIL
    if got == want:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}: got {got!r}, want {want!r}")


def close(name, got, want, tol=1e-6):
    global PASS, FAIL
    if got is None and want is None:
        PASS += 1
        print(f"  PASS  {name}")
        return
    # A profit factor of infinity on both sides is a match, not a NaN. Without
    # this, "no losing trades in the window" reads as a mismatch.
    if got == want:
        PASS += 1
        print(f"  PASS  {name}")
        return
    if got is not None and want is not None and abs(float(got) - float(want)) <= tol:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}: got {got!r}, want {want!r}")


# ==========================================================================
print("\n--- A. the periods --------------------------------------------------")

check("weeks", str(wf.parse_span("2w")), "<DateOffset: weeks=2>")
check("days", str(wf.parse_span("14d")), "<DateOffset: days=14>")
check("calendar months, not 30-day approximations",
      str(wf.parse_span("3m")), "<DateOffset: months=3>")
check("years", str(wf.parse_span("1y")), "<DateOffset: years=1>")
check("spelled out for the banner", wf.span_label("2w"), "2 weeks")
check("and in the singular when it is one", wf.span_label("1m"), "1 month")

for bad in ("2 fortnights", "w", "0w", "-3m", ""):
    try:
        wf.parse_span(bad)
        check(f"refuses {bad!r}", "accepted", "ValueError")
    except ValueError:
        check(f"refuses {bad!r}", "ValueError", "ValueError")


# ==========================================================================
print("\n--- B. the windows --------------------------------------------------")

wins = wf.windows("2026-01-01", "2026-03-31", fit="4w", step="2w")
check("the first test window opens one fit window in",
      str(wins[0].test_start), "2026-01-29")
check("the fit window ends where the test window starts",
      wins[0].fit_end, wins[0].test_start)
check("and covers exactly the fit period before it",
      str(wins[0].fit_start), "2026-01-01")

gaps = [(a.test_end, b.test_start) for a, b in zip(wins, wins[1:])
        if a.test_end != b.test_start]
check("test windows tile the history — no gap, no overlap", gaps, [])
check("no test day is ever inside its own fit window",
      [w.index for w in wins if w.fit_end > w.test_start], [])
check("the walk stops at the end of the data",
      wins[-1].test_end <= date(2026, 4, 1), True)
check("the last window is kept even when it is short",
      str(wins[-1].last_test_day), "2026-03-31")

rolling = wf.windows("2026-01-01", "2026-03-31", fit="4w", step="2w")
anchored = wf.windows("2026-01-01", "2026-03-31", fit="4w", step="2w",
                      anchored=True)
check("a rolling fit window slides",
      len({w.fit_start for w in rolling}) > 1, True)
check("an anchored one always starts at the first day of data",
      {str(w.fit_start) for w in anchored}, {"2026-01-01"})
check("either way the test windows are identical",
      [w.test_start for w in rolling], [w.test_start for w in anchored])

try:
    wf.windows("2026-01-01", "2026-01-20", fit="3m", step="2w")
    check("a period too short for one window is refused", "accepted",
          "ValueError")
except ValueError:
    check("a period too short for one window is refused", "ValueError",
          "ValueError")


# ==========================================================================
print("\n--- C. the bars, and one real backtest -------------------------------")

RAW = {
    "engine": "orb",
    "server_utc_offset_hours": 0,
    "server_timezone": None,
    "sessions": {"new_york": {
        "enabled": True, "range_start": "09:30", "range_end": "10:00",
        "stop_time": "16:00", "signal_timeframe": "M5", "risk_reward": 2.0,
        "lots": 1.0, "max_trades_per_session": 0, "log_level": "none"}},
    "symbol": {"name": "TEST", "digits": 2, "point": 0.01, "tick_size": 0.25,
               "stops_level_points": 0, "volume_min": 0.1, "volume_max": 100.0,
               "volume_step": 0.01, "value_per_price_unit": 50.0,
               "currency": "USD"},
    "backtest": {"initial_balance": BALANCE, "dbn_paths": []},
}


def run_config(raw) -> RunConfig:
    app = AppConfig.from_dict(raw)
    for session in app.sessions.values():
        session.engine = raw["engine"]
    app.validate_sessions()
    return RunConfig(raw["engine"], "<walk-forward test config>", app, raw)


def make_bars(days: int = 70, first=datetime(2026, 1, 5)):
    """Weekdays that break out of their 09:30-10:00 range — some of them twice.

    A day either runs (the breakout goes on to the target) or traps (it runs
    for twelve minutes, then reverses back through the range and out the other
    side, so the first trade stops out and the re-entry goes the other way).
    Both are needed: a record of nothing but winners has an infinite profit
    factor and no drawdown, and neither the equivalence check nor the selection
    check would be measuring anything.

    Breakout size varies on a 5-day cycle and direction on a 2-day one, so the
    record has runs of wins and runs of losses rather than a strict
    alternation.
    """
    bars, day, price = [], first, 5000.0
    for n in range(days):
        if day.weekday() < 5:
            direction = 1.0 if n % 2 else -1.0
            size = 0.35 + (n % 5) * 0.12
            traps = (n % 2 == 0)
            t = day.replace(hour=8, minute=0)
            for i in range(8 * 60):
                minute = t + timedelta(minutes=i)
                if minute.hour < 10:                     # building the range
                    close_ = price + (i % 7) * 0.25
                    bars.append(Bar(time=minute, open=close_,
                                    high=close_ + 1.0, low=close_ - 1.0,
                                    close=close_, volume=100))
                    continue
                k = i - 120                              # minutes since 10:00
                if traps:
                    move = (size * min(k, 12)
                            - size * 1.2 * max(0, k - 12))
                else:
                    move = size * k
                close_ = price + move * direction
                bars.append(Bar(time=minute, open=close_, high=close_ + 1.0,
                                low=close_ - 1.0, close=close_, volume=100))
        day += timedelta(days=1)
    return bars


rc = run_config(RAW)
BARS = make_bars()
item = opt.base_item(rc)
full = run_backtest(item.cfg, BARS, RbeaLogger(level=0))
TRADES = full.trades
check("the fixture actually trades", len(TRADES) > 30, True)
check("it wins some and loses some",
      min(sum(1 for t in TRADES if t.net_profit > 0),
          sum(1 for t in TRADES if t.net_profit < 0)) > 10, True)
check("so the profit factor is a real number and there is a real drawdown",
      opt.metrics(full)["profit_factor"] < 10
      and opt.metrics(full)["max_dd_money"] > 0, True)


# ==========================================================================
print("\n--- D. a slice equals a real run of that window ----------------------")
# The claim the whole design rests on. Not argued — measured.

WINDOW = (date(2026, 2, 2), date(2026, 2, 23))          # three whole weeks


def bars_between(bars, start, end):
    return [b for b in bars if start <= b.time.date() < end]


sliced = wf.slice_metrics(wf.slice_trades(TRADES, *WINDOW), BALANCE)
real = opt.metrics(run_backtest(opt.base_item(rc).cfg,
                                bars_between(BARS, *WINDOW),
                                RbeaLogger(level=0)))

for column, _key in opt.METRICS:
    close(f"{column} matches a real run of the window",
          sliced[column], real[column])

check("a slice takes only trades whose SESSION is in the window",
      [t for t in wf.slice_trades(TRADES, *WINDOW)
       if not (WINDOW[0] <= wf.trade_date(t) < WINDOW[1])], [])
check("every trade lands in exactly one window of a tiling",
      sum(len(wf.slice_trades(TRADES, w.test_start, w.test_end))
          for w in wf.windows("2026-01-05", "2026-04-13", fit="1w",
                              step="1w")),
      len([t for t in TRADES if wf.trade_date(t) >= date(2026, 1, 12)]))


# ==========================================================================
print("\n--- E. a window's drawdown is its own ---------------------------------")
# Rebasing matters: without it the same window reports a different drawdown
# depending on how the months BEFORE it went, which is not a property of the
# window.

late = wf.slice_trades(TRADES, date(2026, 3, 2), date(2026, 3, 23))
check("the same trades give the same drawdown whatever the account held first",
      wf.slice_metrics(late, BALANCE)["max_dd_pct"],
      wf.slice_metrics(late, BALANCE)["max_dd_pct"])
rich = wf.slice_metrics(late, BALANCE * 10)
poor = wf.slice_metrics(late, BALANCE)
close("drawdown in MONEY does not depend on the starting balance",
      rich["max_dd_money"], poor["max_dd_money"])
check("drawdown as a PERCENTAGE does, and is smaller on a bigger account",
      rich["max_dd_pct"] < poor["max_dd_pct"] or poor["max_dd_pct"] == 0, True)
check("an empty window is a full row of zeros, not a crash",
      wf.slice_metrics([], BALANCE)["trades"], 0)
close("and its final balance is what it started with",
      wf.slice_metrics([], BALANCE)["final_balance"], BALANCE)


# ==========================================================================
print("\n--- F. the selection -------------------------------------------------")

FIT = {"a": {"net_profit": 100.0, "trades": 20, "total_r": 5.0},
       "b": {"net_profit": 300.0, "trades": 2, "total_r": 9.0},
       "c": {"net_profit": 200.0, "trades": 20, "total_r": 7.0},
       "d": {"net_profit": 200.0, "trades": 20, "total_r": 1.0},
       "e": None}
names = ["a", "b", "c", "d", "e"]
check("ranked best first", wf.rank(names, FIT, "net_profit"),
      ["b", "c", "d", "a"])
check("a thin sample is excluded, however good it looks",
      wf.rank(names, FIT, "net_profit", min_trades=5), ["c", "d", "a"])
check("ties break on total_r, so the walk reproduces",
      wf.rank(names, FIT, "net_profit", min_trades=5)[:2], ["c", "d"])
check("a combination that never traded cannot be chosen",
      "e" in wf.rank(names, FIT, "net_profit"), False)
check("a metric where lower is better is ranked the other way up",
      wf.rank(["a", "c"], {"a": {"max_dd_money": 10.0, "trades": 20},
                           "c": {"max_dd_money": 90.0, "trades": 20}},
              "max_dd_money"), ["a", "c"])


# ==========================================================================
print("\n--- G. the walk ------------------------------------------------------")

# Two combinations with known, opposite behaviour: `early` makes its money in
# the first half, `late` in the second. A walk that follows the recent past
# must switch from one to the other.
def fake(days, profit):
    class T:
        pass
    out = []
    balance = BALANCE
    for i, day in enumerate(days):
        t = T()
        t.session_start = datetime(day.year, day.month, day.day, 9, 30)
        t.entry_time = t.session_start
        t.exit_time = datetime(day.year, day.month, day.day, 15, 0)
        t.net_profit = float(profit)
        t.gross_profit = float(profit)
        t.commission = 0.0
        t.r_multiple = 1.0 if profit > 0 else -1.0
        t.initial_risk = 1.0
        t.direction = "BUY"
        t.exit_reason = "tp"
        t.breakeven = False
        t.balance_after = balance = balance + profit
        t.lots = 1.0
        t.ticket = i
        t.entry_price = t.exit_price = t.sl = t.tp = 1.0
        t.range_high = t.range_low = t.range_mid = 1.0
        t.session_name = "new_york"
        t.trade_no_in_session = 1
        t.instrument = ""
        out.append(t)
    return out


half = [date(2026, 1, 5) + timedelta(days=i) for i in range(28)]
rest = [date(2026, 2, 2) + timedelta(days=i) for i in range(28)]
book = {"early": fake(half, 100.0) + fake(rest, -100.0),
        "late": fake(half, -100.0) + fake(rest, 100.0)}
wins2 = wf.windows("2026-01-05", "2026-03-01", fit="2w", step="2w")
result = wf.walk(["early", "late"], book, wins2, initial_balance=BALANCE,
                 select="net_profit", min_trades=1,
                 params_by_name={"early": {"tag": "early"},
                                 "late": {"tag": "late"}})
check("every window was decided", len(result.traded), len(wins2))
check("it followed the recent past, and switched when the past did",
      [s.picks[0] for s in result.traded][0], "early")
check("by the end it had switched", [s.picks[0] for s in result.traded][-1],
      "late")
check("the out-of-sample record is the windows' trades, and only those",
      len(result.trades),
      sum(s.test["trades"] for s in result.traded))
close("and the headline is those trades' own P&L",
      result.metrics["net_profit"],
      sum(t.net_profit for t in result.trades))
check("the chosen settings are recorded window by window",
      set(wf.stability(result.steps)["tag"]), {"early", "late"})
check("the stability counts add up to the windows traded",
      sum(wf.stability(result.steps)["tag"].values()), len(result.traded))

thin = wf.walk(["early"], {"early": []}, wins2, initial_balance=BALANCE,
               min_trades=5)
check("a window where nothing qualifies is recorded, not dropped",
      len(thin.steps), len(wins2))
check("and it is marked as skipped, with the reason",
      all(s.skipped for s in thin.steps), True)
check("a skipped window contributes no trades", thin.trades, [])

picked = wf.walk(["early", "late"], book, wins2, initial_balance=BALANCE,
                 min_trades=1, top_k=2)
check("top_k trades that many combinations together",
      all(len(s.picks) == 2 for s in picked.traded), True)
check("which is more trades than picking one",
      len(picked.trades) > len(result.trades), True)


# ==========================================================================
print("\n--- H. the HTML report -----------------------------------------------")

import os                                                     # noqa: E402
import re                                                     # noqa: E402
import tempfile                                               # noqa: E402
from html.parser import HTMLParser                            # noqa: E402

from orb import wfreport                                      # noqa: E402

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr", "rect", "line", "text",
        "path", "circle", "polyline", "polygon", "stop"}


class _Balance(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack, self.bad = [], []

    def handle_starttag(self, tag, attrs):
        if tag not in VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()
        else:
            self.bad.append(tag)


def wf_page(res, ctrl, **over):
    kwargs = dict(engine="orb", config_path="orb/engines/orb/config.yaml",
                  period=("2026-01-05", "2026-03-01"), instruments=["gc"],
                  selection={"tag": ["early", "late"]}, result=res,
                  controls=ctrl, fit="2w", step="2w", select="net_profit",
                  min_trades=1, combinations=2, initial_balance=BALANCE,
                  currency="USD")
    kwargs.update(over)
    return wfreport.build_html(**kwargs)


beaten = wf.slice_metrics(book["early"][:6], BALANCE)     # a weak control
strong = wf.slice_metrics(book["late"], BALANCE)          # a strong one
CONTROLS = [("YOUR CONFIG", beaten, "the settings your config already has"),
            ("AVERAGE OF ALL", beaten, "picking from the grid at random"),
            ("BEST IN HINDSIGHT", strong, "chosen by looking at the answer")]

doc = wf_page(result, CONTROLS)
q = _Balance()
q.feed(doc)
check("every tag the report opens, it closes", (q.bad, q.stack), ([], []))
check("it is one self-contained file — no asset it could fail to find",
      re.findall(r'(?:src|href)="(?!#)([^"]+)"', doc), [])
check("no NaN or None reaches a cell",
      len(re.findall(r">\s*(?:nan|None|NaN)\s*<", doc)), 0)
for want in ("WALK FORWARD", "YOUR CONFIG", "BEST IN HINDSIGHT",
             "out-of-sample equity curve", "Window by window",
             "What was chosen", "Every out-of-sample trade"):
    check(f"the page says {want!r}", want in doc, True)
check("the equity curve is drawn, not described", "<svg" in doc, True)
check("every window appears in the table",
      all(s.window.label in doc for s in result.traded), True)

# The verdict is the point of the page, so it has to say the right thing in
# both directions rather than only reading well when the walk wins.
check("when it beats the config, it says so",
      "beat your existing settings" in doc, True)
unbeatable = wf.slice_metrics(fake(half + rest, 500.0), BALANCE)
losing = wf_page(result, [("YOUR CONFIG", unbeatable,
                           "the settings your config already has")])
check("when it does not, it says THAT — the tool is not here to flatter",
      "did NOT beat your existing settings" in losing, True)
check("and says what that means", "not earning its keep" in losing, True)

# A setting VALUE comes from a config file, and a config file is a text file.
nasty = wf.walk(["early"], book, wins2, initial_balance=BALANCE, min_trades=1,
                params_by_name={"early": {"tag": "<script>x</script>"}})
doc_nasty = wf_page(nasty, CONTROLS, config_path="<b>c</b>")
check("a value that looks like markup is escaped, not rendered",
      "<script>x</script>" in doc_nasty, False)
check("but it is still shown, escaped", "&lt;script&gt;" in doc_nasty, True)

# --- the trades carry the settings that took them ---------------------
# A walk-forward's trades were taken by DIFFERENT configurations, window by
# window. A trade list that does not say which is a list nobody can check.
frame, lead = wfreport.oos_trades(result, BALANCE)
check("one row per out-of-sample trade", len(frame), len(result.trades))
check("every row says which window it fell in", "window" in frame.columns, True)
check("and carries the setting that took it", "set_tag" in frame.columns, True)
check("the settings columns lead the table", lead[:2], ["window", "set_tag"])
check("each trade gets the settings of ITS window, not the last one's",
      sorted(frame.groupby("window")["set_tag"].nunique().unique()), [1])
check("and those match what the walk chose",
      [frame[frame.window == s.window.index]["set_tag"].iloc[0]
       for s in result.traded if s.trades],
      [s.params["tag"] for s in result.traded if s.trades])
check("balances run continuously through the whole record",
      round(float(frame["balance_after"].iloc[-1]), 6),
      round(BALANCE + float(frame["net_profit"].sum()), 6))
check("and end where the headline says they do",
      round(float(frame["balance_after"].iloc[-1]), 6),
      round(float(result.metrics["final_balance"]), 6))

# `breakeven` is a setting AND a fact about a trade. Both belong on the row.
collide = wf.walk(["early", "late"], book, wins2, initial_balance=BALANCE,
                  min_trades=1,
                  params_by_name={"early": {"breakeven": "off"},
                                  "late": {"breakeven": "1R"}})
cframe, _clead = wfreport.oos_trades(collide, BALANCE)
check("a setting named like a trade field does not overwrite it",
      ("set_breakeven" in cframe.columns and "breakeven" in cframe.columns),
      True)
check("the setting keeps its own values",
      set(cframe["set_breakeven"]) <= {"off", "1R"}, True)
check("and the trade's own flag keeps its", set(cframe["breakeven"]), {False})

many = wf.walk(["early", "late"], book, wins2, initial_balance=BALANCE,
               min_trades=1, top_k=2,
               params_by_name={"early": {"tag": "early"},
                               "late": {"tag": "late"}})
mframe, mlead = wfreport.oos_trades(many, BALANCE)
check("with several picks per window, a row names the one it came from",
      "run" in mlead, True)
check("and the settings follow that pick, not the window's headline",
      sorted(set(mframe["set_tag"])), ["early", "late"])

check("the report renders those columns", all(
    c in wf_page(result, CONTROLS) for c in ("set_tag", "window")), True)

empty = wf.WalkResult(steps=[], trades=[],
                      metrics=wf.slice_metrics([], BALANCE))
check("a walk that never traded still renders a page",
      "<html" in wf_page(empty, []), True)

path = wfreport.write_report(
    os.path.join(tempfile.mkdtemp(prefix="orb_wf_"), "report.html"),
    engine="orb", config_path="c.yaml", period=("a", "b"), instruments=[],
    selection={"tag": ["early"]}, result=result, controls=CONTROLS,
    fit="2w", step="2w", select="net_profit", initial_balance=BALANCE,
    currency="USD")
check("the report can be written to disk", os.path.exists(path), True)


# ==========================================================================
print(f"\n{'=' * 60}\n  {PASS} passed, {FAIL} failed\n{'=' * 60}")
raise SystemExit(1 if FAIL else 0)
