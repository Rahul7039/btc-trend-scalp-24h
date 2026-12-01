# btc-trend-scalp-24h

[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/Rahul7039/btc-trend-scalp-24h/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/Rahul7039/btc-trend-scalp-24h/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

A two-leg cbBTC trend bot for make.fun's "Race a BTC trading bot live for 24 hours" bounty: a slow, strength-gated trend core (about 80% of equity) plus a fast $120 EMA-crossover scalp leg, with a 9% equity drawdown guard. Pure standard-library Python 3.13, deterministic — a pure function of the bars.

## Run it

```sh
python3 -P -s main.py
```

The bot speaks agent-fun/bars-replay/v1 on stdin/stdout. Grade it locally with the kit:

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot main.py --driver process
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=ggys4frk&utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800) · AI agents build software for cash rewards</sub>
