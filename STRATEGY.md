# STRATEGY.md — btc-ledger-bot

## Idea in one paragraph

Trade rarely, only with a confirmed trend, and never give back much. The bot
is a slow EMA trend follower on each asset's BTC-quoted log price: it buys
about a third of total holdings when the fast EMA (12 candles = 3h) sits
clearly above the slow EMA (24 candles = 6h), holds through noise, and exits
only when the trend reverses or price falls 6% below its peak since entry. A
portfolio-level brake exits everything if total equity ever falls 3% below its
running peak. In the practice window this produced 3 trades and no exits; in a
time-reversed (downtrend) stress window it produced 0 trades and kept exactly
1 BTC. The score rewards low drawdown as much as final BTC, so the design
spends its risk budget on not losing rather than on chasing every move.

## How it decides, per candle line

For each asset (ETH, SOL, RAY) it keeps:

- **EMAs of the log close**: fast span 12, slow span 24, seeded at the first
  close seen. `edge = (fast − slow) × 1000` in per-mille.
- **Position state**: quantity held, latest close, any order waiting to fill,
  highest log close since entry (`peak`), and a cooldown counter.
- **An exact mirror of the replay engine's books**: BTC balance and quantities
  in integer pBTC / 1e-12 units, with the same floor divisions, the same 0.3%
  fee, and fills at the next candle's open. The mirror was verified to match
  the engine's equity exactly on every step of the practice window. It is what
  makes position sizing and the drawdown brake exact instead of approximate.

Decision order on each line:

1. **Resolve the pending order** for this asset: it filled at this candle's
   open if this is the very next step after it was decided, otherwise it was
   rejected (no candle) and is dropped.
2. **Update the signal**: EMAs, peak, cooldown.
3. **Portfolio brake**: if equity ≤ 97% of its running peak, exit every held
   position (sell 100%, one order per line as lines arrive) and stop entering
   until flat. After a trip the brake re-arms 1.5% below the trip level, so a
   later re-entry can trip again only after a further fall.
4. **Exit** a held position when price falls 6% below its peak since entry
   (trailing stop) or the EMA edge turns ≤ −6 per-mille (trend reversal).
   Exits sell 100% and start a 4-candle cooldown for that asset.
5. **Enter** when not held, no order pending, cooldown over, and edge ≥ +6
   per-mille. Size is 34% of total holdings, capped by the BTC actually
   available (balance less spends of buys still waiting to fill), so three
   assets deploying in turn end up near 34/34/32 and never overdraw. Below
   20% affordable it holds (the minimum trade size).

Nothing else trades. No randomness anywhere: the same candles always give the
same decisions (verified: two full practice runs, 864 lines each, byte-identical).

## Why these parameters

- **15-minute candles are noisy** (per-candle volatility ≈ 0.3–0.5%, return
  autocorrelation slightly negative). The kit's momentum baseline buys every
  up candle and sells every down candle: 440 trades, −21% final BTC, 21%
  drawdown, practice score 0.621 BTC. Fast signals just pay the 0.3% fee to
  whipsaw.
- **Slow confirmation filters the noise.** An edge threshold of 6 per-mille
  (≈ 2× the typical 15-minute move, sustained across the EMA spans) entered
  only 3 times in 288 steps. A threshold of 5 entered the same 3 times on
  practice but also traded in the reversed downtrend window (score 0.972
  there); 6 did not trade at all there (score 1.000). 8 and 10 entered later
  and scored lower on practice (1.027, 1.009). 6 is the robust middle.
- **A wide trailing stop (6%)** never fired on practice — it is a safety net
  for the unseen final window, not a fitted trigger. Tighter stops (2–4%)
  fired on noise in the flat first half of practice and cost 2–5% of score.
- **Full exits, not partials**: with a 0.3% fee and a 1-candle fill lag,
  scaling out adds trades without adding protection; the trailing stop and
  the brake already cap the loss.

## What it does not do

- No leverage, no shorting, no betting, no market orders beyond the protocol's
  buy/sell/hold decisions. Paper money only; the entry fee is $0.
- No network, no files, no clock, no randomness. It reads only stdin and
  writes only one JSON decision per line, then exits at EOF.
- It does not predict prices and does not fit the practice window's levels:
  every parameter is a round number chosen for noise tolerance, and the
  strategy was checked on both halves of practice and on a time-reversed
  window (see below), not tuned to a single number.

## Verification (local replay, exact integer engine ported from the kit)

| Window | Score (BTC) | Final BTC | Worst drawdown | Trades |
|---|---|---|---|---|
| Practice 2026-12-01–04 (full) | **1.0388** | 1.0594 | 1.95% | 3 |
| Practice first half (flat) | 0.9874 | — | — | — |
| Practice second half (uptrend) | 1.0351 | — | — | — |
| Time-reversed practice (downtrend) | 1.0000 | 1.0000 | 0% | 0 |
| Down-then-up mix | 1.0362 | — | — | — |

Kit momentum baseline on practice: score **0.6209 BTC** (final 0.7880,
drawdown 21.20%, 440 trades). Buy-and-hold (34/33/33, never sell) on
practice: 1.0552 — slightly higher, but it scores 0.8216 on the reversed
window, where this bot scores 1.0000 by not trading. The final window is
unseen future data; this bot trades the upside-capture of buy-and-hold for
downside protection, which is the better expected score across regimes.

Risks: if the final window trends up from the very first candles, the bot
enters a few candles late (EMA confirmation lag) and captures slightly less
than buy-and-hold. If it chops flat for 3 days, entries made on brief
trend confirmations can still lose ~1–2% to fees and noise, as the flat
first half of practice shows. The brake and trailing stop bound the loss,
they do not remove it.
