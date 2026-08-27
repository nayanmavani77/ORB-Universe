#!/usr/bin/env python3
"""Live trading with ANY engine, or several at once — including those outside `orb/`.

    python run_live_all.py --engine orb,orb_reverse
    python run_live_all.py --engine pdh --dry-run
    python run_live_all.py --engine orb,orb_reverse,pdh --dry-run

Named for what it DOES, not for one engine: `--engine orb,orb_reverse` here
behaves exactly as `run_live.py` does.

WHY THIS EXISTS RATHER THAN A FLAG ON `run_live.py`
---------------------------------------------------
`pdh` lives in `pdh_engine/`, outside the `orb` package, and no ORB file names
it. That is the point: nothing in `orb/` was edited to make this engine exist,
so nothing about the ORB engines can have changed. The consequence is that
`run_live.py` cannot see `pdh` at all — it looks engines up in a list this
package is deliberately absent from.

So this script is the same runner with one extra line at the top: it imports
`pdh_engine`, which registers the engine, and then everything downstream works
exactly as it always has. `MultiEngine` gives each session its own strategy,
keyed by the `engine:` in its config, so the three run side by side on one
account with no more ceremony than that.

`run_live.py` still works and still behaves precisely as it does today. Use it
when you do not want pdh in the run; there is no way for it to appear by
accident.

Credentials come from .env, never from a flag or a config file:
  DATABENTO_API_KEY, MT5_LOGIN, MT5_PASSWORD, MT5_SERVER, MT5_TERMINAL_PATH
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pdh_engine                                        # noqa: E402,F401
from orb.cli import apply_options, build_parser          # noqa: E402
from orb.config import ENV_FILE, missing_secrets         # noqa: E402
from orb.live_trader import LiveTrader                   # noqa: E402
from pdh_engine.runner import (engines, merged_app,      # noqa: E402
                               parse_engines)

#: argparse destination for --engine. `orb/cli.py` derives every flag's dest
#: from its config path, so --engine (strategy.engine) lands here. Named once,
#: exactly as `run_live.py` does, so a path rename cannot break this silently.
ENGINE_DEST = "opt_strategy__engine"

EPILOG = """
examples:
  python run_live_all.py --engine orb,orb_reverse --dry-run
  python run_live_all.py --engine pdh --dry-run
  python run_live_all.py --engine orb,orb_reverse,pdh --dry-run
  python run_live_all.py --engine orb,pdh --show-config

Every engine's settings live in its own config.yaml:
  orb          orb/engines/orb/config.yaml
  orb_reverse  orb/engines/orb_reverse/config.yaml
  pdh          pdh_engine/config.yaml
"""


def main(argv=None) -> int:
    p = build_parser("run_live_all.py",
                     "Live trading with any engine, or several at once", EPILOG)
    g = p.add_argument_group("Live run")
    g.add_argument("--no-warmup", action="store_true",
                   help="skip the historical warm-up download")
    g.add_argument("--warmup-days", type=int, default=3,
                   help="days of history to preload (default 3). The pdh "
                        "engine needs at least 2 to have a prior day.")
    g.add_argument("--poll", type=float, default=1.0,
                   help="feed poll interval in seconds (default 1.0)")
    g.add_argument("--set", dest="overrides", action="append", default=[],
                   metavar="PATH=VALUE",
                   help="override any config field directly (repeatable)")
    g.add_argument("--show-config", action="store_true")
    g.add_argument("--quiet", action="store_true")
    a = p.parse_args(argv)

    try:
        names = parse_engines(getattr(a, ENGINE_DEST, None))
        cfg = merged_app(names)
        # `--engine` has already chosen the config file(s). Blank it so
        # apply_options does not stamp the raw string onto every session's
        # `engine` field — for a merged run that would be "orb,pdh", a name no
        # engine is registered under. Same reason `run_live.py` does it.
        setattr(a, ENGINE_DEST, None)
        cfg = apply_options(cfg, a)
        cfg.validate_sessions()
    except (ValueError, FileNotFoundError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if a.show_config:
        print(json.dumps(cfg.to_dict(), indent=2, default=str))

    print(f"  engines available here: {', '.join(engines())}", file=sys.stderr)
    for session in cfg.enabled_sessions():
        print(f"  session {(session.name or 'MAIN'):<14} [{session.engine}]  "
              f"{session.range_start}-{session.range_end} -> "
              f"{session.stop_time}  magic {session.magic}", file=sys.stderr)

    missing = missing_secrets(cfg, live=True)
    if missing:
        print(f"Missing credential(s): {', '.join(missing)}\n"
              f"They belong in {ENV_FILE} at the project root — copy "
              f".env.example to {ENV_FILE} and fill it in.", file=sys.stderr)
        return 2

    try:
        trader = LiveTrader(cfg)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if not a.no_warmup:
        # The pdh engine reads YESTERDAY's bars, so a one-day warm-up leaves it
        # with no level and every session skipped. Two is the minimum that can
        # work and three is the default; say so rather than let it look broken.
        if a.warmup_days < 2 and any(s.engine == "pdh"
                                     for s in cfg.enabled_sessions()):
            print("  NOTE: pdh needs at least --warmup-days 2 to have a prior "
                  "trading day to build its level from.", file=sys.stderr)
        trader.warmup(days=a.warmup_days)
    trader.run(poll_seconds=a.poll)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
