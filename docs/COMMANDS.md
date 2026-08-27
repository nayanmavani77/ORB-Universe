# Commands

Run everything from the project folder:

```powershell
cd <wherever you cloned this>\orb_python
```

Every setting lives in that engine's own config file. There is no parent config.

| engine | config file | results |
|---|---|---|
| `orb` | `orb\engines\orb\config.yaml` | `backtest\orb\` |
| `orb_reverse` | `orb\engines\orb_reverse\config.yaml` | `backtest\orb_reverse\` |

---

## 0. Instruments — what you trade

Each engine's config has an `instruments:` block. One entry per market, four
lines each: where the signal comes from, where it trades, what a point is worth,
and which data file holds its history.

```yaml
instruments:

  gc:
    signal: "GC.FUT"              # CME gold futures — the signal
    mt5:    "XAUUSDm"             # your terminal's symbol — where it trades
    value_per_point: 100.0        # 1 lot = 100 oz, so $100 per $1 move
    data:   ["data/gc_1m_merged.parquet"]

  es:
    signal: "ES.FUT"              # CME E-mini S&P 500
    mt5:    "US500"
    value_per_point: 50.0
    data:   ["data/es_1m.parquet"]

  nq:
    signal: "NQ.FUT"              # CME E-mini Nasdaq 100
    mt5:    "USTEC"
    value_per_point: 20.0
    data:   ["data/nq_1m.parquet"]
```

Then say which symbols trade which windows. A session is a **window**; the
`instruments:` block under it is the **(session x instrument) matrix**:

```yaml
sessions:

  new_york:
    enabled: true
    range_start: "09:30"          # the ROW: what every symbol here shares
    range_end:   "10:00"
    stop_time:   "16:55"
    risk_reward: 4.0
    instruments:                  # the CELLS: what each one does differently
      gc: {enabled: true,  lots: 1.0,   magic: 20260803}
      es: {enabled: true,  lots: 39.48, magic: 20260804, risk_reward: 2.0}
      nq: {enabled: false, lots: 10.91, magic: 20260805}

  london:                         # the SAME symbol, a different window,
    enabled: true                 # its own settings
    range_start: "03:00"
    range_end:   "03:30"
    stop_time:   "09:25"
    instruments:
      gc: {enabled: true, signal_timeframe: "M15", risk_reward: 1.5}
```

* a cell inherits **DEFAULTS -> ROW -> its own lines**, in that order
* each cell switches on and off **alone**; switching the ROW off silences all
  of them
* each cell becomes a session named `<session>_<instrument>` — `new_york_gc`,
  `london_gc` — which is the name in the journal, the report and the
  per-session tables. Add `name:` to a cell to choose your own.
* `magic` is assigned automatically in declaration order and is stable across
  runs. **Pin it explicitly on anything already trading live**, because
  inserting a cell above it would otherwise shift its number.

So one window can run three symbols on different settings, one symbol can run
three windows on different settings, and any single combination can be switched
off without touching its neighbours.

The older **flat form** — one session naming one `instrument:` — still works
and produces exactly the same session, field for field. Use it when a window
only ever trades one symbol:

```yaml
sessions:
  new_york:
    instrument: gc
    range_start: "09:30"
    # ...
```

That is the whole setup. Digits, tick size and volume limits are read from MT5
at run time and override anything set here, so adding a market really is those
four lines plus `instrument:` on its sessions.

**Don't guess `value_per_point`** — it is your broker's number, not the CME's,
and two brokers can both call a symbol `US500` while paying very different
amounts per point. Ask your terminal:

```powershell
python tools\mt5_check.py --suggest US500,USTEC
```

It reads the contract details, does the arithmetic
(`tick value / tick size`), and prints a ready-to-paste `instruments:` entry
for each symbol.

**Why the broker's number, when the backtest runs on Databento futures data?**
Because the futures supply the *points* and the broker supplies the *money*.
ES and a US500 CFD are both quoted in index points, so a 20-point move is 20
points on either — but only your broker decides what those 20 points pay you.
Using their figure is what makes the backtest predict your account rather than
a CME account you do not have.

That relies on both sides sharing one price scale, so the EA now checks it at
start-up and prints one of:

```
[gc] Scale check OK — signal 2,412.30 vs XAUUSDm 2,468.10 (2.3% apart).
[es] PRICE SCALE MISMATCH — signal 6,080.25 vs US500 608.03 (90.0% apart) ...
```

Under 10% is ordinary basis. Beyond that it says so, before the first order.

**Rules worth knowing:**

- Two sessions on **different** instruments may share a clock window — New York
  is New York for gold and for ES. Two on the **same** instrument may not: they
  would fight over one position slot.
- One position **per instrument**, one shared balance. Gold being long does not
  block an ES entry, but both draw on the same account.
- With exactly one instrument declared, sessions need not name it.

Select what a run trades with `--instruments`, in backtest, sweep and live:

```powershell
python tools\backtest.py --engine orb --instruments gc,es
python tools\sweep.py    --engine orb --instruments gc,es --dry-run
python run_live.py        --engine orb --instruments es
```

Omit the flag to trade everything declared. A name that is not declared is an
error, not a run that quietly does nothing.

Reports gain a per-instrument breakdown, the trades CSV gains an `instrument`
column, and the output folder is named after what the run traded, so GC and ES
on identical settings no longer overwrite each other.

---

## 1. Backtest — ORB

```powershell
python tools\backtest.py --engine orb --show     # print settings, run nothing
python tools\backtest.py --engine orb            # run it
```

## 2. Backtest — ORB reverse

```powershell
python tools\backtest.py --engine orb_reverse --show
python tools\backtest.py --engine orb_reverse
```

## 3. Backtest — both together, one account

```powershell
python tools\backtest.py --engine orb,orb_reverse --show
python tools\backtest.py --engine orb,orb_reverse
```

Sessions merge from both files. With the shipped defaults that is New York on
`orb` and London on `orb_reverse`. Output goes to
`backtest\mixed\orb_orb_reverse\`, and the summary breaks P&L down per session:

```
per session
  london   [orb_reverse]   216 trades  net  60,169.00
  new_york [orb]           ...
```

To change which sessions take part, set `enabled: true/false` in each engine's
own config. Windows may not overlap — one account, one position at a time.

---

## 4. Change one thing without editing the config

Any flag overrides the file for that run only.

```powershell
python tools\backtest.py --engine orb --session LONDON --orb 15 --rr 3
python tools\backtest.py --engine orb --tf M15
python tools\backtest.py --engine orb --news include
python tools\backtest.py --engine orb --start 2026-03-01 --end 2026-08-13
python tools\backtest.py --engine orb --out my_test
```

Engine-specific options use `--set NAME=VALUE`, repeatable:

```powershell
python tools\backtest.py --engine orb_reverse --set sl_range_mult=1.5
python tools\backtest.py --engine orb_reverse --set direction=forward
python tools\backtest.py --engine orb_reverse --set sl_range_mult=1 --max-trades 1
```

Shorthands for the two you'll reach for most:

```powershell
python tools\backtest.py --engine orb_reverse --sl-mult 1.5
python tools\backtest.py --engine orb_reverse --max-trades 1     # R instead of RRR
python tools\backtest.py --engine orb_reverse --forward --out fwd_check
```

**Run `--forward` alongside every reversal result.** Same settings, ordinary
breakout direction. If forward is profitable too, the stop distance is doing the
work, not the fade.

---

## 4b. Pullback entries

Off by default. Switched on, a breakout does **not** trade — it arms the level
it broke, and the trade fires when price comes back and **touches** it:

* long — after a close above the range high, buy on a touch of the range high
* short — after a close below the range low, sell on a touch of the range low

A touch is enough; the bar need not close at the level, and the entry fires
**during** the bar that is still forming rather than after it closes.

```powershell
python tools\backtest.py --engine orb --pullback
python tools\backtest.py --engine orb --no-pullback      # the default
```

Or per session, and per symbol inside a session:

```yaml
  new_york:
    pullback_entry: true          # the whole window
    instruments:
      gc: {}                      # gold: pullback
      es: {pullback_entry: false} # ES: straight breakout
```

The stop and target still come from `sl_mode` and `risk_reward`, but they are
measured from the **level**, so the distances are usually tighter than from a
breakout fill. If price never comes back, the session simply takes no trade.

**Measured on gold, New York, Aug 2025 – Aug 2026, shipped settings:**

| | trades | win % | PF | net | max DD | total R |
|---|---|---|---|---|---|---|
| breakout (default) | 343 | 38.2 | 1.19 | $49,315 | 22.1% | +28.7 |
| pullback | 305 | 35.1 | 1.07 | $13,565 | 21.5% | +18.2 |

Fewer trades and a lower factor on these settings — the pullback misses the
breakouts that never look back, which on gold is where much of the edge is.
Worth sweeping before adopting; it is not a free improvement.

**Live:** the backtest fills exactly at the level. A real broker fills at its
quote when the touch is seen, which is usually a little worse — the same
simulated-vs-live fill difference the breakout entry already has, but it bites
harder here because the entry is defined by a price rather than a bar close.

---

## 5. Sweeps

Always size it first:

```powershell
python tools\sweep.py --engine orb --dry-run
python tools\sweep.py --engine orb_reverse --dry-run
```

Then run:

```powershell
python tools\sweep.py --engine orb
python tools\sweep.py --engine orb_reverse
```

Narrow any axis with `--set AXIS=V1,V2` — axis names are the keys under
`sweep:` in that engine's config:

```powershell
python tools\sweep.py --engine orb_reverse --set sl_range_mults=0.5,1,1.5 --tf M5 --dry-run
python tools\sweep.py --engine orb_reverse --set trade_caps=2 --set directions=reverse
python tools\sweep.py --engine orb --set risk_reward=2,3,4 --session LONDON
```

Sweep several instruments at once. Each gets the **whole** parameter grid, so
two instruments is twice the runs, and every result row carries an `instrument`
column:

```powershell
python tools\sweep.py --engine orb --instruments gc,es --dry-run
```

Long sweeps:

```powershell
python tools\sweep.py --engine orb_reverse --resume -j 16
```

- a partial `all_results.csv` is written every 100 runs
- `--resume` keeps finished rows and runs only what's missing
- `-j` sets cores; each worker loads its own copy of the bars (~120 MB), so
  lower it if RAM is tight

Results land in `backtest\<engine>\sweep\_summary\`. **Rank by `total_r`, not
net P&L** — with a stop-size axis, a 2.0× multiplier stakes 4× the money of a
0.5× one at the same lot size.

---

## 5c. Optimizer — pick the settings, run every combination

A sweep runs the grid the **engine** declares. The optimizer runs the grid
**you** declare: choose any settings from a catalogue, give each a list of
values, and every combination is generated, run and ranked. Everything you do
not choose keeps the value your config file gives it.

See what can be optimised, and what each is set to now:

```powershell
python tools\optimize.py --engine orb --list
python tools\optimize.py --engine orb_reverse --list
```

### Where you write the settings: `optimize.yaml`

`optimize.yaml` in the project root is the file you edit. One section per
engine; the tool reads the section named by `--engine` automatically:

```yaml
orb:
  risk_reward:            [1, 1.5, 2, 2.5, 3]
  breakeven:              ["off", 1.0, 1.5]
  max_trades_per_session: [1, 2, 3, 0]

  sort:       net_profit       # not a setting to vary — how results are ranked
  top:        25
  min_trades: 0

orb_reverse:
  opt.sl_range_mult: [0.5, 1.0, 1.5]
  opt.direction:     [reverse, forward]
```

```powershell
python tools\optimize.py --engine orb --dry-run    # size it first
python tools\optimize.py --engine orb             # run it
```

* every value is a **list**, even a list of one — `risk_reward: [2]`
* comment a line out (or set it to `null`) to stop varying that setting
* quote `"off"`, `"on"`, `"no"`, `"yes"` — YAML turns bare ones into booleans
* the names are exactly what `--list` prints
* `sort`, `top`, `min_trades`, `out_dir` and `save_trades` are settings for the
  **tool**, not settings to vary; any command-line flag overrides them

It is deliberately **not** a block inside each engine's `config.yaml`: that
file describes how the strategy trades and is what a live run reads, while a
list of values to try is a research question about it that changes far more
often.

`--plan other.yaml` reads a different file, and `--no-plan` ignores it for one
run.

### The other two ways

Pick them interactively — what happens when the file says nothing:

```powershell
python tools\optimize.py --engine orb
```

It prints the numbered catalogue, asks which settings to vary, offers a list of
values for each (Enter accepts), then shows the combination count and asks
before running anything. `--save-plan my.yaml` writes what you picked in
`optimize.yaml`'s own shape, ready to paste in.

Or name them on the command line, one `-p` per setting. **`-p` overrides the
file** for that setting, so trying one variation never means editing it:

```powershell
python tools\optimize.py --engine orb -p risk_reward=1,2,3 -p breakeven=off,1,1.5 --dry-run
python tools\optimize.py --engine orb -p session=LONDON,NEW_YORK -p orb_minutes=15,30,60 -p signal_timeframe=M1,M5
python tools\optimize.py --engine orb_reverse -p opt.sl_range_mult=0.5,1,1.5 -p opt.direction=reverse,forward
```

`opt.*` are the engine's own options, read straight off its `settings.py` — add
an option to an engine and it appears here with no other edit.

Every combination is reported on the same row:

| | |
|---|---|
| **Net P&L** | money made, and `return_pct` beside it |
| **Drawdown** | `max_dd_money` and `max_dd_pct`, on the closed-trade balance curve |
| **Profit factor** | gross profit / gross loss |
| **Sharpe** | per trade, annualisation-free: `mean / stdev x sqrt(n)` |
| **Total trades** | with wins, losses and win rate |
| **Max consecutive wins / losses** | and the money made or lost in each streak |
| plus | expectancy, avg R, total R, recovery factor, largest win and loss, long/short split, average duration, commission |

The headline columns print to the terminal; the full set goes to
`all_results.csv`. A `by_<setting>.csv` per axis answers the more useful
question — what one setting is worth *averaged over everything else*, rather
than which single row happened to win.

| flag | what it does |
|---|---|
| `-p NAME=V1,V2` | one setting to optimise, repeatable |
| `--list` | the catalogue, with the current value of each |
| `--dry-run` | the count and the combinations, then stop |
| `--sort avg_r` | rank by any result column (default `net_profit`) |
| `--top 25` | how many rows to print |
| `--min-trades 20` | hide thin configurations — three trades can top any ranking |
| `-i gc,es` | run the whole grid on each instrument |
| `--trades` | write a trades CSV per combination |
| `--no-report` | skip the HTML report |
| `--plan FILE` | read FILE instead of `optimize.yaml` (`.yaml` or `.json`) |
| `--no-plan` | ignore `optimize.yaml` for this run |
| `--save-plan FILE` | write this selection out; `.yaml` is ready to paste into `optimize.yaml` |
| `-j N` | worker processes; each loads its own copy of the bars |

### The HTML report

Every run writes `report.html` beside the CSVs — one self-contained file, no
assets, nothing fetched from the network, so it can be mailed or archived and
opened years later. `--no-report` skips it.

It answers the three things a ranking cannot:

* **Is the grid profitable, or just its best corner?** A histogram of net P&L
  across every combination. Mass above zero means the settings are shading a
  result the strategy produces anyway; one tall bar over a red field means the
  winner is a sample, and the page says so in words.
* **What was each setting worth on its own** — a panel per setting, with a bar
  chart of average net P&L at each of its values and the full aggregate table
  beneath it. A value that wins its own column across the whole grid is worth
  more than a row that won once.
* **The best three combinations in full** — every statistic, and their trades.

Plus the whole results table, sortable by clicking any column and filterable by
typing (sorting is on the raw number, so 1,000,000 never lands before 900), and
a record of what was optimised and what was held at the config's own values.

Results land in `backtest\<engine>\optimize\`: `report.html`, and
`_summary\all_results.csv` with every metric for every combination.

Two things the table cannot say for you:

* **Net P&L is not comparable across `lots`, or across a stop-distance axis**
  like `opt.sl_range_mult` — those rows risk different money per trade. Rank
  them with `--sort avg_r`.
* **The best row of a grid is the best row of a grid.** The more combinations
  you run, the better the top row looks and the less it means. Take a promising
  setting to `tools\walk_forward.py` before trading it.

---

## 5d. Walk-forward — optimise the past, trade the next stretch, repeat

An optimisation tells you the best settings *for the period you optimised*.
Part of what made them best is luck that will not repeat. Walk-forward measures
what the procedure would actually have earned:

```
for each step through the history:
    FIT    look only at the window BEFORE this one, rank the grid, take the best
    TEST   trade that choice through the next window, and record it
```

Every recorded trade happens on data the choice never saw.

```powershell
python tools\walk_optimize.py --engine orb --fit 3m --step 2w --dry-run
python tools\walk_optimize.py --engine orb --fit 3m --step 2w
```

`--fit` is how much history each choice is made on; `--step` is how long that
choice is then traded before re-optimising. Both take `14d`, `2w`, `3m`, `1y` —
days, weeks, calendar months, calendar years. So `--fit 8w --step 2w` optimises
the last eight weeks, trades the next two, and repeats to the end of the data.

**It chooses between the settings in `optimize.yaml`** — the same section, the
same `-p` overrides, so the grid you optimise is the grid you test. The walk
itself can live in that section too:

```yaml
orb:
  risk_reward:            [1, 1.5, 2, 2.5, 3]
  breakeven:              ["off", 1.0, 1.5]

  fit:        3m            # how much history each choice is made on
  step:       2w            # how long that choice is then traded
  select:     net_profit    # what "best" means in the fit window
  min_trades: 5             # trades needed in the fit window to be eligible
  # anchored: true          # grow the fit window instead of sliding it
  # top_k:    3             # trade the best 3 together, not just the best
```

| flag | what it does |
|---|---|
| `--fit PERIOD` | how much history to optimise on (default `3m`) |
| `--step PERIOD` | how long to trade each choice (default `2w`) |
| `--anchored` | fit window grows from day one instead of sliding |
| `--select METRIC` | what "best" means: `net_profit`, `avg_r`, `sharpe`, `profit_factor`, … |
| `--min-trades N` | eligibility floor in the fit window (default `5`) |
| `--top-k K` | trade the best K together; above 1 the account holds K positions |
| `--no-baseline` | skip the control run of your config's own settings |
| `--no-report` | skip the HTML report |
| `-p NAME=V1,V2` | override one setting from `optimize.yaml` |
| `--dry-run` | print the windows and the grid size, then stop |

### Reading the result

Four blocks come out. The first is the one that matters:

```
  WALK FORWARD       net 46,499 | max DD 1,872 (1.4%) | PF 8.02 | 43 trades

  the controls it has to beat
  YOUR CONFIG        net 34,261 | ...   the settings you already have
  AVERAGE OF ALL     net 29,525 | ...   picking from the grid at random
  BEST IN HINDSIGHT  net 50,231 | ...   the best single row, chosen by looking
                                        at the answer — not achievable
```

If the walk cannot beat **YOUR CONFIG**, the optimisation is not earning its
keep. If it cannot beat **AVERAGE OF ALL**, the selection is adding nothing at
all. The gap to **BEST IN HINDSIGHT** is the part of a plain optimisation's
result that was selection rather than edge.

Then window by window — what was chosen, what it made in the fit window and
what it then made out of sample — and finally the table worth the whole
exercise:

```
  WHAT WAS CHOSEN, AND HOW OFTEN   (6 window(s) traded)
    risk_reward                 3.0 x6
    breakeven                   off x5, 1R x1
    max_trades_per_session      0 x6
```

A setting that lands on the same value window after window is describing the
market — that is a setting worth fixing in `config.yaml`. One that lands
somewhere new every window is describing the noise in its fit window, and the
fact that it "optimised" to a value means nothing.

### The HTML report

Every run writes `report.html` beside the CSVs — self-contained, no assets,
nothing fetched. `--no-report` skips it. It carries:

* **the walk against its controls** as one table, and a written verdict that
  says plainly whether it beat your existing config and by how much — including
  when it did not;
* **the out-of-sample equity curve**, with the underwater drawdown beneath it.
  The only curve in this project anyone could actually have earned;
* **window by window** — a bar per window, then the table: dates, what was
  chosen, what it made in the fit window, what it made out of sample;
* **what was chosen, and how often** — each setting marked SETTLED (one value
  every window: describing the market) or MOVED (a new value each time:
  describing the noise in its own fit window);
* **every out-of-sample trade**, each row leading with the window it fell in
  and the settings that took it — they are not the same settings all the way
  down, so a trade list without them could not be checked. The same columns are
  in `oos_trades.csv`, prefixed `set_` (`set_risk_reward`, `set_breakeven`), so
  the file can be pivoted on them.

Results land in `backtest\<engine>\walk_forward\`: `report.html`, and in
`_summary\`: `windows.csv`, `oos_trades.csv`, `oos_equity.csv` and
`chosen_settings.csv`.

### Cost

Each combination runs **once** over the whole history and every window is a
slice of its trades, so twenty windows over a hundred combinations costs a
hundred backtests, not two thousand. That is exact rather than approximate:
lots are fixed and sessions are independent, so a trade's P&L cannot depend on
what happened before it. `tests/test_walkforward.py` proves it by running a
window for real and requiring every figure to match the slice.

> **Not to be confused with `tools/walk_forward.py`**, which is an older,
> single-purpose study of one hypothesis on the reversal engine (re-fit to
> recent losers and reverse them). `walk_optimize.py` is the general tool: any
> engine, any settings, any periods.

---

## 5b. Getting data for a new instrument

Databento bills by volume, and `stype_in: parent` returns **every** contract
month plus every calendar spread — not just the front month. So price the
request before sending it:

```powershell
python download_data.py --db-symbols ES.FUT ^
    --download-start 2025-08-19 --download-end 2026-08-18 --cost
```

Nothing is downloaded and nothing is billed. Drop `--cost` to run it for real:

```powershell
python download_data.py --db-symbols ES.FUT ^
    --download-start 2025-08-19 --download-end 2026-08-18

python download_data.py --db-symbols NQ.FUT ^
    --download-start 2025-08-19 --download-end 2026-08-18
```

Each lands in `data\` as `GLBX.MDP3_<symbol>_ohlcv-1m_<start>_<end>.dbn.zst`.
Then merge each into the Parquet file the config names — this drops the
calendar spreads, de-duplicates overlapping edges, and verifies nothing was
lost:

```powershell
python tools\merge_data.py --data "data\GLBX.MDP3_ES.FUT_*.dbn.zst" ^
    --out data\es_1m.parquet

python tools\merge_data.py --data "data\GLBX.MDP3_NQ.FUT_*.dbn.zst" ^
    --out data\nq_1m.parquet
```

Check what arrived, then switch the cells on and backtest:

```powershell
python download_data.py --data data\es_1m.parquet --list-contracts
python tools\backtest.py --engine orb --instruments es
```

For reference, a year of gold at this resolution is ~20 MB and ~790,000 rows
across 40 contract months. If the API rejects the end date, it names the
boundary it will serve — use that date.

---

## 6. Live

First, credentials — they are never in a config file:

```powershell
copy .env.example .env
notepad .env
```

Fill in `DATABENTO_API_KEY`, `MT5_LOGIN`, `MT5_PASSWORD` and `MT5_SERVER`
(`MT5_TERMINAL_PATH` only if MT5 is not found automatically). `.env` is
git-ignored; a real environment variable of the same name overrides it for one
command. Every live entry point stops with the missing names listed rather than
failing deep inside the MT5 client.

```powershell
python run_live.py --engine orb
python run_live.py --engine orb,orb_reverse
```

`dry_run: true` in each config's MT5 block logs orders instead of sending them.
Check the connection first:

```powershell
python tools\mt5_check.py
```

It checks **every** instrument's MT5 symbol, so a wrong spelling or a broker
suffix on ES shows up now rather than at 09:30 when its session opens. It also
compares each instrument's `value_per_point` against what the terminal says —
a mismatch means your backtest P&L is scaled differently from live.

To check a `N opened on the account` figure from the journal against your
terminal — it prints the actual deals behind the count, per session, on that
session's own symbol:

```powershell
python tools\mt5_check.py --deals
python tools\mt5_check.py --symbol gc=XAUUSD          # try a different symbol
```

---

## 7. Checks

```powershell
python tools\golden_master.py check      # 24 backtests, trade for trade
python -m pytest tests\test_multi_engine.py tests\test_orb_reverse.py ^
    tests\test_live_feed.py tests\test_late_start.py ^
    tests\test_range_window.py tests\test_exit_journal.py ^
    tests\test_bar_timing.py tests\test_journal.py ^
    tests\test_instruments.py -q
python tests\test_parity.py
python tests\test_sessions.py
python tests\test_cli.py
python tests\test_data_layer.py
python tests\test_single_source.py
```

Run `golden_master.py check` after any change you make to the engines — it is
what proves trading behaviour did not move.

---

## 8. Research tools

```powershell
# both read a matrix summary, so build one first:
python tools\run_matrix.py --rr 1,1.5,2,2.5

python tools\reverse_study.py --worst 10 --rr 1,1.5,2,2.5
python tools\walk_forward.py collect --data data\gc_1m_merged.parquet
python tools\walk_forward.py analyze
```

These are one-off research scripts kept for reproducing earlier studies, not
part of the normal loop — `tools\sweep.py` is the maintained sweep tool. They
write under `backtest\orb\matrix\` and `backtest\orb_reverse\`.
