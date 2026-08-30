"""Where the repository root is, found rather than counted.

Every script under `tools/` needs the repo on `sys.path` before it can
`import orb`. They all used to work that out by counting directories up from
their own file:

    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

which is correct only while the script sits exactly one folder below the root.
The moment a script moves into `tools/optimizer/` that expression points at
`tools/`, and the failure is not a clean one — `sys.path` is silently wrong,
`import orb` fails, and the traceback blames the import rather than the move.
The same counting bug hit `orb/optimizer/optimize.py` when the plan file
suddenly resolved to `orb/optimize.yaml`.

So the root is FOUND: walk up until a directory contains the `orb` package.
That answer does not change when a script moves, however deep it goes.

    import os, sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from _repo import ROOT
    sys.path.insert(0, ROOT)
"""
from __future__ import annotations

import os

#: the marker that identifies the root: the package everything imports
MARKER = "orb"


def find_root(start: str) -> str:
    """The nearest directory at or above `start` that holds the `orb` package."""
    here = os.path.dirname(os.path.abspath(start))
    while True:
        if os.path.isdir(os.path.join(here, MARKER)):
            return here
        parent = os.path.dirname(here)
        if parent == here:                      # reached the filesystem root
            raise RuntimeError(
                f"cannot find the repository root above {start!r}: no folder "
                f"on the way up contains a {MARKER!r} directory.")
        here = parent


#: the repository root, resolved once at import
ROOT = find_root(__file__)
