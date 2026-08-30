#!/usr/bin/env python3
"""Run the full parameter sweep for several instruments, one after another.

A thin driver over `tools/sweep.py`. It adds nothing to the grid and changes
no result -- it exists so the whole set is one command instead of three, and so
the choices behind that command are written down rather than remembered.

    python tools/run_sweeps.py --dry-run          # what it would do
    python tools/run_sweeps.py                    # gc, es, nq
    python tools/run_sweeps.py -i gc --start 2023-01-01

WHY BREAK-EVEN IS OFF BY DEFAULT. It was measured, not assumed: on the same
period and the same configs it cost -49.9R on GC, -49.9R on NQ and -3.0R on ES.
Leaving it in the grid triples every run to re-learn that. `--breakeven` puts it
back when you want to re-check.

WHY EACH INSTRUMENT RUNS SEPARATELY. One sweep with three instruments would
work, but the results land in one folder and one file. Separate runs give three
independent `all_results.csv` files that can be compared, re-run or thrown away
on their own -- and a failure costs one instrument, not all three.

DATA COVERAGE differs by instrument, and asking for dates a file does not hold
is silent: you get fewer bars and no warning. As things stand:

    gc   2022-11-17 .. 2026-08-14   (the merged parquet)
    es   2025-08-19 .. 2026-08-18
    nq   2025-08-19 .. 2026-08-18

So a multi-year window is only meaningful for gold today.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

import os
import sys

# The repo root is FOUND, not counted: this script sits two folders
# below it, and counting is what breaks when a script is moved.
sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))          # tools/
from _repo import ROOT                                   # noqa: E402
sys.path.insert(0, ROOT)                                 # noqa: E402

HERE = ROOT
#: the scripts this one drives, addressed as SIBLINGS. `tools/sweep.py` and
#: `tools/sweep_report.py` still exist and still work, but they are
#: forwarders now — going through them would add a process hop and print a
#: "this moved" note on every one of a hundred sweeps.
_TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SWEEP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sweep.py")

#: Axes are read from the engine's own config, never assumed. A hardcoded list
#: is how this file first shipped, and it broke the moment it met a second
#: engine: `orb` has `sl_modes`, `orb_reverse` has `sl_range_mults` and
#: `directions`, and passing one engine's axis to the other is an error, not a
#: no-op.
SKIP = {"out_dir", "save_trades", "instruments"}


def engine_axes(engine, config=None):
    """{axis: [values]} for this engine, straight from its config."""
    sys.path.insert(0, HERE)
    from orb.runconfig import RunConfig
    rc = RunConfig.load(engine, config)
    return {k: v for k, v in rc.sweep.items()
            if k not in SKIP and isinstance(v, (list, tuple))}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="tools/run_sweeps.py",
        description="Run the parameter sweep for several instruments in turn.")
    p.add_argument("-i", "--instruments", default="gc,es,nq")
    p.add_argument("--engine", default="orb")
    p.add_argument("--start", default="2026-01-01")
    p.add_argument("--end", default="2026-08-13")
    p.add_argument("--sl-modes", default="mid_range,full_range",
                   help="comma separated. Both is the honest default: the two "
                        "stop placements are a real choice and the sweep "
                        "should measure it rather than assume one.")
    p.add_argument("--breakeven", action="store_true",
                   help="put break-even back in the grid (off, 1.0R, 1.5R). "
                        "Triples the run. It measured NEGATIVE on all three "
                        "instruments, which is why it is not the default.")
    p.add_argument("--trades", action="store_true",
                   help="write a trades CSV per configuration. Useful for "
                        "digging into one config later; it is thousands of "
                        "files per instrument, so it is not the default.")
    p.add_argument("--resume", action="store_true",
                   help="skip configurations already in the output folder's "
                        "all_results.csv — for picking a long run back up")
    p.add_argument("--set", dest="axes", action="append", default=[],
                   metavar="AXIS=V1,V2",
                   help="pass an axis straight through to sweep.py, "
                        "repeatable — e.g. --set sessions=ASIA to sweep one "
                        "session, or --set risk_reward=4,4.5 to narrow the "
                        "grid. Anything set here overrides the config.")
    p.add_argument("--jobs", "-j", type=int, default=None)
    p.add_argument("--config", default=None,
                   help="engine config file; defaults to the engine's own")
    p.add_argument("--out", default=os.path.join("backtest", "sweep_{e}_{i}"),
                   help="output folder. {e} is the engine, {i} the instrument. "
                        "The engine is in the default for a reason: without it "
                        "an orb_reverse sweep writes straight over an orb one.")
    p.add_argument("--halves", type=int, default=40, metavar="N",
                   help="after each sweep, re-run the top N on each half of "
                        "the period separately. 0 turns it off.")
    p.add_argument("--no-analyse", dest="analyse", action="store_false",
                   help="stop after the sweeps — no ranking, no report. The "
                        "raw all_results.csv is written either way.")
    p.add_argument("--dry-run", action="store_true",
                   help="print the commands and the grid size, run nothing")
    a = p.parse_args(argv)

    names = [x.strip() for x in a.instruments.split(",") if x.strip()]
    try:
        axes = engine_axes(a.engine, a.config)
    except Exception as exc:                                  # noqa: BLE001
        print(f"Could not read {a.engine}'s config: {exc}", file=sys.stderr)
        return 2

    # Build the overrides from what this engine ACTUALLY has. `--sl-modes` is
    # an `orb` concept; on an engine without it the flag is reported as
    # ignored rather than sent along to fail.
    over, ignored = {}, []
    sl = [x.strip() for x in a.sl_modes.split(",") if x.strip()]
    if "sl_modes" in axes:
        over["sl_modes"] = sl
    elif a.sl_modes != p.get_default("sl_modes"):
        ignored.append(f"--sl-modes ({a.engine} has no sl_modes axis)")
    if not a.breakeven and "breakevens" in axes:
        over["breakevens"] = ["off"]
    for pair in a.axes:
        axis, _, vals = pair.partition("=")
        axis = axis.strip()
        if axis not in axes:
            print(f"'{a.engine}' has no sweep axis '{axis}'.\n"
                  f"  Its axes are: {', '.join(sorted(axes))}", file=sys.stderr)
            return 2
        over[axis] = [v.strip() for v in vals.split(",") if v.strip()]

    per = 1
    for k, v in axes.items():
        per *= max(len(over.get(k, v)), 1)

    print("=" * 70)
    print("  PARAMETER SWEEP")
    print("=" * 70)
    print(f"  engine        {a.engine}")
    print(f"  instruments   {', '.join(names)}")
    print(f"  period        {a.start} .. {a.end}")
    for k, v in over.items():
        print(f"  {k:<14}{' '}{', '.join(str(x) for x in v)}")
    for msg in ignored:
        print(f"  IGNORED       {msg}")
    print(f"  axes          {', '.join(sorted(axes))}")
    print(f"  after sweep   " + ("rank axes, test both halves, write the HTML "
                                 "report" if a.analyse else "nothing"))

    print(f"\n  ~{per:,} configurations per instrument, "
          f"~{per * len(names):,} in total")
    print(f"  roughly {per * len(names) * 0.8 / 60:.0f} minutes on 20 cores\n")

    jobs = []
    for name in names:
        out = a.out.replace("{i}", name).replace("{e}", a.engine)
        cmd = [sys.executable, SWEEP, "--engine", a.engine,
               "--instruments", name,
               "--start", a.start, "--end", a.end,
               "--out", os.path.join(HERE, out)]
        for k, v in over.items():
            cmd += ["--set", f"{k}={','.join(str(x) for x in v)}"]
        if a.config:
            cmd += ["--config", a.config]
        if a.trades:
            cmd += ["--trades"]
        if a.resume:
            cmd += ["--resume"]
        if a.jobs:
            cmd += ["-j", str(a.jobs)]
        jobs.append((name, out, cmd))

    for name, out, cmd in jobs:
        print(f"  {name}: -> {out}")
        print(f"    {' '.join(x if ' ' not in x else repr(x) for x in cmd[1:])}\n")

    if a.dry_run:
        print("  Dry run — nothing executed.")
        return 0

    t0 = time.time()
    for k, (name, out, cmd) in enumerate(jobs, 1):
        print("=" * 70)
        print(f"  [{k}/{len(jobs)}] {name.upper()}   -> {out}")
        print("=" * 70, flush=True)
        rc = subprocess.call(cmd, cwd=HERE)
        if rc != 0:
            print(f"\n  {name} FAILED (exit {rc}). Stopping — the instruments "
                  f"before it are complete and on disk.\n"
                  f"  Re-run with --resume to continue from here.",
                  file=sys.stderr)
            return rc
        print(f"\n  {name} sweep done — "
              f"{(time.time() - t0) / 60:.1f} min elapsed\n", flush=True)

        # Rank, stress-test and report, per instrument, while it is fresh. A
        # sweep that finishes and leaves you a 3,888-row CSV has not finished
        # the job -- picking a configuration well is the part that decides
        # whether any of this was worth running.
        if a.analyse:
            rep = [sys.executable, os.path.join(_TOOLS, "reports",
                                                "sweep_report.py"),
                   "--in", os.path.join(HERE, out)]
            if a.halves:
                rep += ["--halves", str(a.halves), "--report"]
            if subprocess.call(rep, cwd=HERE) != 0:
                print(f"  ({name}: the ranking step failed — the sweep itself "
                      f"is fine, see {out}/_summary/all_results.csv)",
                      file=sys.stderr)

    print("=" * 70)
    print(f"  ALL DONE — {(time.time() - t0) / 60:.1f} minutes")
    for name, out, _ in jobs:
        print(f"    {name}: {os.path.join(out, '_summary', 'all_results.csv')}")
    if a.analyse:
        print(f"\n  Full HTML reports for the chosen configs are under "
              f"backtest/{a.engine}/<run-name>/")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
