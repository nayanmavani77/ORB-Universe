"""The walk-forward's SELECTION RULES — what `--select` and `--top-k` do.

`tests/test_walkforward.py` proves the walk is exact: that a window's result is
the result a window-restricted re-run would have produced. This file proves the
other half — that the rule which CHOOSES the settings is the rule you asked
for, and that asking for one that does not exist is refused rather than
silently ignored.

That refusal matters more than it looks. `rank()` reads its metric with
`row.get(by)`, so an unknown name is `None` for every combination, sorts as
`-inf` for every combination, and the walk quietly degrades into the
alphabetical tie-break — a wrong answer that looks exactly like a right one.

Run it directly:  python tests/test_selection_rules.py
"""
import os
import subprocess
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from orb import optimize as opt                                  # noqa: E402
from orb import walkforward as wf                                # noqa: E402

PASS, FAIL = [], []


def check(what, got, want=True):
    ok = got == want
    (PASS if ok else FAIL).append(what)
    print(f"  {'PASS' if ok else 'FAIL'}  {what}"
          + ("" if ok else f"\n        got {got!r}, wanted {want!r}"))


def near(what, got, want, tol=1e-6):
    ok = abs(float(got) - float(want)) <= tol
    (PASS if ok else FAIL).append(what)
    print(f"  {'PASS' if ok else 'FAIL'}  {what}"
          + ("" if ok else f"\n        got {got!r}, wanted {want!r}"))


# ==========================================================================
#: Every field `orb.report.trades_dataframe` reads. Duck-typed rather than a
#: real `ClosedTrade` for the same reason `tests/test_walkforward.py` does it:
#: this file is about the RANKING, and a trade here only has to be sliceable
#: and carry an R multiple.
def trade(day: int, r: float, money: float = None):
    when = datetime(2026, 1, 1, 20, 0) + timedelta(days=day)

    class T:
        pass
    t = T()
    t.session_start = when
    t.entry_time = when
    t.exit_time = when + timedelta(hours=3)
    t.net_profit = t.gross_profit = (r * 1000.0 if money is None else money)
    t.commission = 0.0
    t.r_multiple = float(r)
    t.initial_risk = 1.0
    t.direction = "BUY"
    t.exit_reason = "tp" if r > 0 else "sl"
    t.breakeven = False
    t.balance_after = 0.0
    t.lots = 1.0
    t.ticket = day
    t.entry_price = t.exit_price = t.sl = t.tp = 1.0
    t.range_high = t.range_low = t.range_mid = 1.0
    t.session_name = "asia"
    t.trade_no_in_session = 1
    t.instrument = ""
    return t


DAY0 = date(2026, 1, 1)


print("\n--- 1. t_stat: the arithmetic -------------------------------------")
# mean 0.5, population sd 0.5, n 4  ->  0.5 / 0.5 * 2 = 2.0
even = [trade(i, r) for i, r in enumerate([0.0, 1.0, 0.0, 1.0])]
near("t = mean / sd * sqrt(n)", wf.t_stat(even), 2.0)
check("a slice too thin to have a spread cannot win",
      wf.t_stat([trade(0, 5.0), trade(1, 5.0)]) == float("-inf"))
check("nor can an empty one", wf.t_stat([]) == float("-inf"))
check("a losing edge scores below zero", wf.t_stat(
    [trade(i, r) for i, r in enumerate([-1.0, 0.0, -1.0, 0.0])]) < 0)

print("\n--- 2. t_stat rewards EVIDENCE, avg_r does not --------------------")
# A: 4 trades averaging +0.50 R.  B: 40 trades averaging +0.20 R.
few = [trade(i, r) for i, r in enumerate([2.0, -1.0, 2.0, -1.0])]
# 26 wins, 14 losses -> mean +0.30 R on 40 trades, against +0.50 R on 4
many = [trade(i, 1.0 if i % 20 < 13 else -1.0) for i in range(40)]
a_avg = sum(t.r_multiple for t in few) / len(few)
b_avg = sum(t.r_multiple for t in many) / len(many)
check("the thin one has the bigger average R", a_avg > b_avg)
check("but the fat one has the bigger t-stat",
      wf.t_stat(many) > wf.t_stat(few))

print("\n--- 3. fit_row carries t_stat; a metrics row does not -------------")
row = wf.fit_row(even, 100_000.0)
check("fit_row adds t_stat", "t_stat" in row)
near("and it is the same number", row["t_stat"], 2.0)
check("slice_metrics is left alone",
      "t_stat" not in wf.slice_metrics(even, 100_000.0))
check("t_stat is rankable", "t_stat" in opt.HIGHER_IS_BETTER)
check("and bigger is better",
      wf.rank(["a", "b"], {"a": {"t_stat": 1.0, "total_r": 0.0},
                           "b": {"t_stat": 9.0, "total_r": 0.0}},
              "t_stat"), ["b", "a"])

print("\n--- 4. the rule actually changes the pick -------------------------")
# One book, three answers. THIN wins on avg_r because its four trades happened
# to average more; FAT wins on t_stat because forty trades is evidence and
# four is an anecdote; FAT wins on net_profit because it took more trades.
# Ranked on the whole book, so nothing here depends on where a window falls.
book = {"THIN": few, "FAT": many}
rows = {n: wf.fit_row(t, 100_000.0) for n, t in book.items()}
near("the thin one really does have the bigger average R",
     rows["THIN"]["avg_r"] - rows["FAT"]["avg_r"] > 0, True, tol=0)
check("avg_r picks the thin, lucky one",
      wf.rank(list(book), rows, "avg_r")[0], "THIN")
check("t_stat picks the one with the evidence",
      wf.rank(list(book), rows, "t_stat")[0], "FAT")
check("net_profit picks whoever made the most money",
      wf.rank(list(book), rows, "net_profit")[0], "FAT")

print("\n--- 5. min_trades is a gate, not a tie-break ----------------------")
check("a combination under the gate is not ranked last, it is not ranked",
      wf.rank(list(book), rows, "avg_r", min_trades=10), ["FAT"])
check("and with nothing eligible the list is empty, so the walk can say so",
      wf.rank(list(book), rows, "avg_r", min_trades=10_000), [])

print("\n--- 6. top_k trades K combinations, not one -----------------------")
# Both books trade every day, so a second pick really does add trades. With
# one of them idle in the test window, top_k=2 would look identical to
# top_k=1 and the check would pass for the wrong reason.
dense = {"GOOD": [trade(i, 1.0 if i % 3 else -1.0) for i in range(90)],
         "POOR": [trade(i, 1.0 if i % 2 else -1.0) for i in range(90)]}
wins = wf.windows(DAY0, DAY0 + timedelta(days=90), fit="1m", step="1m")
res1 = wf.walk(list(dense), dense, wins, initial_balance=100_000.0,
               select="avg_r", top_k=1)
res2 = wf.walk(list(dense), dense, wins, initial_balance=100_000.0,
               select="avg_r", top_k=2)
check("top_k=1 picks one", all(len(s.picks) == 1 for s in res1.traded))
check("top_k=2 picks two", all(len(s.picks) == 2 for s in res2.traded))
check("and trades more because of it",
      res2.metrics["trades"] > res1.metrics["trades"])
check("every trade of the one-pick walk is in the two-pick walk",
      set(id(t) for t in res1.trades) <= set(id(t) for t in res2.trades))
check("the one pick is the better book", all(s.picks[0] == "GOOD"
                                             for s in res1.traded))

print("\n--- 7. an unknown rule is refused, not ignored --------------------")
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
proc = subprocess.run(
    [sys.executable, os.path.join(root, "tools", "walk_optimize.py"),
     "--engine", "orb", "--select", "profit", "--dry-run"],
    capture_output=True, text=True, cwd=root, timeout=300)
check("it does not run", proc.returncode != 0)
check("it names the offending value", "'profit'" in proc.stderr)
check("and lists what it would have accepted", "t_stat" in proc.stderr)

good = subprocess.run(
    [sys.executable, os.path.join(root, "tools", "walk_optimize.py"),
     "--engine", "orb", "--select", "t_stat", "--dry-run"],
    capture_output=True, text=True, cwd=root, timeout=300)
check("a real rule is accepted", good.returncode, 0)
check("and the plan says which one it is",
      "highest t_stat" in good.stdout)

print("\n" + "=" * 62)
print(f"  {len(PASS)} passed, {len(FAIL)} failed")
print("=" * 62)
sys.exit(1 if FAIL else 0)
