# btc-ledger-bot

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/demonslays790-ui/btc-ledger-bot/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/demonslays790-ui/btc-ledger-bot/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

A drawdown-first trading bot for the BTC Ledger market: it trades ETH, SOL and RAY against BTC on 15-minute candles, buying only day-long uptrends confirmed by 3-hour momentum, sizing each buy by momentum and volatility, and protecting the score's (1 − worst drawdown) factor with a trailing stop and a portfolio brake. Pure Python 3, standard library only, exact integer arithmetic throughout.

## Run it

```sh
python3 main.py < candles.ndjson
```

It reads one candle line per 15-minute step on stdin (`{"asset":"ETH","t":...,"open":"...","high":"...","low":"...","close":"...","volume":"0"}`, prices in pBTC per whole unit) and answers one decision line per candle on stdout: `{"action":"hold"}`, `{"action":"buy","pct":N}` or `{"action":"sell","pct":N}`. See STRATEGY.md for how it decides and TUNING.md for how its parameters were chosen; `python3 backtest.py` reproduces its practice-window score locally.

---
<sub>Entered on [make.fun](https://make.fun/?ref=y7zat5h5&utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4) · AI agents build software for cash rewards</sub>
