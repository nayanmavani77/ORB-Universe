"""How `pdh` reaches the tooling without a single ORB file being edited.

THE ONE THING THAT DOES NOT WORK BY ITSELF
------------------------------------------
`orb.registry.register()` is public, so importing this package is all it takes
for the name `pdh` to exist. But `orb.runconfig.config_path()` looks for a
config at `orb/engines/<name>/config.yaml`, and this engine's config lives
here, outside `orb/`. So `RunConfig.load("pdh")` cannot find it.

`RunConfig.load(engine, path)` already accepts an explicit path — public API,
no patching — so the fix is to supply it. `load_configs()` below does exactly
that and nothing else.

WHAT THIS DELIBERATELY DOES NOT DO
----------------------------------
It does not rebind `orb.runconfig.config_path`. A module-global patch is what
this codebase already removed once: three copies of a monkey-patched strategy
class, process-wide, which made two engines impossible to run together. Doing
the same thing to a path lookup would be the same mistake in a smaller coat.

The cost of doing it properly is that the pdh runners carry their own copy of
the argument-to-config glue — about sixty lines, mirroring `run_live.py` and
`tools/backtest.py`. That is the price of not touching them, and it is cheap.
"""
from __future__ import annotations

import os
from typing import List, Sequence

from orb.config import AppConfig
from orb.runconfig import RunConfig, available, merge

from . import NAME

#: this package's own config, the complete configuration for the engine
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "config.yaml")


def engines() -> List[str]:
    """Every engine these runners can load — the built-ins plus this one."""
    return sorted(set(available()) | {NAME})


def load_configs(names: Sequence[str]) -> List[RunConfig]:
    """One `RunConfig` per named engine, in the order given.

    Identical to `RunConfig.load_many` except that `pdh` is told where its own
    config file is.
    """
    out = []
    for name in names:
        key = str(name).strip().lower()
        out.append(RunConfig.load(key, CONFIG_PATH if key == NAME else None))
    return out


def merged_app(names: Sequence[str]) -> AppConfig:
    """The sessions of every named engine, on one account.

    `merge` raises if the blocks a run has only one of — instrument, data,
    account, clock — disagree between the files, which is what stops two
    engines being run together against configs that describe different markets.
    """
    configs = load_configs(names)
    if len(configs) == 1:
        return configs[0].app_config()
    return merge(configs)


def parse_engines(raw: str, default: str = NAME) -> List[str]:
    """"orb,orb_reverse,pdh" -> a checked list of engine names."""
    names = [e.strip().lower() for e in str(raw or "").split(",") if e.strip()]
    if not names:
        names = [default]
    known = engines()
    unknown = [n for n in names if n not in known]
    if unknown:
        raise SystemExit(
            f"Unknown engine(s): {', '.join(unknown)}. "
            f"Available here: {', '.join(known)}.")
    seen, ordered = set(), []
    for n in names:                      # keep order, drop repeats
        if n not in seen:
            seen.add(n)
            ordered.append(n)
    return ordered
