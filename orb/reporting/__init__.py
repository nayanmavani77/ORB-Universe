"""Every HTML page and table the project writes.

    report.py            one backtest: equity, trades, the questions that
                         decide whether to trade it
    optviz.py            the look the optimiser pages share — stylesheet,
                         charts, tables, light and dark
    optreport.py         a GRID: the distribution, what each setting was worth
    wfreport.py          a WALK-FORWARD: the controls it had to beat, the
                         window record, what settled and what did not
    portfolioreport.py   several walks on ONE account: apart vs together

Reporting only. Nothing in this package computes a trade; every figure comes
from `orb.reporting.report.compute_stats`, so two pages describing the same
account cannot disagree about it.
"""
