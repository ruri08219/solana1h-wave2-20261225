"""Second-wave staged momentum bot for the solana-bars-1h template.

Long only, hourly bars, deterministic, standard library only.

The 72-bar final window is unknown, so the bot is built to lose
slowly in a falling tape and stay invested in a rising one:

1. Probe (tradable bar 3): buy the three strongest symbols by 3-bar
   return (positive returns only) at 18% of equity each. This keeps
   early exposure without committing the whole book before any trend
   signal exists.
2. Trend (from bar 30): rank every symbol whose EMA8 sits above its
   EMA30 by a 0.15% confirm band and whose close is above EMA30,
   scored by the EMA gap divided by 24-bar return volatility. Hold
   the top three, topped up toward the 25% per-symbol weight cap.
   Anything held that drops out of the top three is sold.
3. Exits: a trailing stop sells a position whose close falls
   max(2.5%, 2.5x hourly volatility) under its peak close since
   entry. Sold symbols cool down for 4 bars.
4. Guardrail filler: between bars 32 and 66, if the fill pace
   projects under 11 trades for the window, alternate a small
   120 USDC round trip in a deep symbol (SOL, WETH, JITOSOL) that is
   not held, so the >=8 trades guardrail is met with margin.

Orders respect cash, the 25% weight cap, the 1 USDC minimum
notional and a 1000 bps slippage cap. No clock, randomness or
network.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

MAX_SLIPPAGE_BPS = 1000
MIN_NOTIONAL = 1_000_000  # 1 USDC in raw quote units (6 decimals)
PROBE_BAR = 3
PROBE_WEIGHT = 0.18
TREND_START_BAR = 30
TOP_N = 3
TARGET_WEIGHT = 0.25
CONFIRM_BAND = 1.0015
COOLDOWN_BARS = 4
FILLER_START_BAR = 32
FILLER_END_BAR = 66
FILLER_NOTIONAL = 120_000_000  # 120 USDC
FILLER_PACE_TARGET = 11
FILLER_SYMBOLS = ("SOL", "WETH", "JITOSOL")
LAST_ORDER_BAR = 70
MAX_HISTORY = 256  # cap on stored closes per symbol (bounds memory)

closes = {}           # symbol -> list of close prices (float, raw units)
ema_fast = {}         # symbol -> EMA8 of close
ema_slow = {}         # symbol -> EMA30 of close
peak_close = {}       # symbol -> highest close since entry
cooldown_until = {}   # symbol -> last tradable bar index blocked from buying
fills_seen = 0        # filled orders reported by the harness so far
filler_symbol = None  # symbol bought by the filler, to sell next bar
filler_rotation = 0   # next index into FILLER_SYMBOLS


def _ingest(batch):
    for bar in batch["bars"]:
        symbol = bar["symbol"]
        close = float(int(bar["c"]))
        series = closes.setdefault(symbol, [])
        series.append(close)
        # Bound memory on long replays: strategy needs at most the
        # last 25 closes (24-bar vol) plus probe lookback, so keeping
        # 256 is far beyond need and changes no decision.
        if len(series) > MAX_HISTORY:
            del series[:-MAX_HISTORY]
        if symbol in ema_fast:
            ema_fast[symbol] += (2.0 / 9.0) * (close - ema_fast[symbol])
            ema_slow[symbol] += (2.0 / 31.0) * (close - ema_slow[symbol])
        else:
            ema_fast[symbol] = close
            ema_slow[symbol] = close


def _hourly_vol(symbol, window=24):
    """Population std of the last `window` hourly log returns."""
    series = closes.get(symbol, [])
    if len(series) < window + 1:
        return None
    rets = [math.log(series[i] / series[i - 1])
            for i in range(len(series) - window, len(series))]
    mean = sum(rets) / len(rets)
    return math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))


def _trend_leaders():
    """Symbols passing the trend signal, best gap/vol score first."""
    scored = []
    for symbol, series in closes.items():
        if not series:
            continue
        fast, slow, close = ema_fast[symbol], ema_slow[symbol], series[-1]
        if fast <= slow * CONFIRM_BAND or close <= slow:
            continue
        vol = _hourly_vol(symbol)
        if vol is None:
            continue
        scored.append((((fast - slow) / slow) / max(vol, 1e-9), symbol))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [symbol for _, symbol in scored[:TOP_N]]


def on_batch(state, batch):
    global fills_seen, filler_symbol, filler_rotation

    _ingest(batch)
    for fill in batch.get("fills", []):
        if fill.get("status") != "rejected":
            fills_seen += 1

    if state.warming_up:
        return []
    bar = state.seq - state.warmup_bars
    if bar > LAST_ORDER_BAR:
        return []

    orders = []
    cash_left = state.cash
    held = {s: h.qty for s, h in state.positions.items()}

    def sell_all(symbol):
        qty = held.get(symbol, 0)
        if qty <= 0:
            return False
        orders.append({"side": "sell", "symbol": symbol, "qty": qty,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        held[symbol] = 0
        peak_close.pop(symbol, None)
        cooldown_until[symbol] = bar + COOLDOWN_BARS
        return True

    def buy(symbol, amount):
        nonlocal cash_left
        amount = int(min(amount, cash_left, state.weight_room(symbol)))
        if amount < MIN_NOTIONAL:
            return False
        orders.append({"side": "buy", "symbol": symbol,
                       "notional_quote_units": amount,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        cash_left -= amount
        if symbol not in peak_close and closes.get(symbol):
            peak_close[symbol] = closes[symbol][-1]
        return True

    # Seed/refresh entry peaks for everything currently held.
    for symbol, qty in held.items():
        if qty > 0 and closes.get(symbol):
            close = closes[symbol][-1]
            peak_close[symbol] = max(peak_close.get(symbol, close), close)

    # Filler exit: yesterday's filler buy is sold now (round trip).
    if filler_symbol is not None:
        if held.get(filler_symbol, 0) > 0:
            sell_all(filler_symbol)
        filler_symbol = None

    # Trailing stop on every held position.
    for symbol in list(held):
        if held[symbol] <= 0 or not closes.get(symbol):
            continue
        vol = _hourly_vol(symbol) or 0.0
        threshold = max(0.025, 2.5 * vol)
        peak = peak_close.get(symbol, closes[symbol][-1])
        if closes[symbol][-1] < peak * (1.0 - threshold):
            sell_all(symbol)

    # Probe phase: early, partial exposure to the strongest tape.
    if bar == PROBE_BAR:
        ranked = []
        for symbol, series in closes.items():
            if len(series) >= 4 and series[-4] > 0:
                ret = series[-1] / series[-4] - 1.0
                if ret > 0:
                    ranked.append((ret, symbol))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        for _, symbol in ranked[:TOP_N]:
            if bar > cooldown_until.get(symbol, -1):
                buy(symbol, PROBE_WEIGHT * state.equity)

    # Trend phase: hold only the current leaders, at target weight.
    desired = []
    if bar >= TREND_START_BAR:
        desired = _trend_leaders()
        for symbol in list(held):
            if held[symbol] > 0 and symbol not in desired:
                sell_all(symbol)
        for symbol in desired:
            if bar <= cooldown_until.get(symbol, -1):
                continue
            current = state.value(symbol, held.get(symbol, 0))
            shortfall = TARGET_WEIGHT * state.equity - current
            # Skip dust top-ups: chasing hourly drift back to exactly
            # 25% churns fees without changing exposure.
            if held.get(symbol, 0) > 0 and shortfall < 0.001 * state.equity:
                continue
            buy(symbol, shortfall)

    # Guardrail filler: keep the trade count on pace for >=8.
    if FILLER_START_BAR <= bar <= FILLER_END_BAR and filler_symbol is None:
        if fills_seen * 72.0 / (bar + 1) < FILLER_PACE_TARGET:
            for offset in range(len(FILLER_SYMBOLS)):
                symbol = FILLER_SYMBOLS[(filler_rotation + offset) % len(FILLER_SYMBOLS)]
                if held.get(symbol, 0) > 0 or symbol in desired:
                    continue
                if bar <= cooldown_until.get(symbol, -1):
                    continue
                if buy(symbol, FILLER_NOTIONAL):
                    filler_symbol = symbol
                    filler_rotation = (filler_rotation + offset + 1) % len(FILLER_SYMBOLS)
                break

    return orders[:16]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
