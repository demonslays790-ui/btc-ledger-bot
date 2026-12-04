# Tuning record

## Method

`backtest.py` reimplements the harness's ledger engine and BTC-quoting exactly (integer arithmetic, the same
floors), so its practice score is the score the server records for the practice window, to the pBTC. The kit's
own `grade-local` agrees (see the final numbers below).

One recorded window is one market path, and parameters fitted to it alone would be overfit. So every candidate
was also scored on bootstrapped windows: joint 24-step blocks of the four recorded USD series (BTC, ETH, SOL,
RAY move together, as recorded) resampled with replacement into fresh 288-step windows. The search objective
was the **median** score across the practice window plus 8 bootstraps; final validation used 32 fresh
bootstraps the search never saw.

## The search

Three rounds of coordinate descent (one parameter at a time, keeping the best median), each on a fresh set of
bootstrap seeds:

| round | seeds | median | practice | worst window |
|---|---|---|---|---|
| start (hand-set) | 0–7 | 0.9527 | 0.9494 | 0.8358 |
| 1 | 0–7 | 0.9665 | 0.9649 | 0.9368 |
| 2 | 0–7 | 0.9804 | 0.9777 | 0.9674 |
| 3 | 100–107 (fresh) | 0.9803 | 0.9777 | 0.9076 |

What the search kept choosing, round after round: a **slower trend line** (slow average 32 → 96 candles),
a **tighter portfolio brake** (2.2% → 1.0% drawdown), a **shorter minimum hold** (6 → 3 candles) and **larger
sizes when a strong trend does confirm** (max buy 55% → 65%). The market in the recorded window fell against
BTC, and the search's verdict matches the strategy's premise: trade rarely, only on a day-long uptrend, and
leave at the first sag.

## Final parameters

FAST 10, SLOW 96, ROC 12, VOLW 24, MOM_MIN_BPS 12, MOM_FULL_BPS 150, BASE_PCT 35, MAX_PCT 65,
TARGET_VOL_BPS 45, MAX_EXPOSURE_BPS 8000, TRAIL_BPS 90, BRAKE_BPS 100,
REBUY_COOLDOWN 2, MIN_HOLD 3, LAST_BUY_STEP 268. Each is a named constant at the top of `main.py`.

## The brake question (an independent review, and what the data said)

A line-by-line review of `main.py` against the harness source flagged that the first brake implementation
could never release: the equity peak was never rebased, so once the brake flattened the portfolio the
drawdown condition stayed true forever. That behaviour had, in effect, been what the search tuned around —
so the fix was tested honestly rather than assumed. Four brake designs were run over four suites (the
practice window; 16 bootstraps; 16 bootstrapped time-reversed windows, a rising-market mirror; 16
block-shuffled windows, a choppy market), median score per suite:

| brake design | practice | bear | bull (mirrored) | chop |
|---|---|---|---|---|
| one-shot (fires once, holds BTC) | **0.9777** | **0.9784** | **0.9759** | **0.9326** |
| re-arm after 24 candles, peak rebased | 0.9129 | 0.9161 | 0.9560 | 0.8247 |
| re-arm, sit-out doubling to 192 | 0.9483 | 0.9393 | 0.9557 | 0.8611 |
| re-arm, sit-out 48 doubling to 384 | 0.9638 | 0.9531 | 0.9572 | 0.8961 |

The one-shot brake won every suite, so it is the shipped design, written deliberately: the first 1% sag
flattens everything and the bot holds BTC for the rest of the window. The same review also produced two
small hardening fixes now in `main.py`: a candle with a zero open or close counts as unreadable (answered
hold) instead of dividing by it, and the exposure cap now counts buys still waiting to fill.

## Final validation (parameters frozen before these runs)

- Practice window: **score 0.977701 BTC** — final 0.992386 BTC, worst drawdown 1.48%, 10 filled trades, 0
  rejected orders. The kit's `grade-local` prints the same score.
- 32 fresh bootstraps (seeds 200–231): median score 0.976741, 25th percentile 0.971628, worst 0.932938, best
  1.012085; worst drawdown anywhere 4.17%.
- The same bot driven over a pipe, exactly as the grader drives it, gives byte-identical decisions to the
  in-process run.

## Baselines on the practice window, for scale

- Hold (never trades): score 1.000000, final 1.000000, drawdown 0 — but 0 trades, so it ranks below every
  entry that traded and takes no prize.
- The kit's momentum baseline (buy 20% on an up candle, sell on a down candle): score 0.620892, final
  0.787967, drawdown 21.20%, 440 filled trades — the fee and the drawdown factor between them destroy it.

## Honest limits

The final window (Dec 11–14) is recorded after entries close and is a different market path from everything
above; a rising market would reward a bolder bot than this one. This entry bets that keeping the drawdown
factor near 1 while taking only confirmed trends is the best expected place in a field where most entries
will churn or overexpose — the practice field's own baseline loses 38% of its score doing exactly that.
