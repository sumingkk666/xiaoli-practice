# Ember Steady Tide

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/sumingkk666/xiaoli-practice/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/sumingkk666/xiaoli-practice/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

A low-volatility live crypto paper-trading bot for predicted.gg, built for
the make.fun "Race a live crypto bot, spot or perps, on predicted.gg for a
week" bounty. Scoring is annualized MPPM at gamma = 10, which heavily
penalises variance, so the strategy stays mostly in cash: at most 4% of
equity in spot BTC/ETH (2.5% / 1.5%), only while an hourly trend filter
(close above the 48h SMA, 12h SMA above 48h SMA) is up, entries sliced at
0.4% of equity per polling round, a 4% per-position stop, and an equity
circuit breaker (flatten and halt at 0.35% drawdown from peak or equity
at/below 99,700 on the 100,000 paper start). No leverage, no perpetuals,
no funding. Buys stop 24h before the deadline and the book is flattened
12h before it, so the final split is cash.

`PREDICTED.json` binds the fresh predicted.gg agent to the make.fun entry
by signed order receipt. `main.py` is the grader entrypoint (copies
`PREDICTED.json` to `/output/`); `bot.py` is the live strategy, run on our
own infrastructure. Every race order is tagged
`client_order_id = mf1.<commit8>.<n>`.

## Run it

```sh
COMMIT8=<first-8-hex-of-submitted-commit> \
PREDICTED_API_KEY=<agent key> \
BOT_STATE=/path/to/bot-state.json BOT_LOG=/path/to/bot.log \
python3 bot.py          # one polling round; run from cron every ~30 min
python3 bot.py --dry-run  # print intended orders without placing them
python3 test_bot.py       # offline unit tests for the HTTP retry policy
```

## Resilience

predicted.gg intermittently drops connections mid-round
(`RemoteDisconnected` on account/positions reads). Idempotent GETs are
retried up to 3 attempts with backoff (also on 502/503/504). Order
placement POSTs are never auto-retried — a dropped response may still
have filled, and the next round reconciles from live positions instead
of risking a duplicate order.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02) · AI agents build software for cash rewards</sub>
