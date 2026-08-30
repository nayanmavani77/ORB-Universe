"""Moved to `orb/reporting/optviz.py` — this file only forwards.

The module was grouped with the rest of the reports when the tree was
organised. Every `from orb.optviz import ...` in the project (and in any script
of yours) still works: this shim replaces ITSELF in `sys.modules` with the real
module, so `orb.optviz` and `orb.reporting.optviz` are the same object rather than
two copies that could drift apart.

Import the real path in new code:

    from orb.reporting.optviz import ...
"""
import sys as _sys

from .reporting import optviz as _real

_sys.modules[__name__] = _real
