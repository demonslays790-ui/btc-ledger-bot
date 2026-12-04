# Strategy

The bot trades ETH, SOL and RAY against BTC over 288 fifteen-minute candles. It starts with 1.0 BTC of paper
money, pays a 0.3% fee on every fill, and is scored on its final BTC times one minus its worst drawdown. That
product shapes everything below: a deep drawdown taxes every BTC the bot makes, so the bot is built
drawdown-first — it would rather sit in BTC through a doubtful market than hold an asset through a slide.

## The one-paragraph version

For each asset the bot keeps the candle closes and two moving averages of them, a fast one (10 candles) and a
slow one (96 candles, a full day). It buys only when the trend and the momentum agree: the close above the slow
average, the fast average above the slow one, and the close at least 0.12% above the close 12 candles (3 hours)
ago. The buy's size — a percent of total holdings, the `pct` of the buy decision — grows with momentum from 35%
toward 65%, shrinks when the asset's recent per-candle volatility runs hot, and is capped by the BTC actually
free and by an 80% cap on total exposure. It sells the whole position (`{"action":"sell","pct":100}`) when the
trend breaks, when the close falls 0.9% under the position's highest close (a trailing stop), or when the whole
portfolio's equity sags 1% under its peak (a one-shot brake: it flattens everything and holds BTC for the
rest of the window). When no signal fires, the answer is `{"action":"hold"}`.

## Why so selective

Three facts of this market drive the design:

1. **The fee punishes churn.** Every round trip costs about 0.6% of the traded amount in fees alone. The kit's
   momentum baseline, which trades on almost every candle, fills 440 trades on the practice window and finishes
   at 0.62 of its score. This bot filled 10 trades on the same window.
2. **The drawdown factor punishes exposure.** Score = final BTC × (1 − worst drawdown), and the equity curve is
   marked at every step's closes, so a position held through a 5% slide costs about 5% of the final score even
   if it later recovers. Small positions, fast stops and the portfolio brake all exist to keep that factor near 1.
3. **Doing nothing scores exactly 1.0 but wins nothing.** A bot that only holds keeps its 1 BTC with no
   drawdown, yet ranks below every entry that traded. The bot must trade — so it trades only where a day-long
   trend and a 3-hour momentum reading agree, the strongest confirmation this candle feed offers.

## The rules it follows, in order

On each candle line for an asset, the bot first settles its own ledger replica: an order it decided on the
asset's previous candle fills at this candle's open (or is dropped when this candle is more than one step
later, as the replay rejects it). It tracks the BTC balance, the quantity held, the latest closes and the
equity peak with exact integer arithmetic — no float ever touches a price, a size or a balance — so its two
graded runs decide identically on every line.

Then, for that asset:

1. **Brake.** If total holdings have fallen 1% or more under their peak, sell the position if one is held,
   and place no buy again this window. The brake is one-shot on purpose: in the recorded window and in
   bootstrapped, time-reversed and shuffled resamples of it, every re-entry rule tried after a
   portfolio-level sag (fixed or escalating sit-outs) finished below never re-entering, in every regime —
   once this system's equity has sagged 1%, the market ahead of it has been hostile to its entries.
2. **One order at a time.** While an order for the asset waits to fill, hold.
3. **Exit (holding).** Sell 100% when the trailing stop trips (the close 0.9% under the position's peak close),
   or, after a 3-candle minimum hold, when the trend breaks (the close under the slow average, or the fast
   average under the slow one).
4. **Entry (flat).** Buy when all of these hold: the window is not in its last 20 steps; the asset was not sold
   within the last 2 candles; at least 98 candles of history exist; the trend is up; momentum over 12 candles
   is at least +0.12%. Size: 35% of total holdings plus a momentum share up to 65% at +1.5% momentum, scaled
   down by volatility above 0.45% per candle, then capped so all positions stay under 80% of holdings and the
   spend stays under 97% of the free BTC. A sized buy under the market's 20% minimum is skipped: hold.

## What it deliberately does not do

- **No shorting and no leverage** — the market offers neither; every position is bought with BTC on hand.
- **No partial sells.** A sell is always the whole position: partial exits pay the same fee rate, complicate
  the replica, and leave a stub exposed to the drawdown factor.
- **No averaging down.** A second buy in an asset it already holds is never placed; adds would grow exposure
  exactly when the drawdown factor is most at risk.
- **No end-of-window gambles.** No fresh buy after step 268 of 288: a late position has no time to earn back
  its entry fee and the closing sale's fee.

## Files

- `main.py` — the bot (Python 3, standard library only). It reads candle lines on stdin and answers one
  decision line per candle on stdout.
- `backtest.py` — the local grader: an exact replica of the harness's ledger engine and dataset builder, the
  practice-window score, the kit baselines' scores, bootstrapped stress windows and the parameter search.
- `TUNING.md` — how the parameters above were chosen, and the scores they earned.
