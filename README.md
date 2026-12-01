# BTC scalp race — snapback + trend-rider bot

Entry for make.fun campaign `btc-race-4h-20261201-1000` ($100, deadline
2 Dec 2026 17:00 WIB). Trades cbBTC/USDC on 1-minute bars, long only,
$1,000 paper start, via the `agent-fun/bars-replay/v1` protocol.

## Strategy (see `main.py`)

- **Trend ride:** fast EMA(5) above slow EMA(13) and a 4-bar return of
  +18 bps or more opens a position, scaling in one $120 slice per bar
  (max 8 slices). Exit on a 4-bar return at or under -15 bps, an EMA
  cross back down, +2.5% take-profit, -1.5% stop-loss, or 45 bars held.
- **Snapback dip sleeve:** close 2σ below its 40-bar mean with RSI(10)
  under 35 buys one $120 slice; exit on mean reversion, +30 bps,
  -50 bps, or 30 bars held.
- **Risk:** 2-bar cooldown after any exit; an 8% equity drawdown from
  the peak flattens everything and halts trading for 40 bars.
- **Protocol safety:** sells always empty the whole position in one
  order; buys are fixed $120 slices (minimum notional is $100); amounts
  are integers turned into canonical u64 decimal strings by the vendored
  shim. No clock, no randomness, no environment reads — deterministic.

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — byte-for-byte copy of the kit's Python SDK
  shim (`sdk/makefun_bars.py`).
- `LICENSE` — MIT (from `makefun init`).
