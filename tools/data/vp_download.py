#!/usr/bin/env python3
"""Download trade-level Databento history for VOLUME PROFILE work.

DELIBERATELY STANDALONE. It imports nothing from `orb/`, writes nothing the
ORB engines read, and no ORB code imports it. The existing bar pipeline
(`download_data.py` -> `orb/data/dbn.py` -> the engines) is untouched and keeps
refusing non-OHLCV schemas exactly as it does today. This is a side channel for
research data, and if the 80% rule turns out not to be worth building, deleting
this one file removes every trace of it.

WHY TRADE DATA. A volume profile is a histogram of volume at each PRICE. The
POC is its mode, and the value area is the 70% band grown outward from it, so
VAH and VAL are only as accurate as the price resolution underneath them. OHLCV
bars cannot give that: a bar says 6,000 lots traded somewhere between its high
and its low, and any guess about the distribution inside puts the value edges
in the wrong place -- which is the whole strategy.

WHY ES.v.0 AND NOT ES.FUT. `parent` symbology returns EVERY contract month and
every calendar spread. On 1-minute bars that is merely wasteful; on trade data
over a year it is a different order of cost, and almost all of it is contracts
nobody is trading. `ES.v.0` is the front month under a volume-based roll, and
Databento serves it UNADJUSTED -- the real traded prices, not back-adjusted
ones. Back-adjustment would be fatal here: it shifts historical prices to
remove roll gaps, so a value area computed from adjusted prices would sit at
levels that never traded.

COST FIRST, ALWAYS. This prices the request and stops. Downloading needs an
explicit `--download`, because a year of ES trade data is not a request to
send by accident.

    python tools/vp_download.py                      # price it, download nothing
    python tools/vp_download.py --download           # actually fetch

The API key comes from DATABENTO_API_KEY -- a real environment variable, or
`.env` at the project root. It is never read from, or written to, any config.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, timedelta, timezone

import os
import sys

# The repo root is FOUND, not counted: this script sits two folders
# below it, and counting is what breaks when a script is moved.
sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))          # tools/
from _repo import ROOT                                   # noqa: E402
sys.path.insert(0, ROOT)                                 # noqa: E402

HERE = ROOT
ENV_FILE = os.path.join(HERE, ".env")
DEFAULT_OUT = os.path.join(HERE, "data", "vp")


# --------------------------------------------------------------------------
def api_key() -> str:
    """DATABENTO_API_KEY from the environment, else from `.env`.

    A real environment variable wins. The `.env` parser is deliberately its own
    four lines rather than an import from `orb.config`: this tool is meant to
    be severable, and one shared helper is how "separate" quietly stops being
    true.
    """
    key = os.environ.get("DATABENTO_API_KEY", "").strip()
    if key:
        return key
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("DATABENTO_API_KEY"):
                    _, _, value = line.partition("=")
                    return value.strip().strip('"').strip("'")
    return ""


def months(start: date, end: date):
    """`end` is EXCLUSIVE, matching Databento. Yields (from, to) month slices.

    One request per month rather than one for the year: a failure costs one
    month instead of twelve, each file stays a size a laptop can open, and a
    re-run skips what is already on disk.
    """
    cur = start
    while cur < end:
        nxt = date(cur.year + (cur.month == 12),
                   1 if cur.month == 12 else cur.month + 1, 1)
        yield cur, min(nxt, end)
        cur = nxt


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:,.1f} TB"


# --------------------------------------------------------------------------
def price_it(client, a, chunks) -> dict:
    """What every month would cost, and what the year comes to.

    Priced per month and summed rather than asked once for the whole range, so
    the table shows where the volume actually is -- and so a partial download
    can be reasoned about.
    """
    totals = {"cost": 0.0, "size": 0, "records": 0, "unknown": 0}
    print(f"  {'month':<10}{'records':>16}{'billable':>14}{'cost':>12}")
    print("  " + "-" * 50)
    for lo, hi in chunks:
        args = dict(dataset=a.dataset, symbols=a.symbols, schema=a.schema,
                    stype_in=a.stype_in, start=str(lo), end=str(hi))
        row = {}
        for label, fn in (("records", client.metadata.get_record_count),
                          ("size", client.metadata.get_billable_size),
                          ("cost", client.metadata.get_cost)):
            try:
                row[label] = fn(**args)
            except Exception as exc:                          # noqa: BLE001
                row[label] = None
                if label == "cost":
                    print(f"  {lo:%Y-%m}    pricing unavailable ({exc!r})")
        if row.get("cost") is None:
            totals["unknown"] += 1
            continue
        totals["cost"] += float(row["cost"] or 0.0)
        totals["size"] += int(row["size"] or 0)
        totals["records"] += int(row["records"] or 0)
        print(f"  {lo:%Y-%m}  {int(row['records'] or 0):>16,}"
              f"{human(row['size'] or 0):>14}{'$' + format(row['cost'], ',.2f'):>12}")
    print("  " + "-" * 50)
    print(f"  {'TOTAL':<10}{totals['records']:>16,}"
          f"{human(totals['size']):>14}"
          f"{'$' + format(totals['cost'], ',.2f'):>12}")
    if totals["unknown"]:
        print(f"  ({totals['unknown']} month(s) could not be priced — the "
              f"total above excludes them)")
    return totals


def download(client, a, chunks) -> int:
    import databento as db                                    # noqa: F401
    os.makedirs(a.out, exist_ok=True)
    safe = str(a.symbols).replace("/", "_").replace(",", "-")
    done = 0
    for lo, hi in chunks:
        name = f"{a.dataset}_{safe}_{a.schema}_{lo}_{hi}.dbn.zst"
        path = os.path.join(a.out, name)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            print(f"  {lo:%Y-%m}  already on disk, skipping "
                  f"({human(os.path.getsize(path))})")
            done += 1
            continue
        print(f"  {lo:%Y-%m}  downloading {lo} .. {hi} ...", flush=True)
        # to a .part file first: an interrupted download must not leave
        # something the resume check mistakes for a finished month
        tmp = path + ".part"
        try:
            data = client.timeseries.get_range(
                dataset=a.dataset, symbols=a.symbols, schema=a.schema,
                stype_in=a.stype_in, start=str(lo), end=str(hi))
            data.to_file(tmp)
            os.replace(tmp, path)
        except Exception as exc:                              # noqa: BLE001
            if os.path.exists(tmp):
                os.remove(tmp)
            print(f"  {lo:%Y-%m}  FAILED: {exc!r}", file=sys.stderr)
            print(f"\n  Stopped. {done} month(s) are on disk; re-run the same "
                  f"command to pick up from here.", file=sys.stderr)
            return 1
        print(f"  {lo:%Y-%m}  saved {human(os.path.getsize(path))}  -> "
              f"{os.path.relpath(path, HERE)}")
        done += 1
    print(f"\n  {done} month(s) in {os.path.relpath(a.out, HERE)}")
    return 0


# --------------------------------------------------------------------------
def main(argv=None) -> int:
    today = datetime.now(timezone.utc).date()
    p = argparse.ArgumentParser(
        prog="tools/vp_download.py",
        description="Download trade-level history for volume profile research. "
                    "Standalone: touches no ORB code and no ORB data.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbols", default="ES.v.0",
                   help="default ES.v.0 — front month under a VOLUME-based "
                        "roll, served unadjusted. Use ES.FUT with "
                        "--stype-in parent only if you truly want every "
                        "contract month and every calendar spread.")
    p.add_argument("--stype-in", dest="stype_in", default="continuous",
                   choices=["continuous", "parent", "raw_symbol",
                            "instrument_id"])
    p.add_argument("--dataset", default="GLBX.MDP3")
    p.add_argument("--schema", default="tbbo",
                   help="tbbo = every trade plus the best bid/offer just "
                        "before it. `trades` carries the same price, size and "
                        "aggressor side without the quote columns, so it "
                        "builds an IDENTICAL volume profile for less — worth "
                        "pricing both before committing.")
    p.add_argument("--start", default=str(today - timedelta(days=365)),
                   help="inclusive, UTC. Default: one year ago today.")
    p.add_argument("--end", default=str(today),
                   help="EXCLUSIVE, UTC, matching Databento. Default: today.")
    p.add_argument("--out", default=DEFAULT_OUT,
                   help="default data/vp/ — its own folder, kept apart from "
                        "the OHLCV files the engines read. data/* is already "
                        "git-ignored.")
    p.add_argument("--download", action="store_true",
                   help="actually fetch. Without it this prices the request "
                        "and stops, which is the default on purpose.")
    p.add_argument("--yes", action="store_true",
                   help="skip the confirmation prompt after pricing. For "
                        "unattended runs; think before using it.")
    a = p.parse_args(argv)

    key = api_key()
    if not key:
        print("No DATABENTO_API_KEY. Set it in the environment, or put it in "
              f"{os.path.relpath(ENV_FILE, HERE)} at the project root.",
              file=sys.stderr)
        return 2
    try:
        import databento as db
    except ImportError:
        print("pip install databento", file=sys.stderr)
        return 2

    try:
        start = date.fromisoformat(a.start)
        end = date.fromisoformat(a.end)
    except ValueError as exc:
        print(f"Bad date: {exc}", file=sys.stderr)
        return 2
    if end <= start:
        print(f"--end ({end}) must be after --start ({start}). `end` is "
              f"exclusive.", file=sys.stderr)
        return 2

    chunks = list(months(start, end))
    print("=" * 66)
    print("  VOLUME PROFILE DATA — cost first")
    print("=" * 66)
    print(f"  dataset        {a.dataset}")
    print(f"  symbols        {a.symbols}   ({a.stype_in})")
    print(f"  schema         {a.schema}")
    print(f"  range          {start} .. {end}   (end exclusive) "
          f"— {len(chunks)} month(s)")
    print(f"  output         {os.path.relpath(a.out, HERE)}/\n")

    client = db.Historical(key)
    totals = price_it(client, a, chunks)
    print()

    if not a.download:
        print("  Nothing was downloaded and nothing was billed.")
        print("  Add --download to fetch it.")
        return 0

    if not a.yes:
        ans = input(f"  Download {human(totals['size'])} for "
                    f"${totals['cost']:,.2f}? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            print("  Cancelled. Nothing downloaded, nothing billed.")
            return 0
    print()
    return download(client, a, chunks)


if __name__ == "__main__":
    raise SystemExit(main())
