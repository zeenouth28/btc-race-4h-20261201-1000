"""Trend-rider for the make.fun btc-race-4h-20261201-1000 race (revision v5).

One asset (CBBTC/USDC), 1-minute bars, long only, $1,000 paper start. The bot
reads one closed bar per batch and answers with buy/sell orders that fill at the
next bar's open. Written from scratch for this entry; this revision fixes what
the v4 grade showed (net -$17.38 on the dev window): the dip sleeve bought a
slow bleed and the close-under-slow-EMA exit sold pullbacks that then
recovered, so both are gone. What is left is one slow trend mode:

- TREND RIDE: enter only when the trend is unambiguous — fast EMA (12) above
  slow EMA (48), the 60-bar return at least +60 bps, and the close above its
  60-bar mean. Scale in one $200 slice every 10 bars (up to 5 slices,
  $1,000) while the 60-bar return stays at or above +40 bps — the slow
  scale-in keeps the average entry from chasing a top. Exit only on a real
  reversal: 60-bar return at or under -60 bps, a take-profit (+10% over
  cost), a stop-loss (-4% under cost), or 400 bars held. Wide exits let a
  ride survive 1-minute noise; there is no dip buying and no short-window
  exit, because both whipsawed in the v4 grade.

Safety: after any exit, 3 bars of cooldown; an equity drawdown of 10% from the
peak flattens everything and halts trading for 30 bars. Sells empty the whole
position in one order (emptying is exempt from the minimum notional). Buys are
fixed $200 slices, never below the $100 minimum. Amounts go through the
vendored shim, which turns them into canonical u64 decimal strings on the
wire. No clock, no randomness, no environment reads: the same bars always
give the same orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- sizing ---
SLICE_UNITS = 200_000_000  # $200 per scale-in slice (min notional is $100)
MAX_SLICES = 5             # at most $1,000 deployed at once
MAX_SLIP_BPS = 150         # 1.5% past the close the order was decided on

# --- indicators ---
FAST_SPAN = 12
SLOW_SPAN = 48
MEAN_BARS = 60
HIST_BARS = 120            # closes kept, so a 60-bar return is always defined

# --- trend mode ---
ENTRY_R60_BPS = 60    # 60-bar return that opens a ride
SCALE_R60_BPS = 40    # 60-bar return that keeps adding slices
SCALE_GAP_BARS = 10   # bars between scale-in slices (slow: no chasing tops)
EXIT_R60_BPS = -60    # 60-bar return that ends a ride (wide: rides survive noise)
TP_BPS = 1000         # take profit: value 10% over cost
SL_BPS = -400         # stop loss: value 4% under cost
MAX_HOLD_BARS = 400

# --- risk control ---
COOLDOWN_BARS = 3     # quiet bars after any exit, to avoid whipsaw re-entry
DD_GUARD_BPS = -1000  # equity 10% under its peak: flatten and halt
DD_HALT_BARS = 30


class Ema:
    """Exponential moving average, seeded as the mean of its first span of closes."""

    def __init__(self, span):
        self.span = span
        self.warm = []
        self.value = None

    def push(self, close):
        if self.value is not None:
            self.value += (2.0 / (self.span + 1)) * (close - self.value)
            return
        self.warm.append(close)
        if len(self.warm) == self.span:
            self.value = sum(self.warm) / self.span



class Strategy:
    """Per-symbol state: closes, indicators, and the open position's bookkeeping."""

    def __init__(self):
        self.closes = []
        self.fast = Ema(FAST_SPAN)
        self.slow = Ema(SLOW_SPAN)
        self.mode = None        # "trend" | None
        self.slices = 0         # $200 slices currently deployed
        self.held_bars = 0
        self.bars_since_slice = 0
        self.cooldown = 0
        self.halt = 0
        self.equity_peak = 1_000_000_000  # $1,000 in quote units

    def push(self, close):
        self.closes.append(close)
        if len(self.closes) > HIST_BARS:
            self.closes.pop(0)
        self.fast.push(close)
        self.slow.push(close)

    def ret_bps(self, bars):
        """Return over the last `bars` closes, in basis points (float)."""
        if len(self.closes) <= bars:
            return None
        now = self.closes[-1]
        then = self.closes[-1 - bars]
        if then == 0:
            return None
        return (now - then) * 10000.0 / then

    def zscore(self):
        """How many standard deviations the close sits from its 60-bar mean."""
        if len(self.closes) < MEAN_BARS:
            return None
        window = self.closes[-MEAN_BARS:]
        mean = sum(window) / len(window)
        var = sum((c - mean) * (c - mean) for c in window) / len(window)
        std = var ** 0.5
        if std == 0:
            return None
        return (self.closes[-1] - mean) / std


STRAT = Strategy()


def sell_all(state):
    """One sell order emptying the whole position (emptying is exempt from min notional)."""
    held = state.positions.get(SYMBOL)
    if held is None:
        return None
    return {"side": "sell", "symbol": SYMBOL, "qty": held.qty,
            "max_slippage_bps": MAX_SLIP_BPS}


def buy_slice(state):
    """One $200 buy slice, or None when cash cannot fund a full minimum slice."""
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    size = SLICE_UNITS if state.cash >= SLICE_UNITS else state.cash
    if size < min_notional:
        return None
    return {"side": "buy", "symbol": SYMBOL, "notional_quote_units": size,
            "max_slippage_bps": MAX_SLIP_BPS}


def on_batch(state, batch):
    if state.warming_up:
        return []
    bar = state.latest.get(SYMBOL)
    if bar is None:
        return []
    close = int(bar["c"])
    STRAT.push(close)

    # --- drawdown guard: flatten and halt on a 10% equity drawdown ---
    if state.equity > STRAT.equity_peak:
        STRAT.equity_peak = state.equity
    if STRAT.halt > 0:
        STRAT.halt -= 1
        return []
    if (state.equity - STRAT.equity_peak) * 10000 <= DD_GUARD_BPS * STRAT.equity_peak:
        orders = []
        s = sell_all(state)
        if s is not None:
            orders.append(s)
        STRAT.mode = None
        STRAT.slices = 0
        STRAT.held_bars = 0
        STRAT.bars_since_slice = 0
        STRAT.halt = DD_HALT_BARS
        return orders

    held = state.positions.get(SYMBOL)
    r60 = STRAT.ret_bps(60)
    orders = []

    if held is not None:
        STRAT.held_bars += 1
        STRAT.bars_since_slice += 1
        value = state.value(SYMBOL, held.qty)
        cost = held.cost
        # value/cost in bps, exact integer cross-multiplication where it matters
        up_bps = (value - cost) * 10000 // cost if cost > 0 else 0
        exit_now = False
        # trend mode: wide exits only — no short-window exit, it whipsaws
        if up_bps >= TP_BPS or up_bps <= SL_BPS:
            exit_now = True
        elif r60 is not None and r60 <= EXIT_R60_BPS:
            exit_now = True
        elif STRAT.held_bars >= MAX_HOLD_BARS:
            exit_now = True
        if exit_now:
            s = sell_all(state)
            if s is not None:
                orders.append(s)
            STRAT.mode = None
            STRAT.slices = 0
            STRAT.held_bars = 0
            STRAT.bars_since_slice = 0
            STRAT.cooldown = COOLDOWN_BARS
            return orders
        # still riding: scale in one more slice while the 60-bar return holds up
        if (STRAT.mode == "trend" and r60 is not None and r60 >= SCALE_R60_BPS
                and STRAT.slices < MAX_SLICES
                and STRAT.bars_since_slice >= SCALE_GAP_BARS):
            b = buy_slice(state)
            if b is not None:
                orders.append(b)
                STRAT.slices += 1
                STRAT.bars_since_slice = 0
        return orders

    # --- flat: look for an entry ---
    if STRAT.cooldown > 0:
        STRAT.cooldown -= 1
        return []
    STRAT.held_bars = 0
    STRAT.bars_since_slice = 0
    fast = STRAT.fast.value
    slow = STRAT.slow.value
    z = STRAT.zscore()
    if (fast is not None and slow is not None and fast > slow
            and r60 is not None and r60 >= ENTRY_R60_BPS
            and z is not None and z >= 0):
        b = buy_slice(state)
        if b is not None:
            orders.append(b)
            STRAT.mode = "trend"
            STRAT.slices = 1
        return orders
    return orders


makefun_bars.run(on_batch)
