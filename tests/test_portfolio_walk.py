"""Several walk-forwards, joined on one account.

`tests/test_walkforward.py` proves one walk is exact. `tests/test_selection_rules.py`
proves the rule that chooses is the rule you asked for. This file proves the two
claims `tools/walk_optimize_all.py` makes that neither of those can:

  * **the cells are independent.** A cell is one engine on one symbol, and its
    grid must be pinned to that symbol no matter what the plan file says.
    A cell that could still choose `instrument=nq` would be the very mixing the
    tool exists to remove.
  * **the join is one account.** Every cell's trades land on ONE balance in
    closing order — not one balance each, summed. The combined drawdown is
    then a measurement rather than an assumption, and it obeys the arithmetic
    it has to: the worst fall of a sum can never exceed the sum of the worst
    falls.

Run it directly:  python tests/test_portfolio_walk.py
"""
import os
import subprocess
import sys
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
# The REAL module, not the launcher left at tools/walk_optimize_all.py:
# that one exists to keep the old command working and is a script, not
# something to import by name.
sys.path.insert(0, os.path.join(HERE, "tools", "optimizer"))

from orb import portfolioreport                                  # noqa: E402
from orb import walkforward as wf                                # noqa: E402
from orb import wfreport                                         # noqa: E402

PASS, FAIL = [], []
BAL = 100_000.0


def check(what, got, want=True):
    ok = got == want
    (PASS if ok else FAIL).append(what)
    print(f"  {'PASS' if ok else 'FAIL'}  {what}"
          + ("" if ok else f"\n        got {got!r}, wanted {want!r}"))


def trade(day, r, cell="", hours=3):
    when = datetime(2026, 1, 1, 20, 0) + timedelta(days=day)

    class T:
        pass
    t = T()
    t.session_start = when
    t.entry_time = when
    t.exit_time = when + timedelta(hours=hours)
    t.net_profit = t.gross_profit = r * 1000.0
    t.commission = 0.0
    t.r_multiple = float(r)
    t.initial_risk = 1.0
    t.direction = "BUY" if r >= 0 else "SELL"
    t.exit_reason = "tp" if r > 0 else "sl"
    t.breakeven = False
    t.balance_after = 0.0
    t.lots = 1.0
    t.ticket = day
    t.entry_price = t.exit_price = t.sl = t.tp = 1.0
    t.range_high = t.range_low = t.range_mid = 1.0
    t.session_name = cell
    t.trade_no_in_session = 1
    t.instrument = ""
    return t


class FakeResult:
    """A walk's output, with the per-window record the report now renders.

    One step per pair of trades, so the window table has settings to show and
    a fit column to compare against — the point of this file is that those
    reach the page, so a fake without them would test nothing.
    """

    def __init__(self, trades, params=None):
        self.trades = list(trades)
        self.steps = []
        params = params or {"risk_reward": "2.0", "sl_mode": "mid_range"}
        for i, t in enumerate(self.trades, 1):
            w = wf.Window(index=i, fit_start=date(2026, 1, 1),
                          fit_end=date(2026, 2, 1), test_start=date(2026, 2, 1),
                          test_end=date(2026, 2, 15))
            step = wf.Step(window=w)
            step.picks = [f"CAND_{i}"]
            step.params = dict(params)
            step.fit = wf.slice_metrics([t], BAL)
            step.test = wf.slice_metrics([t], BAL)
            step.trades = [t]
            self.steps.append(step)

    @property
    def traded(self):
        return [s for s in self.steps if not s.skipped]


def cell(name, trades, **over):
    d = {"cell": name, "engine": name.split("_")[0],
         "instrument": name.split("_")[-1], "combinations": 4, "windows": 3,
         "select": "avg_r", "min_trades": 5, "top_k": 1, "anchored": False,
         "result": FakeResult(trades), "currency": "USD",
         "oos": (date(2026, 1, 1), date(2026, 3, 1)),
         "metrics": wf.slice_metrics(wf.rebase(trades, BAL), BAL)}
    d.update(over)
    return d


print("\n--- 1. the join is ONE account, in closing order ------------------")
# A loses first, B loses later. On one balance the falls do not coincide.
a = cell("orb_gc", [trade(0, -1.0), trade(1, -1.0), trade(6, 2.0)])
b = cell("orb_nq", [trade(2, 2.0), trade(7, -1.0), trade(8, -1.0)])
import walk_optimize_all as wall                                 # noqa: E402

merged, metrics = wall.combine([a, b], BAL)
check("every trade from every cell is in the merged record",
      len(merged), 6)
check("and they are in closing order",
      [t.exit_time for t in merged] == sorted(t.exit_time for t in merged))
check("each keeps the cell it came from",
      sorted({t.session_name for t in merged}), ["orb_gc", "orb_nq"])
check("the merged account starts once, not once per cell",
      round(metrics["final_balance"] - BAL, 6),
      round(sum(t.net_profit for t in merged), 6))
check("tagging does not mutate the cell's own trades",
      a["result"].trades[0].session_name, "")

print("\n--- 2. the combined drawdown is measured, not assumed -------------")
apart = sum(float(c["metrics"]["max_dd_money"]) for c in (a, b))
together = float(metrics["max_dd_money"])
check("the worst fall of a sum cannot exceed the sum of the worst falls",
      together <= apart + 1e-6)
check("and here it is strictly shallower, because they fell at "
      "different times", together < apart)

# Cells that lose on the SAME days have nothing to diversify.
c1 = cell("orb_gc", [trade(0, -1.0), trade(1, -1.0), trade(6, 2.0)])
c2 = cell("orb_nq", [trade(0, -1.0), trade(1, -1.0), trade(6, 2.0)])
_m, together2 = wall.combine([c1, c2], BAL)
apart2 = sum(float(c["metrics"]["max_dd_money"]) for c in (c1, c2))
check("cells that bottom together show no benefit at all",
      round(float(together2["max_dd_money"]), 6), round(apart2, 6))

print("\n--- 3. overlap is counted from the real open/close events ---------")
none = portfolioreport._overlap(
    [trade(0, 1.0, hours=1), trade(5, 1.0, hours=1)])
check("trades that never coincide peak at one open", none["max"], 1)
both = portfolioreport._overlap(
    [trade(0, 1.0, hours=48), trade(1, 1.0, hours=1)])
check("a trade opening inside another peaks at two", both["max"], 2)
check("an empty account has no overlap",
      portfolioreport._overlap([])["max"], 0)

print("\n--- 4. the merged trade frame names its cells ---------------------")
frame = wfreport.trades_frame(merged, BAL)
check("there is a cell column", "cell" in frame.columns)
check("it is filled in", frame["cell"].isin(["orb_gc", "orb_nq"]).all(), True)
check("the balance runs across the whole merged record, not per cell",
      round(float(frame["balance_after"].iloc[-1]), 6),
      round(BAL + sum(t.net_profit for t in merged), 6))

print("\n--- 5. the page renders, and leads with apart vs together ---------")
page = portfolioreport.build_html(
    cells=[a, b], merged=merged, metrics=metrics, initial_balance=BAL,
    currency="USD", out_root="backtest/x")
for want in ("Apart", "Together", "Cell by cell", "orb_gc", "orb_nq",
             "combined out-of-sample curve",
             "Window by window, cell by cell",
             "IN THE FIT WINDOW", "OUT OF SAMPLE"):
    check(f"the page says {want!r}", want in page, True)
check("the settings each window chose are on the page",
      "risk_reward" in page and "mid_range" in page, True)
check("and so is the fit-window performance that chose them",
      page.count("R/trade") >= 2, True)
check("it is one self-contained file",
      __import__("re").findall(r'(?:src|href)="(?!#)([^"]+)"', page), [])
check("no NaN reaches a cell",
      len(__import__("re").findall(r">\s*(?:nan|None|NaN)\s*<", page)), 0)

print("\n--- 6. a cell is pinned to its own symbol ------------------------")
proc = subprocess.run(
    [sys.executable, os.path.join(HERE, "tools", "optimizer", "walk_optimize_all.py"),
     "--engine", "orb", "-i", "gc,nq", "--dry-run"],
    capture_output=True, text=True, cwd=HERE, timeout=600)
check("the dry run succeeds", proc.returncode, 0)
check("gold is its own cell", "orb_gc" in proc.stdout, True)
check("the Nasdaq is a DIFFERENT cell", "orb_nq" in proc.stdout, True)
check("and the page says so out loud",
      "its OWN history only" in proc.stdout, True)

bad = subprocess.run(
    [sys.executable, os.path.join(HERE, "tools", "optimizer", "walk_optimize_all.py"),
     "--engine", "orb,nonsuch", "-i", "gc", "--dry-run"],
    capture_output=True, text=True, cwd=HERE, timeout=600)
check("an unknown engine is refused", bad.returncode != 0)
check("and named", "nonsuch" in bad.stderr, True)

print("\n" + "=" * 62)
print(f"  {len(PASS)} passed, {len(FAIL)} failed")
print("=" * 62)
sys.exit(1 if FAIL else 0)
