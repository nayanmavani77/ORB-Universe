"""Moved to `orb/optimizer/walkforward.py` — this file only forwards.

The module was grouped with the rest of the optimiser when the tree was
organised. Every `from orb.walkforward import ...` in the project (and in any script
of yours) still works: this shim replaces ITSELF in `sys.modules` with the real
module, so `orb.walkforward` and `orb.optimizer.walkforward` are the same object rather than
two copies that could drift apart.

Import the real path in new code:

    from orb.optimizer.walkforward import ...
"""
import sys as _sys

from .optimizer import walkforward as _real

_sys.modules[__name__] = _real
