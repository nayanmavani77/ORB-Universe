#!/usr/bin/env python3
"""Moved to `tools/dev/gen_cli_docs.py`. This file only forwards to it.

Kept at the old path so the command you already type keeps working:

    python tools/gen_cli_docs.py          still runs it
    python tools/dev/gen_cli_docs.py    is where the script actually lives now

This is a LAUNCHER, not a module to import by name: `import gen_cli_docs`
would find this file rather than the real one and get a circular import.
Import `tools/dev/gen_cli_docs.py` if you want its functions.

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
                                "dev"))

from gen_cli_docs import main                    # noqa: E402

if __name__ == "__main__":
    print("note: this script now lives at tools/dev/gen_cli_docs.py",
          file=sys.stderr)
    raise SystemExit(main())
