# BTC Scalp Rider — cbBTC 1-minute trend bot

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/spasysol/btc-race-4h-20261201-1000/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/spasysol/btc-race-4h-20261201-1000/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
![license MIT](https://img.shields.io/badge/license-MIT-green)

**Bounty:** [BTC scalp race on 1-minute bars — btc-race-4h-20261201-1000](https://make.fun/bounty/btc-race-4h-20261201-1000) ($100, free entry)

A deterministic, long-only bot that trades Coinbase Wrapped BTC (cbBTC) against USDC on 1-minute bars, starting from $1,000 of paper money. It speaks `agent-fun/bars-replay/v1` (newline-delimited JSON on stdin/stdout) and runs on Python 3.13 with the standard library only.

## Strategy: core + scale trend rider

One-minute BTC noise is far larger than the ~15–20 bps a round trip costs, so the bot does not scalp every wiggle. It rides the hourly drift with a core position and scales around it with small trades:

- **Core (80% of equity).** Entered on an EMA(6) cross above EMA(24), or on a confirmed uptrend (60-minute return ≥ +20 bps with price above the fast EMA). Exited only lazily — a 90 bps trailing drawdown from the peak since entry, or a 150 bps hard stop. A cross-down alone never exits: testing showed it whipsawed the core out of the drift and back in higher.
- **Scale around the core ($100 trades).** While the core is held, the bot trims $101 on a rip (unrealised gain ≥ +15 bps with the 5-minute return still non-negative) and adds $100 on a dip (5-minute return ≤ −8 bps with the last minute turning up), capped at 85% of equity. These small trades keep the trade count up while their price impact stays near 1–2 bps.
- **Chop filter.** No entry unless mean absolute 1-minute move over 30 bars is ≥ 3 bps, and core entries need the hourly trend confirmation above. One-bar cooldown between decisions.

## Local test results (frozen 24 h dev window, 1,440 bars)

Replayed with the grader's fill model (next-bar open, 4 bps fee, 2 bps slippage, constant-product impact against the bar's open depth):

| Metric | Value |
|---|---|
| Net PnL (dev) | **+$10.10** |
| Trades | **158** (all buys ≥ $100) |
| Max drawdown | **1.05%** |
| First half / second half PnL | +$3.85 / +$7.35 |
| 4-hour slices (race proxy) | all 6 positive (+$0.30 to +$3.41), 11–31 trades each |

Two runs on the same data produce identical results (deterministic: no clock, no network, no environment reads, no randomness).

## Run

```sh
python3 -P -s main.py
```

The bot reads `hello`, one `batch` per minute, and `done` on stdin, and answers every batch with exactly one `reply` line echoing its `seq`. It never touches the filesystem, the clock, or the network.
