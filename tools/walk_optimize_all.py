#!/usr/bin/env python3
"""Moved to `tools/optimizer/walk_optimize_all.py`. This file only forwards to it.

Kept at the old path so the command you already type keeps working:

    python tools/walk_optimize_all.py          still runs it
    python tools/optimizer/walk_optimize_all.py    is where the script actually lives now

This is a LAUNCHER, not a module to import by name: `import walk_optimize_all`
would find this file rather than the real one and get a circular import.
Import `tools/optimizer/walk_optimize_all.py` if you want its functions.

It IMPORTS the real script and calls its `main()` rather than re-running the
file. That distinction matters for the tools that use a process pool: a worker
is a fresh interpreter that re-imports this forwarder, which puts the real
module back on the path under its own name, so the functions the parent
pickled are found where the pickle says they are. A forwarder that exec'd the
file instead would hand the worker a `__main__` with no such functions in it.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "optimizer"))

from walk_optimize_all import main                    # noqa: E402

if __name__ == "__main__":
    print("note: this script now lives at tools/optimizer/walk_optimize_all.py",
          file=sys.stderr)
    raise SystemExit(main())
