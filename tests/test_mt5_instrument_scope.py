#!/usr/bin/env python3
"""MT5Broker must address the RIGHT SYMBOL for every call about a position.

The regression this locks down cost a live trade its take-profit.

`positions_get` is queried BY SYMBOL. `open_market` sent a gold order to
XAUUSD correctly, then looked the resulting position up with an UNSCOPED
`_my_positions()` — which asks the terminal for the run's DEFAULT symbol. On a
multi-instrument run the default is whichever symbol the connection opened on,
so the lookup asked about the index and found nothing. The position was open,
`_find_position` returned None, and the strategy logged "Position opened but
could not be selected - TP was NOT set."

`modify` had the same fault from the other end: it named `self.symbol` while
modifying a ticket that belongs to another symbol. That call is what sets the
TP, and what later moves the stop to break-even.

Run:  python tests/test_mt5_instrument_scope.py
"""
from __future__ import annotations

import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ==========================================================================
# a MetaTrader5 stand-in: only what MT5Broker touches
# ==========================================================================
class FakePos:
    def __init__(self, ticket, symbol, magic, volume=0.01, price_open=100.0):
        self.ticket = ticket
        self.symbol = symbol
        self.magic = magic
        self.volume = volume
        self.price_open = price_open
        self.type = 0                      # POSITION_TYPE_BUY
        self.time = 1_700_000_000
        self.sl = 0.0
        self.tp = 0.0
        self.comment = ""


class FakeResult:
    def __init__(self, order, retcode):
        self.order = order
        self.retcode = retcode
        self.comment = "done"


class FakeMT5(types.ModuleType):
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 2
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TIME_GTC = 0
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2
    POSITION_TYPE_BUY = 0
    TRADE_RETCODE_DONE = 10009

    def __init__(self):
        super().__init__("MetaTrader5")
        #: every position the terminal holds, across all symbols
        self.book = []
        #: every request order_send was given, in order
        self.sent = []
        #: which symbol each positions_get call asked about
        self.queried = []
        self.next_ticket = 5000

    # -- connection ----------------------------------------------------
    def initialize(self, **kwargs):
        return True

    def symbol_select(self, symbol, enable=True):
        return True

    def account_info(self):
        return None

    def last_error(self):
        return (0, "ok")

    def symbol_info(self, symbol):
        info = types.SimpleNamespace(
            digits=2, point=0.01, trade_tick_size=0.01, trade_tick_value=1.0,
            trade_stops_level=0, volume_min=0.01, volume_max=100.0,
            volume_step=0.01, filling_mode=1)
        return info

    def symbol_info_tick(self, symbol):
        return types.SimpleNamespace(ask=100.0, bid=99.9, time=1_700_000_000)

    # -- trading -------------------------------------------------------
    def positions_get(self, symbol=None, ticket=None):
        self.queried.append(symbol)
        return tuple(p for p in self.book if p.symbol == symbol)

    def order_send(self, request):
        self.sent.append(dict(request))
        if request["action"] == self.TRADE_ACTION_DEAL:
            self.next_ticket += 1
            self.book.append(FakePos(self.next_ticket, request["symbol"],
                                     request["magic"], request["volume"]))
            return FakeResult(self.next_ticket, self.TRADE_RETCODE_DONE)
        # SLTP
        for p in self.book:
            if p.ticket == int(request["position"]):
                p.sl, p.tp = request["sl"], request["tp"]
        return FakeResult(int(request["position"]), self.TRADE_RETCODE_DONE)


def build(default_symbol):
    """An MT5Broker wired to a fake terminal, with three instruments."""
    fake = FakeMT5()
    sys.modules["MetaTrader5"] = fake
    from orb.broker import MT5Broker
    from orb.config import MT5Config, SymbolSpec

    cfg = MT5Config()
    cfg.symbol = "PLACEHOLDER"
    cfg.dry_run = False
    spec = SymbolSpec()
    broker = MT5Broker(cfg, spec, {20260801, 20260823}, None,
                       default_symbol=default_symbol)
    for key, sym in (("gc", "XAUUSD"), ("es", "SP500.r"), ("nq", "NAS100.r")):
        broker.add_instrument(key, SymbolSpec(), sym)
    return broker, fake


FAILURES = []


def check(name, cond, detail=""):
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILURES.append(name)


# ==========================================================================
print(__doc__.splitlines()[0])
print()

# 1. THE REGRESSION -------------------------------------------------------
# The connection opened on the index; the order goes to gold.
broker, fake = build("NAS100.r")
ok, pos, err = broker.open_market(True, 0.01, 4600.0, "O | A | #1",
                                  magic=20260801, instrument="gc")
check("order was sent to the instrument's own symbol",
      fake.sent[0]["symbol"] == "XAUUSD", fake.sent[0]["symbol"])
check("the position it opened IS found", pos is not None, err)
check("found by its own symbol, not the default one",
      "XAUUSD" in fake.queried, fake.queried)
check("the found position carries its instrument",
      pos is not None and pos.instrument == "gc",
      getattr(pos, "instrument", "<none>"))

# 2. modify names the position's symbol ----------------------------------
ok2, err2 = broker.modify(pos, 4600.0, 4700.0)
sltp = [r for r in fake.sent if r["action"] == FakeMT5.TRADE_ACTION_SLTP][-1]
check("modify succeeded", ok2, err2)
check("modify named XAUUSD, not the default NAS100.r",
      sltp["symbol"] == "XAUUSD", sltp["symbol"])
check("the TP actually landed on the ticket",
      any(p.ticket == pos.ticket and p.tp == 4700.0 for p in fake.book))

# 3. the other direction: default is gold, order goes to the index --------
broker2, fake2 = build("XAUUSD")
ok3, pos3, err3 = broker2.open_market(True, 0.1, 29000.0, "O | A | #1",
                                      magic=20260823, instrument="nq")
check("index position found when the default is gold",
      pos3 is not None, err3)
broker2.modify(pos3, 29000.0, 29500.0)
sltp3 = [r for r in fake2.sent if r["action"] == FakeMT5.TRADE_ACTION_SLTP][-1]
check("modify named NAS100.r for the index ticket",
      sltp3["symbol"] == "NAS100.r", sltp3["symbol"])

# 4. two sessions on ONE symbol: each finds ITS OWN ------------------------
broker3, fake3 = build("XAUUSD")
_, pos_a, _ = broker3.open_market(True, 0.01, 4600.0, "A", magic=20260801,
                                  instrument="gc")
_, pos_b, _ = broker3.open_market(False, 0.01, 4700.0, "B", magic=20260823,
                                  instrument="gc")
check("the second session got its OWN ticket, not the first's",
      pos_a is not None and pos_b is not None
      and pos_a.ticket != pos_b.ticket,
      f"{getattr(pos_a,'ticket',None)} vs {getattr(pos_b,'ticket',None)}")
check("each position carries the magic that opened it",
      pos_b is not None and pos_b.magic == 20260823,
      getattr(pos_b, "magic", "<none>"))

# 5. the single-instrument shape is untouched -----------------------------
fake4 = FakeMT5()
sys.modules["MetaTrader5"] = fake4
from orb.broker import MT5Broker                                # noqa: E402
from orb.config import MT5Config, SymbolSpec                    # noqa: E402

cfg = MT5Config()
cfg.symbol = "XAUUSD"
cfg.dry_run = False
solo = MT5Broker(cfg, SymbolSpec(), 20260801, None)     # no instruments at all
_, pos5, err5 = solo.open_market(True, 0.01, 4600.0, "solo", magic=20260801)
check("one-symbol run still finds its position", pos5 is not None, err5)
solo.modify(pos5, 4600.0, 4700.0)
sltp5 = [r for r in fake4.sent if r["action"] == FakeMT5.TRADE_ACTION_SLTP][-1]
check("one-symbol run still names its symbol",
      sltp5["symbol"] == "XAUUSD", sltp5["symbol"])

print()
if FAILURES:
    print(f"{len(FAILURES)} check(s) FAILED: {', '.join(FAILURES)}")
    sys.exit(1)
print("all checks passed")
