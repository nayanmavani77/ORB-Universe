"""The optimizer: what it offers, what it changes, and what it leaves alone.

Four claims are worth enforcing, because each of them silently produces
plausible-looking results when it breaks:

  A. every axis in the catalogue actually changes the setting it names — the
     `tests/test_cli.py` argument, applied to the optimizer: an axis that is
     accepted and then ignored runs the same backtest N times and reports it as
     N different configurations;
  B. a setting that was NOT selected keeps the value the config file gives it.
     This is the whole promise of the tool: "optimise risk:reward, leave the
     rest alone";
  C. the grid is the full cartesian product, with one run name per point;
  D. `build_items` is deterministic. The parallel run sends a worker an INDEX,
     and the worker rebuilds the grid from the same selection — if the two
     lists ever disagreed, every result would be attributed to the wrong
     configuration.

Run:  python -m tests.test_optimize
"""
from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta

sys.path.insert(0, ".")

import pandas as pd                                          # noqa: E402

from orb import optimize as opt                              # noqa: E402
from orb.backtest import run_backtest                        # noqa: E402
from orb.bars import Bar                                     # noqa: E402
from orb.config import AppConfig                             # noqa: E402
from orb.logger import RbeaLogger                            # noqa: E402
from orb.markets import open_time, window_minutes            # noqa: E402
from orb.runconfig import RunConfig                          # noqa: E402

PASS = FAIL = 0


def check(name, got, want):
    global PASS, FAIL
    if got == want:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}: got {got!r}, want {want!r}")


def check_true(name, got):
    check(name, bool(got), True)


def plan_error(rc_, axes, where):
    """The message `parse_selection` raises, so a test can look inside it."""
    try:
        opt.parse_selection(rc_, axes, where=where)
    except ValueError as exc:
        return str(exc)
    return ""


# --------------------------------------------------------------------------
RAW = {
    "engine": "orb",
    "server_utc_offset_hours": 0,
    "server_timezone": None,
    "sessions": {
        "new_york": {"enabled": True, "range_start": "09:30",
                     "range_end": "10:00", "stop_time": "16:55",
                     "signal_timeframe": "M5", "risk_reward": 2.0,
                     "lots": 1.0, "max_trades_per_session": 0,
                     "log_level": "none"},
    },
    "symbol": {"name": "TEST", "digits": 2, "point": 0.01, "tick_size": 0.25,
               "stops_level_points": 0, "volume_min": 0.1, "volume_max": 100.0,
               "volume_step": 0.01, "value_per_price_unit": 50.0,
               "currency": "USD"},
    "backtest": {"initial_balance": 100000.0, "dbn_paths": []},
}

REVERSE_RAW = {
    **RAW, "engine": "orb_reverse",
    "sessions": {"london": {**RAW["sessions"]["new_york"],
                            "engine": "orb_reverse",
                            "engine_options": {"sl_range_mult": 0.5,
                                               "direction": "reverse"}}},
}


def run_config(raw) -> RunConfig:
    """A RunConfig with no file behind it — the catalogue and the grid only
    ever read `app`, `engine` and `period`."""
    app = AppConfig.from_dict(raw)
    for name, session in app.sessions.items():
        written = raw.get("sessions", {}).get(name, {})
        if not written.get("engine"):
            session.engine = raw["engine"]
    app.validate_sessions()
    return RunConfig(raw["engine"], f"<{raw['engine']} test config>", app, raw)


def session_of(item):
    return next(iter(item.cfg.enabled_sessions()))


# ==========================================================================
print("\n--- the catalogue ---------------------------------------------------")

rc = run_config(RAW)
specs = opt.catalog(rc)

EXPECTED = ["session", "range_start", "range_end", "orb_minutes", "stop_time",
            "signal_timeframe", "risk_reward", "sl_mode", "lots", "breakeven",
            "pullback_entry", "require_range_reentry",
            "max_trades_per_session", "close_at_stop_time", "news",
            "spread_points", "slippage_points", "commission_per_lot_per_side"]
missing = [k for k in EXPECTED if k not in specs]
check("every core setting is optimisable", missing, [])
check("orb has no engine options to offer",
      [k for k in specs if k.startswith("opt.")], [])

rev = run_config(REVERSE_RAW)
rev_specs = opt.catalog(rev)
check("orb_reverse offers its own options, read off its settings class",
      sorted(k for k in rev_specs if k.startswith("opt.")),
      ["opt.direction", "opt.order_tag", "opt.sl_anchor", "opt.sl_range_mult"])
check("an engine option's values come from that engine's own grid",
      list(rev_specs["opt.sl_range_mult"].values),
      [0.25, 0.5, 0.75, 1.0, 1.5, 2.0])
check("the NOW column reads the config, not the dataclass default",
      rev_specs["opt.sl_range_mult"].current(
          next(iter(rev.app.enabled_sessions())), rev.app), 0.5)


# ==========================================================================
print("\n--- values are parsed, not guessed ----------------------------------")

check("break-even 'off' is the feature off, not a value",
      opt.parse_selection(rc, {"breakeven": "off,1,1.5"})["breakeven"],
      [None, 1.0, 1.5])
check("break-even accepts the '1.5R' spelling the tables print",
      opt.parse_selection(rc, {"breakeven": "1.5R"})["breakeven"], [1.5])
check("news accepts the label it prints",
      opt.parse_selection(rc, {"news": "INCLUDE_NEWS,SKIP_NEWS"})["news"],
      ["on", "off"])
check("booleans take words",
      opt.parse_selection(rc, {"pullback_entry": "yes,no"})["pullback_entry"],
      [True, False])
check("a repeated value is not run twice",
      opt.parse_selection(rc, {"risk_reward": "2,2,3"})["risk_reward"],
      [2.0, 3.0])
check("keys come back in catalogue order, whatever order they were written",
      list(opt.parse_selection(rc, {"risk_reward": "2", "session": "LONDON"})),
      ["session", "risk_reward"])

for bad, why in [({"risk_reward": "high"}, "a number that is not one"),
                 ({"sl_mode": "halfway"}, "a choice that does not exist"),
                 ({"breakeven": "-1"}, "a negative break-even trigger"),
                 ({"stop_time": "25:00"}, "an impossible time"),
                 ({"nonsense": "1"}, "a setting that does not exist")]:
    try:
        opt.parse_selection(rc, bad)
        check(f"refuses {why}", "accepted", "ValueError")
    except ValueError:
        check(f"refuses {why}", "ValueError", "ValueError")


# ==========================================================================
print("\n--- A. every axis changes the setting it names ----------------------")

# One value per axis, chosen to differ from what the config already says, so
# "nothing happened" cannot pass as "it applied".
PROBE = {"session": "LONDON", "range_start": "11:15", "range_end": "10:45",
         "orb_minutes": 45, "stop_time": "15:30", "signal_timeframe": "M15",
         "risk_reward": 3.5, "sl_mode": "full_range", "lots": 2.5,
         "breakeven": 1.5, "pullback_entry": True,
         "require_range_reentry": False, "max_trades_per_session": 3,
         "close_at_stop_time": False, "news": "on", "spread_points": 2.0,
         "slippage_points": 1.0, "commission_per_lot_per_side": 4.0}

for key, value in PROBE.items():
    spec = specs[key]
    item = opt.build_items(rc, {key: [value]})[0]
    session = session_of(item)
    if key == "session":
        # `current` describes the window, so the claim is checked on the clock
        check("session moves the window to that market's open",
              session.range_start, open_time(value))
    else:
        check(f"{key} applies", spec.current(session, item.cfg),
              spec.show(value))

item = opt.build_items(rev, {"opt.sl_range_mult": [1.5]})[0]
check("an engine option reaches the session's engine_options",
      session_of(item).engine_options.get("sl_range_mult"), 1.5)
check("and is validated by the engine while the grid is built",
      isinstance(session_of(item).engine_options.get("sl_anchor"), str), True)
try:
    opt.build_items(rev, {"opt.sl_range_mult": [-1.0]})
    check("a bad engine option fails at build time", "accepted", "ValueError")
except ValueError:
    check("a bad engine option fails at build time", "ValueError", "ValueError")


# ==========================================================================
print("\n--- the window axes compose ----------------------------------------")

item = opt.build_items(rc, {"session": ["LONDON"]})[0]
check("moving the session keeps the range length",
      window_minutes(session_of(item).range_start, session_of(item).range_end),
      30)
item = opt.build_items(rc, {"session": ["LONDON"], "orb_minutes": [15]})[0]
s = session_of(item)
check("session then orb_minutes: London's open", s.range_start, "03:00")
check("session then orb_minutes: a 15-minute range", s.range_end, "03:15")
item = opt.build_items(rc, {"orb_minutes": [60]})[0]
check("orb_minutes alone lengthens the config's own window",
      (session_of(item).range_start, session_of(item).range_end),
      ("09:30", "10:30"))
check("shadowed settings are the ones a selected axis overwrites",
      sorted(opt.shadowed({"session": ["LONDON"]})),
      ["range_end", "range_start", "stop_time"])


# ==========================================================================
print("\n--- B. an unselected setting keeps the config's value ---------------")

seed = opt.base_session(rc)
item = opt.build_items(rc, {"risk_reward": [4.0]})[0]
session = session_of(item)
drifted = []
for key, spec in specs.items():
    if key == "risk_reward":
        continue
    if spec.current(session, item.cfg) != spec.current(seed, rc.app):
        drifted.append(key)
check("nothing but the selected axis moved", drifted, [])
check("the selected axis did move", session.risk_reward, 4.0)

# ... including settings the file sets and no default shares
rc2 = run_config({**RAW, "sessions": {"new_york": {
    **RAW["sessions"]["new_york"], "lots": 7.5, "stop_time": "14:00",
    "pullback_entry": True}}})
item = opt.build_items(rc2, {"risk_reward": [4.0]})[0]
s = session_of(item)
check("a lot size only the config knows survives", s.lots, 7.5)
check("a custom stop time survives", s.stop_time, "14:00")
check("a switched-on feature survives", s.pullback_entry, True)


# ==========================================================================
print("\n--- C. the grid is the full product --------------------------------")

selection = opt.parse_selection(rc, {"risk_reward": "1,2,3",
                                     "breakeven": "off,1",
                                     "signal_timeframe": "M1,M5"})
items = opt.build_items(rc, selection)
check("every combination is generated", len(items), 3 * 2 * 2)
check("the count is predicted without building it", opt.count(selection), 12)
check("each has its own run name", len({i.run_name for i in items}), 12)
check("no run name would be an illegal folder",
      [i.run_name for i in items
       if set(i.run_name) - set("ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                                "abcdefghijklmnopqrstuvwxyz0123456789._-")], [])
combos = {(i.params["risk_reward"], i.params["breakeven"],
           i.params["signal_timeframe"]) for i in items}
check("the product is complete, not a diagonal", len(combos), 12)
check("a row carries the axes, ready for the results CSV",
      sorted(items[0].row()),
      ["breakeven", "engine", "risk_reward", "run_name", "signal_timeframe"])

try:
    opt.build_items(rc, {})
    check("an empty selection is refused", "accepted", "ValueError")
except ValueError:
    check("an empty selection is refused", "ValueError", "ValueError")


# ==========================================================================
print("\n--- D. the grid is the same in every process ------------------------")

again = opt.build_items(rc, opt.parse_selection(
    rc, {"risk_reward": "1,2,3", "breakeven": "off,1",
         "signal_timeframe": "M1,M5"}))
check("index N is the same configuration when rebuilt",
      [i.run_name for i in again], [i.run_name for i in items])
check("and carries the same settings",
      [i.params for i in again], [i.params for i in items])


# ==========================================================================
print("\n--- the statistics ---------------------------------------------------")


def make_bars():
    """A month of weekdays that break out of their 09:30-10:00 range."""
    bars, day = [], datetime(2026, 1, 5, 0, 0)
    price = 5000.0
    for n in range(30):
        if day.weekday() < 5:
            t = day.replace(hour=8, minute=0)
            for i in range(9 * 60):
                minute = t + timedelta(minutes=i)
                # a flat range, then a one-sided push, alternating direction
                if minute.hour < 10:
                    close = price + (i % 5) * 0.25
                else:
                    push = (i - 120) * (0.5 if n % 2 else -0.5)
                    close = price + push
                bars.append(Bar(time=minute, open=close, high=close + 1.0,
                                low=close - 1.0, close=close, volume=100))
        day += timedelta(days=1)
    return bars


cfg = opt.build_items(rc, {"risk_reward": [2.0]})[0].cfg
result = run_backtest(cfg, make_bars(), RbeaLogger(level=0))
row = opt.metrics(result)

check("every metric the results table promises is present",
      [c for c, _ in opt.METRICS if c not in row], [])
check("every column the table prints has a format",
      [c for c in opt.TABLE_COLUMNS if c not in opt.FORMAT], [])
check("every table column is a metric",
      [c for c in opt.TABLE_COLUMNS if c not in dict(opt.METRICS)], [])
check("a failed combination still produces a full row",
      sorted(opt.empty_metrics()), sorted(row))

from orb.report import compute_stats                          # noqa: E402
stats = compute_stats(result)
check("the figures are the report's own, not a second implementation",
      [c for c, k in opt.METRICS if row[c] != stats[k]
       and not (row[c] is None)], [])
check("it traded, so the numbers mean something", row["trades"] > 0, True)
check("wins and losses account for every trade",
      row["wins"] + row["losses"] + row["breakeven_trades"], row["trades"])
check("the longest losing streak is no longer than the losses",
      row["max_consec_losses"] <= row["losses"], True)
check("drawdown is reported as a positive amount of money",
      row["max_dd_money"] >= 0, True)


# ==========================================================================
print("\n--- the plan file ----------------------------------------------------")

import json                                                   # noqa: E402
import os                                                     # noqa: E402
import tempfile                                               # noqa: E402

tmp = tempfile.mkdtemp(prefix="orb_optimize_")


def write(name: str, text: str) -> str:
    path = os.path.join(tmp, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


sectioned = write("sectioned.yaml", """
orb:
  risk_reward: [1, 2, 3]
  breakeven:   ["off", 1.0]
  sort:        avg_r
  top:         10

orb_reverse:
  opt.sl_range_mult: [0.5, 1.0]
""")
plan = opt.read_plan("orb", sectioned)
check("an engine's section is read", plan.axes,
      {"risk_reward": [1, 2, 3], "breakeven": ["off", 1.0]})
check("the keys that are not settings are kept apart",
      plan.options, {"sort": "avg_r", "top": 10})
check("another engine's section is not mixed in",
      opt.read_plan("orb_reverse", sectioned).axes,
      {"opt.sl_range_mult": [0.5, 1.0]})
check("an engine the file says nothing about is silence, not an error",
      opt.read_plan("orb", write("other.yaml",
                                 "orb_reverse:\n  risk_reward: [1]\n")).empty,
      True)
check("a file that does not exist is silence too",
      opt.read_plan("orb", os.path.join(tmp, "absent.yaml")).empty, True)
check("a commented-out axis left as null is not an axis",
      opt.read_plan("orb", write("null.yaml",
                                 "orb:\n  risk_reward: null\n")).axes, {})

# YAML 1.1 reads a bare on/off/yes/no as a boolean; the words still have to
# mean what the person who typed them meant.
bare = opt.read_plan("orb", write("bare.yaml", """
orb:
  news:      [on, off]
  breakeven: [off, 1.5]
"""))
parsed = opt.parse_selection(rc, bare.axes)
check("a bare `on` / `off` still means the news mode", parsed["news"],
      ["on", "off"])
check("a bare `off` still means break-even disabled", parsed["breakeven"],
      [None, 1.5])

check("a flat file needs no engine section",
      opt.read_plan("orb", write("flat.yaml", "risk_reward: [1, 2]\n")).axes,
      {"risk_reward": [1, 2]})
check("the JSON --save-plan writes is read back",
      opt.read_plan("orb", write("saved.json", json.dumps(
          {"engine": "orb", "params": {"risk_reward": [1, 2]}}))).axes,
      {"risk_reward": [1, 2]})

for name, text, why in [
        ("scalar.yaml", "orb:\n  risk_reward: 2\n",
         "a value that is not a list"),
        ("wrong_engine.json",
         json.dumps({"engine": "orb_reverse", "params": {"risk_reward": [1]}}),
         "a saved plan for a different engine")]:
    try:
        opt.read_plan("orb", write(name, text))
        check(f"refuses {why}", "accepted", "ValueError")
    except ValueError:
        check(f"refuses {why}", "ValueError", "ValueError")

check("an unknown setting names the file it came from",
      "myplan.yaml" in plan_error(rc, {"risk_rewrd": [1, 2]}, "myplan.yaml"),
      True)
check("the plan file the tool looks for is the shipped one",
      os.path.basename(opt.default_plan_path()), opt.PLAN_FILE)
check("and the shipped one parses", isinstance(opt.read_plan("orb"), opt.Plan),
      True)


# ==========================================================================
print("\n--- the HTML report --------------------------------------------------")

from html.parser import HTMLParser                             # noqa: E402

from orb import optreport                                      # noqa: E402
from orb.report import trades_dataframe                        # noqa: E402

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr", "rect", "line", "text"}


class _Balance(HTMLParser):
    """Enough of a parser to catch a tag this file forgot to close."""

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


def page(frame, axes_, **over):
    kwargs = dict(engine="orb", config_path="orb/engines/orb/config.yaml",
                  period=("2026-01-01", "2026-03-31"), instruments=["gc"],
                  selection={k: [1, 2] for k in axes_}, held=["lots = 1.0"],
                  df=frame, axes=axes_, sort="net_profit", currency="USD")
    kwargs.update(over)
    return optreport.build_html(**kwargs)


# A results frame of the shape the tool really produces.
rows = []
for i, (rr, be) in enumerate([(1.0, "off"), (2.0, "off"), (3.0, "off"),
                              (1.0, "1R"), (2.0, "1R"), (3.0, "1R")]):
    row = {"run_name": f"RR{rr:g}_{be}", "engine": "orb",
           "risk_reward": rr, "breakeven": be}
    row.update({c: 0 for c, _ in opt.METRICS})
    row.update({"trades": 20 + i, "net_profit": (i - 2) * 1000.0,
                "win_rate": 50.0 + i, "profit_factor": 1.0 + i * 0.2,
                "max_dd_money": 500.0 + i, "max_dd_pct": 1.0 + i * 0.1,
                "avg_r": 0.1 * i, "total_r": 2.0 * i, "sharpe": 0.5 * i,
                "expectancy": 50.0 * i, "max_consec_wins": 3 + i,
                "max_consec_losses": 2 + i, "recovery_factor": 1.0 * i})
    rows.append(row)
results = pd.DataFrame(rows).sort_values("net_profit", ascending=False)
AXES = ["risk_reward", "breakeven"]

doc = page(results, AXES)
q = _Balance()
q.feed(doc)
check("every tag the report opens, it closes", (q.bad, q.stack), ([], []))
check("it is one self-contained file — no asset it could fail to find",
      re.findall(r'(?:src|href)="(?!#)([^"]+)"', doc), [])
check("no NaN or None reaches a cell",
      len(re.findall(r">\s*(?:nan|None|NaN)\s*<", doc)), 0)
for want in ("What was optimised", "Every combination", "risk_reward",
             "best corner", "all_results.csv"):
    check(f"the page says {want!r}", want in doc, True)
check("every combination is in the table",
      all(n in doc for n in results["run_name"]), True)
check("the sort is on the raw value, not the rendered text",
      'data-v="-2000.0"' in doc or 'data-v="-2000"' in doc, True)

# --- the edge cases a real grid produces ------------------------------
check("an empty grid still renders a page",
      "<html" in page(results.iloc[0:0], AXES), True)
check("so does a grid of one",
      "<html" in page(results.head(1), AXES), True)

infinite = results.copy()
infinite.loc[infinite.index[0], "profit_factor"] = float("inf")
doc_inf = page(infinite, AXES)
check("an infinite profit factor prints as a symbol, not as the word",
      "&infin;" in doc_inf or "∞" in doc_inf, True)
check("and the word never reaches a cell",
      len(re.findall(r">\s*-?inf\s*<", doc_inf)), 0)

missing = results.copy()
missing.loc[missing.index[0], "sharpe"] = float("nan")
check("a missing figure prints as a dash", "&mdash;" in page(missing, AXES),
      True)

# A setting's VALUE comes from a config file, and a config file is a text
# file someone can put anything in. It must never become markup.
nasty = results.copy()
nasty["breakeven"] = "<script>x</script>"
nasty.loc[nasty.index[0], "run_name"] = "<img onerror=x>"
doc_nasty = page(nasty, AXES, held=["lots = <b>1</b>"],
                 config_path="<script>bad</script>")
check("a value that looks like markup is escaped, not rendered",
      "<script>x</script>" in doc_nasty, False)
check("and so is a run name", "<img onerror=x>" in doc_nasty, False)
check("and the config path", "<script>bad</script>" in doc_nasty, False)
check("but it is still shown, escaped", "&lt;script&gt;" in doc_nasty, True)

# --- the winners' trades ----------------------------------------------
tdf = trades_dataframe(result.trades)
with_trades = page(results, AXES, trades={results.iloc[0]["run_name"]: tdf})
check("the best combination's trades are listed",
      "<table class='trades'>" in with_trades
      or '<table class="trades">' in with_trades, True)
check("and a combination whose trades were not kept says so",
      "Re-run with --trades" in page(results, AXES), True)

check("the report can be written to disk", os.path.exists(
    optreport.write_report(os.path.join(tempfile.mkdtemp(), "report.html"),
                           engine="orb", config_path="c.yaml",
                           period=("a", "b"), instruments=[],
                           selection={"risk_reward": [1.0]}, held=[],
                           df=results, axes=["risk_reward"],
                           sort="net_profit", currency="USD")), True)


# ==========================================================================
print(f"\n{'=' * 60}\n  {PASS} passed, {FAIL} failed\n{'=' * 60}")
raise SystemExit(1 if FAIL else 0)
