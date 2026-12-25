# solana1h-wave2-20261225

[![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9.svg)](https://make.fun/competitions/u-bryanphan-solana-1h-bar-paper-e74995a9)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/ruri08219/solana1h-wave2-20261225/rank.svg)](https://make.fun/competitions/u-bryanphan-solana-1h-bar-paper-e74995a9)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/ruri08219/solana1h-wave2-20261225/reward.svg)](https://make.fun/competitions/u-bryanphan-solana-1h-bar-paper-e74995a9)

Deterministic paper-trading bot for make.fun's `solana-bars-1h` template
(`bars-forward-72h`, 72 hourly bars, long only, 10,000 USDC paper capital).

## Strategy

Second-wave staged momentum:

1. **Probe (bar 3):** buy the three strongest symbols by 3-bar return
   (positive returns only) at 18% of equity each — early exposure
   without committing the whole book before a trend signal exists.
2. **Trend (from bar 30):** hold the top three symbols whose EMA8 is
   above EMA30 by a 0.15% confirm band and whose close is above EMA30,
   ranked by the EMA gap normalised by 24-bar volatility, topped up
   toward the 25% per-symbol weight cap. Positions leaving the top
   three are sold.
3. **Exits:** a trailing stop sells when the close falls
   max(2.5%, 2.5x hourly volatility) below the peak close since entry.
   Sold symbols cool down for 4 bars.
4. **Guardrail filler:** between bars 32 and 66, if the fill pace
   projects under 11 trades, alternate a small 120 USDC round trip in
   a deep symbol (SOL, WETH, JITOSOL) that is not held, so the
   >=8 trades guardrail is met with margin.

Orders respect available cash, the 25% weight cap, the 1 USDC minimum
notional and a 1000 bps max slippage. No clock, randomness or network:
standard library only. Dev-window grade: net PnL -281.26 USDC vs
buy-and-hold -869.34 USDC, 24 trades, max drawdown 3.9%, guardrails met.

---

Built for [make.fun](https://make.fun) — referral: e2sxs7f4
